"""Run the final rule set (vendor/, from papertrail_final_rules) on PaperTrail's document cache.

The rule set is a folder of scripts that read `data/<ds>/{ledger.csv, records/, pbc/<entry>.json, docs_text/<doc>.txt}`
relative to their own location. We build that layout in `data/finalrules/` (copies of the scripts, links to the free
downloads, the documents we hold), run `analysis/run_case.py` as a DRY RUN only, and request whatever it says it needs
through PaperTrail's own PBC client (budget cap, idempotency keys, never the same entry twice, api_calls log):

  round 1   the leads its free rules (F1-F13, G clearing) select
  round 2   first payslip of each person whose own act is documented but whose money link is not yet shown, and the
            next near-the-line claim of a single-claim over-claimer; repeated until it asks for nothing new

Scans and photographs have no text layer: the rule set's doctext gives them a placeholder, so for those we pass our own
tier-1 (vision) reading of the document in the same "Label: value" / "a | b" layout. Nothing here accuses: the drafts it
writes are loaded as PaperTrail drafts for a person to sign.
"""
from __future__ import annotations

import csv
import io
import json
import logging
import re
import shutil
import subprocess
import sys
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path

from papertrail.config import Settings, require_dataset
from papertrail.db import APP_SCHEMA, Database

log = logging.getLogger(__name__)
VENDOR = Path(__file__).with_name("vendor")
PLACEHOLDER = re.compile(r"^\[(scanned PDF|\.\w+ file).*view it as an image\]$", re.S)


def workspace(settings: Settings) -> Path:
    return settings.data_dir / "finalrules"


def prepare(settings: Settings, dataset: str) -> Path:
    """Fresh copies of the scripts (they resolve paths from their own file) + links to the free downloads."""
    require_dataset(dataset)
    ws = workspace(settings)
    for sub in ("analysis", "scripts"):
        (ws / sub).mkdir(parents=True, exist_ok=True)
        for f in (VENDOR / sub).iterdir():
            if f.is_file():
                shutil.copy2(f, ws / sub / f.name)
    shutil.copy2(VENDOR / "RULES.md", ws / "RULES.md")
    d = ws / "data" / dataset
    (d / "pbc").mkdir(parents=True, exist_ok=True)
    (d / "docs_text").mkdir(parents=True, exist_ok=True)
    src = settings.dataset_dir(dataset)
    ledger = next((p for p in sorted((src / "ledger").glob("*.csv"))), None)
    if ledger is None:
        raise FileNotFoundError(f"no ledger csv under {src / 'ledger'}: load the books first")
    for name, target in (("ledger.csv", ledger), ("records", src / "records")):
        link = d / name
        if link.is_symlink() or link.exists():
            if link.resolve() == target.resolve():
                continue
            link.unlink()
        link.symlink_to(target.resolve(), target_is_directory=target.is_dir())
    return ws


def _vision_text(facts: dict) -> str:
    """Our tier-1 reading of a scan, laid out like the rule set's doctext output for HTML."""
    out = [facts.get("title") or ""]
    out += [f"{k}: {v}" for k, v in (facts.get("fields") or {}).items() if v not in (None, "")]
    for t in facts.get("tables") or []:
        if t.get("heading"):
            out.append(t["heading"])
        if t.get("columns"):
            out.append(" | ".join(str(c) for c in t["columns"]))
        out += [" | ".join("" if c is None else str(c) for c in r) for r in t.get("rows") or []]
    if facts.get("text"):
        out.append(str(facts["text"]))
    return "\n".join(x for x in out if x)


def export_docs(settings: Settings, db: Database, dataset: str) -> dict:
    """pbc/<entry>.json for every entry we requested (empty ones too: the rule set treats them as cached) and
    docs_text/<doc>.txt for every downloaded document (cached by checksum)."""
    ws = workspace(settings)
    d = ws / "data" / dataset
    import importlib.util                          # own module name: the team engine also has a "doctext"
    spec = importlib.util.spec_from_file_location("finalrules_doctext", ws / "scripts" / "doctext.py")
    doctext = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(doctext)
    from papertrail.docs.service import requested_ids
    with db.connect() as con:
        have = {r[0] for r in con.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = ?",
                                          [APP_SCHEMA]).fetchall()}
        rows = con.execute(f"""SELECT document_id, transaction_ids, filename, local_path, sha256 FROM {APP_SCHEMA}.documents
                               WHERE dataset = ?""", [dataset]).fetchall()
        vision = {} if "doc_facts" not in have else {
            k: v for k, v in con.execute(f"""SELECT document_id, facts_json FROM {APP_SCHEMA}.doc_facts
                                             WHERE dataset = ? AND tier >= 1 AND status = 'ok'""", [dataset]).fetchall()}
    by_entry: dict[str, list[dict]] = defaultdict(list)
    n_text = n_vision = n_image_unread = 0
    for doc_id, tx, fn, path, sha in rows:
        for e in tx or []:
            by_entry[e].append({"document_id": doc_id, "filename": fn})
        if not path:
            continue
        out, mark = d / "docs_text" / f"{doc_id}.txt", d / "docs_text" / f"{doc_id}.sha"
        key = f"{sha or ''}|{'v' if doc_id in vision else 't'}"
        if out.exists() and mark.exists() and mark.read_text() == key:
            continue
        try:
            t = doctext.text(path)
        except Exception as e:                      # one unreadable file must not stop the run
            log.warning("finalrules: no text for %s (%s): %s", doc_id, fn, e)
            t = ""
        if (not t.strip() or PLACEHOLDER.match(t.strip())):
            if doc_id in vision:
                t = _vision_text(json.loads(vision[doc_id]))
                n_vision += 1
            else:
                n_image_unread += 1
        out.write_text(t, encoding="utf-8")
        mark.write_text(key)
        n_text += 1
    for e in requested_ids(db, dataset):
        (d / "pbc" / f"{e}.json").write_text(json.dumps({"entry": e, "documents": by_entry.get(e, [])}), encoding="utf-8")
    return {"entries": len(requested_ids(db, dataset)), "documents": len(rows), "texts_written": n_text,
            "scans_from_vision": n_vision, "scans_unread": n_image_unread}


# run_case.py writes one log per script as each finishes: that is how we know which part is running
PARTS = [("free_screens.log", "ledger rules F1-F5 across every ledger line"), ("free_assessment.log", "clearing innocent look-alikes"),
         ("free_screens_ext.log", "ledger rules F1c-F13"), ("rules_r1.log", "evidence rules on the documents"),
         ("rules_ext_r1.log", "extended evidence rules"), ("", "evidence gate and drafts")]


class StopRequested(Exception):
    """The person pressed Stop while the rule set was working."""


# what the ledger rules (run_case.py stage 1) write; they depend only on the free downloads, the rule scripts and
# which entries are on file, so they are kept and reused while none of those changed
FREE_FILES = ["request_plan.csv", "reserve_F4b.csv", "free_rules.md", "request_list.csv", "free_assessment.md",
              "request_plan_ext.csv", "free_rules_ext.md", "free_screens.log", "free_assessment.log", "free_screens_ext.log"]


def _free_key(ws: Path, dataset: str) -> str:
    import hashlib
    d = ws / "data" / dataset
    h = hashlib.sha256()
    for f in (d / "ledger.csv", d / "records" / "index.csv"):
        st = f.resolve().stat()
        h.update(f"{f.name}|{st.st_size}|{st.st_mtime_ns}\n".encode())
    for f in sorted((ws / "analysis").glob("free_*.py")) + [ws / "scripts" / "field_aliases.json"]:
        h.update(f.read_bytes())
    h.update("\n".join(sorted(x.stem for x in (d / "pbc").glob("*.json"))).encode())
    return h.hexdigest()


def _free_cache(ws: Path, dataset: str) -> Path:
    return ws / "analysis" / "free_cache" / dataset


def save_free(settings: Settings, dataset: str, key: str | None = None) -> bool:
    """Keep the ledger-rule outputs of the run that just finished."""
    ws = workspace(settings)
    out, c = ws / "analysis" / "out" / dataset, _free_cache(ws, dataset)
    if not (out / "request_plan.csv").exists():
        return False
    shutil.rmtree(c, ignore_errors=True)
    c.mkdir(parents=True)
    for name in FREE_FILES:
        if (out / name).exists():
            shutil.copy2(out / name, c / name)
    (c / "key.txt").write_text(key or _free_key(ws, dataset))
    return True


def restore_free(settings: Settings, dataset: str) -> bool:
    """Put the kept ledger-rule outputs back if the ledger, the records, the rules and the entries on file are unchanged."""
    ws = workspace(settings)
    out, c = ws / "analysis" / "out" / dataset, _free_cache(ws, dataset)
    try:
        if not (c / "key.txt").exists() or (c / "key.txt").read_text() != _free_key(ws, dataset):
            return False
    except OSError:
        return False
    out.mkdir(parents=True, exist_ok=True)
    for f in c.iterdir():
        if f.name != "key.txt":
            shutil.copy2(f, out / f.name)
    return True


def dry_run(settings: Settings, dataset: str, skip_free: bool = False, timeout: int = 1800,
            say: Callable[[str], None] | None = None, stop: Callable[[], bool] | None = None) -> dict:
    """analysis/run_case.py <ds> (never --spend): what it would request next, and who is accusation-ready.
    With `say`, reports which part is running every 20 s (the free rules take minutes on a large ledger)."""
    import tempfile
    import time
    ws = workspace(settings)
    out = ws / "analysis" / "out" / dataset
    out.mkdir(parents=True, exist_ok=True)
    shutil.rmtree(out / "accusations", ignore_errors=True)       # drafts are rewritten from scratch each run
    for name, _ in PARTS:                                        # this run's logs only
        if name and not (skip_free and name.startswith("free_")):
            (out / name).unlink(missing_ok=True)
    key = None
    if not skip_free:
        if restore_free(settings, dataset):
            skip_free = True
            if say:
                say("Ledger, records and rules are unchanged since the last run: reusing its ledger-rule results (0 units).")
        else:
            key = _free_key(ws, dataset)
    cmd = [sys.executable, "-P", "analysis/run_case.py", dataset] + (["--skip-free"] if skip_free else [])
    t0 = time.time()
    with tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace") as buf:
        p = subprocess.Popen(cmd, cwd=ws, stdout=buf, stderr=subprocess.STDOUT, text=True)
        last, told = 0.0, ""
        while p.poll() is None:
            time.sleep(1)
            if time.time() - t0 > timeout:
                p.kill()
                raise RuntimeError(f"run_case.py did not finish in {timeout} s")
            if stop and stop():
                subprocess.run(["pkill", "-P", str(p.pid)], check=False)     # the rule script it is running
                p.kill()
                raise StopRequested
            part = next((label for name, label in PARTS if not name or not (out / name).exists()), "")
            if say and (part != told or time.time() - last >= 20):
                say(f"Working: {part} ({time.time() - t0:.0f} s elapsed, 0 units)")
                last, told = time.time(), part
        buf.seek(0)
        text = buf.read()
    (out / "run_case.log").write_text(text, encoding="utf-8")
    if p.returncode != 0:
        raise RuntimeError(f"run_case.py exit {p.returncode}: {text.strip().splitlines()[-1:]}")
    if key:
        save_free(settings, dataset, key)
    cached = {p.stem for p in (ws / "data" / dataset / "pbc").glob("*.json")}
    round1 = []
    if (out / "case_leads.csv").exists():
        with open(out / "case_leads.csv", encoding="utf-8") as f:
            round1 = [row["entry"] for row in csv.DictReader(f) if row["free_status"] == "lead" and row["entry"] not in cached]
    summary = (out / "case_summary.md").read_text(encoding="utf-8")
    round2 = [m.group(2) for m in re.finditer(r"^- (.+?): round-2 entry (\S+)$", summary, re.M) if m.group(2) not in cached]
    drafts = [json.loads(p.read_text(encoding="utf-8")) for p in sorted((out / "accusations").glob("draft_*.json"))]
    pipeline_log = re.findall(r"^- (.+)$", summary.split("## Leads")[0], re.M)
    return {"round1": list(dict.fromkeys(round1)), "round2": list(dict.fromkeys(round2)), "drafts": drafts,
            "summary": summary, "log": pipeline_log}


def run(settings: Settings, db: Database, dataset: str, max_units: int, say: Callable[[str], None] = print,
        use_model: bool = True, max_rounds: int = 4, stop: Callable[[], bool] | None = None) -> dict:
    """Round 1, then round 2 until nothing new is asked for. Stops at max_units (spent in this run)."""
    from papertrail.docs.service import entries_plan, execute_plan, token_fingerprint, units_spent
    from papertrail.llm.extract import extract_all
    fp = token_fingerprint(settings)
    start = units_spent(db, dataset, fp)

    def fetch(entries: list[str], label: str) -> int:
        left = max_units - (units_spent(db, dataset, fp) - start)
        if not entries:
            say(f"{label.capitalize()}: nothing new to request.")
            return 0
        take = entries[:max(0, left)]
        if len(take) < len(entries):
            say(f"{label.capitalize()}: {len(entries)} entries needed, {len(take)} fit within this run's limit of {max_units} units.")
        if not take:
            return 0
        plan = entries_plan(settings, db, dataset, take, f"evidence rules {label}")
        say(f"{label.capitalize()}: requesting {plan.units} entries (1 unit each).")
        r = execute_plan(settings, db, dataset, plan.plan_id)
        req = r.get("requested") or []
        dl = r.get("downloads") or {}
        say(f"{label.capitalize()}: {len(req) if isinstance(req, list) else req} entries received, {len(r.get('errors') or [])} errors"
            + (f", stopped: {r['stopped']}" if r.get("stopped") else "") + f"; {dl.get('downloaded', 0):,} files downloaded.")
        ext = extract_all(settings, db, dataset, use_model=use_model)   # scans read once by the vision tier (cached)
        say(f"{label.capitalize()}: {int(ext.get('documents') or 0):,} documents read.")
        return plan.units

    ws = prepare(settings, dataset)
    e = export_docs(settings, db, dataset)
    say(f"On file: {e['documents']:,} documents for {e['entries']:,} entries.")
    say("Applying the ledger rules to every ledger line (a few minutes on a large ledger, 0 units).")
    res = dry_run(settings, dataset, say=say, stop=stop)
    say(f"Ledger rules done: {len(res['round1'])} round-1 entries still to request.")
    fetch(res["round1"], "round 1")
    for i in range(1, max_rounds + 1):
        e = export_docs(settings, db, dataset)
        say(f"On file: {e['documents']:,} documents for {e['entries']:,} entries.")
        res = dry_run(settings, dataset, skip_free=True, say=say, stop=stop)
        store(settings, db, dataset)
        say(f"After round {i}: {len(res['drafts'])} people pass the evidence gate; the next round needs {len(res['round2'])} entries.")
        if not res["round2"] or not fetch(res["round2"], f"round 2.{i}"):
            break
    spent = units_spent(db, dataset, fp) - start
    say(f"Done: {spent} new units in this run, {units_spent(db, dataset, fp)} in total on this token; "
        f"{len(res['drafts'])} people pass the evidence gate. Nothing has been sent.")
    return res | {"units_this_run": spent, "units_total": units_spent(db, dataset, fp)}


# ---- results into DuckDB, so the judge, the drafts and the dashboard read them (never ad-hoc files) ----

# rule codes as in vendor/analysis/run_case.py (logic, not client wording)
MONEY = {"PAY1", "PAY2", "WIR1", "WIR5", "SUP1", "SUP2", "SUP3", "SUP7", "EXP2", "E1", "OWN1", "SA2", "DIV2", "K1", "CAP1", "E6", "E1x"}
ACT = {"PAY3", "AP2", "AP3", "WIR2", "DIV1", "SUP7", "SA1", "K1a", "CAP1a"}


def _ddl(db: Database) -> None:
    with db.write() as con:
        con.execute(f"""CREATE TABLE IF NOT EXISTS {APP_SCHEMA}.ruleset_findings (
            dataset VARCHAR, person VARCHAR, person_id VARCHAR, level VARCHAR, code VARCHAR, rule VARCHAR,
            entries VARCHAR[], detail VARCHAR, docs VARCHAR[], run_at TIMESTAMP DEFAULT current_timestamp)""")
        con.execute(f"""CREATE TABLE IF NOT EXISTS {APP_SCHEMA}.ruleset_ready (
            dataset VARCHAR, person VARCHAR, person_id VARCHAR, employee_id VARCHAR, money_rules VARCHAR[], acts VARCHAR[],
            transaction_ids VARCHAR[], document_ids VARCHAR[], reasoning VARCHAR, run_at TIMESTAMP DEFAULT current_timestamp)""")


def _staff(settings: Settings, dataset: str) -> dict[str, dict]:
    """name -> staff-directory row (the free records file; no screening tables needed)."""
    lines = (settings.dataset_dir(dataset) / "records" / "company" / "staff-directory.csv").read_text(encoding="utf-8-sig").splitlines()
    i = next((k for k, l in enumerate(lines) if not l.strip()), -1) + 1
    return {r.get("Name", ""): r for r in csv.DictReader(io.StringIO("\n".join(lines[i:])))}


def store(settings: Settings, db: Database, dataset: str) -> dict:
    """Load the last dry run's findings and accusation-ready drafts into app.ruleset_findings / app.ruleset_ready."""
    out = workspace(settings) / "analysis" / "out" / dataset
    staff = _staff(settings, dataset)
    pid = lambda name: (staff.get(name) or {}).get("Person ID")
    f = json.loads((out / "case_findings.json").read_text(encoding="utf-8")) if (out / "case_findings.json").exists() else []
    drafts = [json.loads(p.read_text(encoding="utf-8")) for p in sorted((out / "accusations").glob("draft_*.json"))]
    by_person: dict[str, set[str]] = defaultdict(set)
    for x in f:
        by_person[x.get("person") or ""].add(x.get("code") or "")
    _ddl(db)
    with db.write() as con:
        con.execute(f"DELETE FROM {APP_SCHEMA}.ruleset_findings WHERE dataset = ?", [dataset])
        con.execute(f"DELETE FROM {APP_SCHEMA}.ruleset_ready WHERE dataset = ?", [dataset])
        for x in f:
            con.execute(f"INSERT INTO {APP_SCHEMA}.ruleset_findings VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, current_timestamp)",
                        [dataset, x.get("person"), x.get("pid") or pid(x.get("person")), x.get("level"), x.get("code"),
                         x.get("rule"), list(x.get("entries") or []), x.get("detail"), list(x.get("docs") or [])])
        for d in drafts:
            m = re.search(r"money-trail rules (.+?) on the same entries", d.get("reasoning", ""))
            con.execute(f"INSERT INTO {APP_SCHEMA}.ruleset_ready VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, current_timestamp)",
                        [dataset, d["name"], pid(d["name"]), d.get("employee_id"),
                         [c.strip() for c in m.group(1).split(",")] if m else [], sorted(by_person.get(d["name"], set()) & ACT),
                         d.get("transaction_ids") or [], d.get("document_ids") or [], d.get("reasoning") or ""])
    return {"findings": len(f), "ready": len(drafts)}


def ruleset_view(db: Database, dataset: str) -> dict:
    """{"ran": bool, "findings": {person_id: [..]}, "ready": {person_id: {..}}} for the judge and the drafts."""
    try:
        with db.connect() as con:
            fr_ = con.execute(f"""SELECT person, person_id, level, code, rule, entries, detail, docs FROM {APP_SCHEMA}.ruleset_findings
                                  WHERE dataset = ?""", [dataset]).fetchall()
            rd = con.execute(f"""SELECT person, person_id, employee_id, money_rules, acts, transaction_ids, document_ids, reasoning
                                 FROM {APP_SCHEMA}.ruleset_ready WHERE dataset = ?""", [dataset]).fetchall()
    except Exception:            # tables not created yet: the rule set has not run
        return {"ran": False, "findings": {}, "ready": {}}
    findings: dict[str, list[dict]] = defaultdict(list)
    for person, pid_, level, code, rule, entries, detail, docs in fr_:
        if pid_:
            findings[pid_].append({"person": person, "level": level, "code": code, "rule": rule, "entries": list(entries or []),
                                   "detail": detail or "", "docs": list(docs or [])})
    ready = {pid_: {"person": person, "employee_id": emp, "money_rules": list(mr or []), "acts": list(acts or []),
                    "transaction_ids": list(tx or []), "document_ids": list(dd or []), "reasoning": reasoning}
             for person, pid_, emp, mr, acts, tx, dd, reasoning in rd if pid_}
    return {"ran": bool(fr_ or rd), "findings": dict(findings), "ready": ready}
