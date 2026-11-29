"""Run the team's vendored document rule engine on our cache and store its verdicts (0 units, 0 tokens).

export_workspace: builds <data>/teamrules/<dataset>/ in the layout the vendored scripts read:
  pbc/<entry>.json        {"entry": ..., "documents": [{"document_id", "filename"}]} for every entry we requested
  docs_text/<doc>.txt     plain text of each downloaded document (vendored doctext.py; cached by checksum)
  records -> ../../<dataset>/records (the free records download)
  capex.json              services moved into property and equipment per quarter (from our DuckDB ledger)
run_engine: runs rules.py (findings.json -> app.team_findings), actions.py and links.py (saved reports).
The scripts never call the challenge API or any model.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

from papertrail.config import Settings, require_dataset
from papertrail.db import APP_SCHEMA, Database

log = logging.getLogger(__name__)
VENDOR = Path(__file__).resolve().parent / "vendor"
SCRIPTS = VENDOR / "scripts"


def workspace_root(settings: Settings) -> Path:
    return settings.dataset_dir("practice").parent / "teamrules"


def _doctext():
    sys.path.insert(0, str(SCRIPTS))
    try:
        import doctext  # type: ignore
    finally:
        sys.path.pop(0)
    return doctext


def export_workspace(settings: Settings, db: Database, dataset: str) -> dict:
    require_dataset(dataset)
    ws = workspace_root(settings) / dataset
    (ws / "pbc").mkdir(parents=True, exist_ok=True)
    (ws / "docs_text").mkdir(parents=True, exist_ok=True)
    rec = settings.dataset_dir(dataset) / "records"
    link = ws / "records"
    if not link.exists() and rec.exists():
        link.symlink_to(rec.resolve(), target_is_directory=True)
    with db.connect() as con:
        rows = con.execute(f"""SELECT document_id, transaction_ids, filename, local_path, sha256 FROM {APP_SCHEMA}.documents
                               WHERE dataset = ? AND local_path IS NOT NULL""", [dataset]).fetchall()
    by_entry: dict[str, list[dict]] = defaultdict(list)
    dt = _doctext()
    texts = 0
    for doc_id, tx, fn, path, sha in rows:
        for e in tx or []:
            by_entry[e].append({"document_id": doc_id, "filename": fn})
        out = ws / "docs_text" / f"{doc_id}.txt"
        mark = ws / "docs_text" / f"{doc_id}.sha"
        if out.exists() and mark.exists() and mark.read_text() == (sha or ""):
            continue
        try:
            out.write_text(dt.text(path), encoding="utf-8")
            mark.write_text(sha or "")
            texts += 1
        except Exception as e:                      # one unreadable file must not stop the engine
            log.warning("teamrules: no text for %s (%s): %s", doc_id, fn, e)
    for e, docs in by_entry.items():
        (ws / "pbc" / f"{e}.json").write_text(json.dumps({"entry": e, "documents": docs}), encoding="utf-8")
    capex = _capex(settings, db, dataset)
    (ws / "capex.json").write_text(json.dumps(capex), encoding="utf-8")
    return {"workspace": str(ws), "entries": len(by_entry), "documents": len(rows), "texts_written": texts,
            "capex_quarters": len(capex)}


def _capex(settings: Settings, db: Database, dataset: str) -> dict:
    """screens.py's capex.json, computed in DuckDB: services moved into fixed assets per quarter, net of moves back."""
    from papertrail.docs.service import SCHEME_DEFAULTS
    cfg = {**SCHEME_DEFAULTS, **(getattr(settings.pbc, "scheme_sweep", None) or {})}
    with db.connect() as con:
        rows = con.execute(f"""
            SELECT entry_id, year(entry_date) || '-Q' || quarter(entry_date), preparer_name, approver_name, amount,
                   len(list_filter(coalesce(debit_accounts, []), lambda a: regexp_matches(a, ?))) > 0
            FROM {dataset}._entries WHERE regexp_matches(coalesce(memo, ''), ?)
              AND len(list_filter(coalesce(accounts, []), lambda a: regexp_matches(a, ?))) > 0
              AND NOT regexp_matches(coalesce(memo, ''), '(?i)own labour')""",
                           [cfg["asset_account"], cfg["service_memo"], cfg["asset_account"]]).fetchall()
    capex: dict = {}
    for e, q, prep, appr, amt, into in rows:
        c = capex.setdefault(q, {"services_in": 0.0, "entries": {}})
        signed = float(amt or 0) * (1 if into else -1)
        c["services_in"] += signed
        c["entries"][e] = {"preparer": prep, "approver": appr, "amount": signed}
    return capex


def _ddl(db: Database) -> None:
    with db.write() as con:
        con.execute(f"""CREATE TABLE IF NOT EXISTS {APP_SCHEMA}.team_findings (
            dataset VARCHAR, person VARCHAR, person_id VARCHAR, title VARCHAR, level VARCHAR, rule VARCHAR, code VARCHAR,
            entry VARCHAR, fact VARCHAR, documents VARCHAR[], run_at TIMESTAMP DEFAULT current_timestamp)""")


def run_engine(settings: Settings, db: Database, dataset: str, export: bool = True) -> dict:
    require_dataset(dataset)
    info = export_workspace(settings, db, dataset) if export else {}
    root = workspace_root(settings)
    env = {**os.environ, "PT_DATA": str(root.resolve()), "PYTHONIOENCODING": "utf-8"}
    reports = {}
    for script in ("rules.py", "actions.py", "links.py"):
        r = subprocess.run([sys.executable, "-I", str(SCRIPTS / script), dataset], env=env, capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=900)
        (root / dataset / f"{script[:-3]}.report.txt").write_text(r.stdout + ("\n" + r.stderr if r.stderr else ""), encoding="utf-8")
        reports[script] = {"exit": r.returncode, "error": r.stderr.strip().splitlines()[-1] if r.returncode and r.stderr else None}
    fpath = root / dataset / "findings.json"
    data = json.loads(fpath.read_text(encoding="utf-8")) if fpath.exists() else []
    _ddl(db)
    with db.connect() as con:
        pid_of = {n: p for p, n in con.execute(f"SELECT person_id, name FROM {dataset}._staff").fetchall()}
    rows = []
    for p in data:
        for f in p["findings"]:
            code = (f["rule"].split() or [""])[0]
            rows.append([dataset, p["person"], pid_of.get(p["person"]), p.get("title"), f["level"], f["rule"], code,
                         f.get("entry") or "", f.get("fact") or "", list(f.get("documents") or [])])
    with db.write() as con:
        con.execute(f"DELETE FROM {APP_SCHEMA}.team_findings WHERE dataset = ?", [dataset])
        if rows:
            con.executemany(f"INSERT INTO {APP_SCHEMA}.team_findings (dataset, person, person_id, title, level, rule, code, entry, "
                            f"fact, documents) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
    levels = defaultdict(int)
    for r in rows:
        levels[r[4]] += 1
    red = sorted({r[1] for r in rows if r[4] == "RED"})
    return {**info, "reports": reports, "findings": len(rows), "by_level": dict(levels), "red_people": red}


def team_findings(db: Database, dataset: str) -> dict[str, list[dict]]:
    """person_id -> the engine's findings (empty if the engine never ran)."""
    with db.connect() as con:
        if not con.execute(f"SELECT count(*) FROM information_schema.tables WHERE table_schema = '{APP_SCHEMA}' "
                           f"AND table_name = 'team_findings'").fetchone()[0]:
            return {}
        rows = con.execute(f"""SELECT person_id, level, rule, code, entry, fact, documents FROM {APP_SCHEMA}.team_findings
                               WHERE dataset = ? AND person_id IS NOT NULL""", [dataset]).fetchall()
    out: dict[str, list[dict]] = defaultdict(list)
    for pid, level, rule, code, entry, fact, docs in rows:
        out[pid].append({"level": level, "rule": rule, "code": code, "entry": entry, "fact": fact, "documents": list(docs or [])})
    return dict(out)
