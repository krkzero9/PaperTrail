"""Document reading, case building and token-ledger routes (no metered units, no accusations)."""

from __future__ import annotations

import json
import re

from fastapi import APIRouter, Depends, HTTPException, Query

from papertrail.cases.judge import build_cases
from papertrail.config import Settings, require_dataset
from papertrail.db import APP_SCHEMA, Database, qualified
from papertrail.llm.extract import extract_all
from papertrail.llm.models import token_totals
from papertrail.web.deps import db_dep, settings_dep

router = APIRouter(tags=["cases"])


def _ds(dataset: str) -> str:
    try:
        return require_dataset(dataset)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@router.post("/cases/{dataset}/run")
def run(dataset: str, use_model: bool = True, settings: Settings = Depends(settings_dep),
        db: Database = Depends(db_dep)) -> dict:
    """Read every downloaded document (cached), then build and judge every case."""
    name = _ds(dataset)
    with db.connect() as con:      # the judge needs the screening outputs (staff list, suspects): say so, no 500
        have = {r[0] for r in con.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = ?",
                                          [name]).fetchall()}
    if "_staff" not in have or "_entries" not in have:
        raise HTTPException(409, "Run 'Screen' and 'Rank' first: loading the books again cleared the screening tables "
                                 "the judge needs (staff list, entries).")
    ext = extract_all(settings, db, name, use_model=use_model)
    if settings.llm.extract_audit.enabled:
        from papertrail.llm.extract_audit import run_audit
        run_audit(settings, db, name, use_model=use_model)
    team = None
    try:                           # the team's vendored document rule engine: a cross-check on every case (0 units, 0 tokens)
        from papertrail.teamrules.service import run_engine
        team = run_engine(settings, db, name)
    except Exception as e:         # never block judging on the cross-check
        team = {"error": str(e)[:300]}
    cases = build_cases(settings, db, name, use_model=use_model)
    return {"extraction": ext, "team_engine": team, "cases": [_brief(c) for c in cases], "tokens": token_totals(db, name)}


def _case_entries(c: dict) -> set[str]:
    return {e for g in c["signals"] for e in g["entry_ids"]} | {e for b in c.get("benefit", []) for e in b["entry_ids"]}


def _units(c: dict, requested: set[str]) -> int:
    """Metered units spent on this person's entries (documents requested for them)."""
    return len(_case_entries(c) & requested)


def _pattern(c: dict) -> tuple[str, float | None]:
    """One line for the suspects table: the strongest owned signal and the money on it."""
    owned = [s for s in c["signals"] if s["weight"] >= 0.5] or c["signals"]
    if not owned:      # found from documents only (entity sweep, rule set): the strongest finding is the pattern
        fs = sorted(c.get("findings", []), key=lambda f: {"strong": 0, "medium": 1}.get(f.get("strength"), 2))
        return (fs[0]["text"][:200] if fs else ""), None
    top = max(owned, key=lambda s: s["contribution"])
    return top["explanation"], top.get("amount")


def _requested(db: Database, name: str) -> set[str]:
    try:
        with db.connect() as con:
            return {r[0] for r in con.execute(f"SELECT transaction_id FROM {APP_SCHEMA}.pbc_requested WHERE dataset = ?",
                                              [name]).fetchall()}
    except Exception:
        return set()


def _brief(c: dict, requested: set[str] | None = None) -> dict:
    pattern, at_stake = _pattern(c)
    checks = c["tier0"].get("checks", [])
    return {k: c[k] for k in ("person_id", "name", "title", "rank", "score", "verdict", "confidence",
                              "independent_signals")} | {"reasons": c["tier0"]["reasons"], "model_tier": c["model"]["tier"],
                                                         "documents": len(c["documents"]), "findings": len(c["findings"]),
                                                         "pattern": pattern, "at_stake": at_stake,
                                                         "units": _units(c, requested or set()), "checks": checks,
                                                         "team_engine": c.get("team_engine"), "ruleset": c.get("ruleset")}


@router.get("/cases/{dataset}")
def list_cases(dataset: str, db: Database = Depends(db_dep)) -> list[dict]:
    name = _ds(dataset)
    try:
        with db.connect() as con:
            rows = con.execute(f"SELECT payload_json FROM {APP_SCHEMA}.cases WHERE dataset = ?", [name]).fetchall()
    except Exception:
        return []
    cases = [json.loads(r[0]) for r in rows]
    cases.sort(key=lambda c: ({"knowing": 0, "unclear": 1, "innocent": 2}[c["verdict"]], -c["confidence"]))
    req = _requested(db, name)
    try:
        with db.connect() as con:
            titles = dict(con.execute(f"SELECT person_id, title FROM {name}._staff").fetchall())
    except Exception:
        titles = {}
    for c in cases:
        c["title"] = c.get("title") or titles.get(c["person_id"], "")
    return [_brief(c, req) for c in cases]


@router.get("/cases/{dataset}/{person_id}")
def get_case(dataset: str, person_id: str, db: Database = Depends(db_dep)) -> dict:
    name = _ds(dataset)
    with db.connect() as con:
        row = con.execute(f"SELECT payload_json FROM {APP_SCHEMA}.cases WHERE dataset = ? AND person_id = ?",
                          [name, person_id]).fetchone()
    if not row:
        raise HTTPException(404, "no case for this person: run POST /cases/{dataset}/run first")
    case = json.loads(row[0])
    case["tokens"] = token_totals(db, name, person_id, _case_ids(case))
    case["units"] = _units(case, _requested(db, name))
    try:                       # the staff view is rebuilt by Screen: a case stays readable while it is missing
        with db.connect() as con:
            r = con.execute(f"SELECT employee_no, department FROM {name}._staff WHERE person_id = ?", [person_id]).fetchone()
    except Exception:
        r = None
    case["employee_no"], case["department"] = (r[0], r[1]) if r else (None, None)
    return case


def _case_ids(case: dict) -> list[str]:
    """IDs that per-document model steps log as their case: document IDs and the entries they belong to."""
    ids = {d["document_id"] for d in case.get("documents", [])}
    ids |= {e for d in case.get("documents", []) for e in (d.get("entries") or [])}
    return sorted(ids)


@router.post("/cases/{dataset}/{person_id}/judge")
def judge_one(dataset: str, person_id: str, settings: Settings = Depends(settings_dep),
              db: Database = Depends(db_dep)) -> dict:
    """Judge ONE case with rules (tier 0) and Gemini (tier 2, tier 3 if unsure). 0 units: documents already held.
    Returns the verdict, the model used at each step and the tokens for this case."""
    from papertrail.cases.judge import build_cases
    name = _ds(dataset)
    got = build_cases(settings, db, name, use_model=True, people=[person_id])
    if not got:
        raise HTTPException(404, "no documents or findings for this person yet")
    case = got[0]
    tok = token_totals(db, name, person_id, _case_ids(case))
    return {"person_id": person_id, "name": case["name"], "verdict": case["verdict"], "confidence": case["confidence"],
            "rules_verdict": case["tier0"]["verdict"], "model_verdict": (case["model"].get("output") or {}).get("verdict"),
            "model": case["model"]["name"], "model_tier": case["model"]["tier"], "tokens": tok}


@router.get("/tokens/{dataset}")
def tokens(dataset: str, db: Database = Depends(db_dep)) -> dict:
    return token_totals(db, _ds(dataset))


@router.get("/llm/check")
def llm_check(settings: Settings = Depends(settings_dep), db: Database = Depends(db_dep)) -> dict:
    """Gemini connection check: key present (never shown), tier models exist, one tiny test call."""
    from papertrail.llm.models import check_connection
    return check_connection(settings, db)


@router.get("/ledger/{dataset}/entries/{entry_id}")
def ledger_entry(dataset: str, entry_id: str, db: Database = Depends(db_dep)) -> dict:
    """The exact source ledger lines of one entry (by _row number in the ingested file), plus its documents."""
    name = _ds(dataset)
    with db.connect() as con:
        cur = con.execute(f"SELECT * FROM {qualified(name, '_entries')} WHERE entry_id = ?", [entry_id])
        row = cur.fetchone()
        if not row:
            raise HTTPException(404, f"entry {entry_id} not in the {name} ledger")
        entry = {c[0]: (str(v) if v is not None and not isinstance(v, (int, float, str, bool, list)) else v)
                 for c, v in zip(cur.description, row)}
        table = con.execute(f"SELECT table_name, source_path FROM {APP_SCHEMA}.ingest_tables WHERE dataset = ? AND kind = 'ledger'",
                            [name]).fetchone()
        lines = []
        if table and not re.fullmatch(r"[a-z0-9_]{1,128}", table[0] or ""):
            raise HTTPException(500, "ingest catalog holds an unexpected table name")   # ingest only writes [a-z0-9_]
        if table:
            # dataset validated by _ds, table name from our own ingest catalog: both only through qualified() (quoted)
            lc = con.execute(f"SELECT * FROM {qualified(name, table[0])} WHERE _row IN (SELECT unnest(?)) ORDER BY _row",
                             [entry["line_rows"]])
            cols = [c[0] for c in lc.description]
            lines = [{c: (str(v) if v is not None and not isinstance(v, (int, float, str, bool)) else v) for c, v in zip(cols, r)}
                     for r in lc.fetchall()]
        docs = con.execute(f"""SELECT document_id, filename, content_type, verified FROM {APP_SCHEMA}.documents
                               WHERE dataset = ? AND list_contains(transaction_ids, ?) ORDER BY filename""",
                           [name, entry_id]).fetchall()
    return {"entry": entry, "source": {"file": table[1] if table else None, "rows": entry["line_rows"]},
            "lines": lines, "documents": [{"document_id": d[0], "filename": d[1], "content_type": d[2], "verified": d[3]}
                                          for d in docs]}


@router.get("/efficiency/{dataset}")
def efficiency(dataset: str, settings: Settings = Depends(settings_dep), db: Database = Depends(db_dep)) -> dict:
    """Everything the always-visible efficiency bar shows (no external calls)."""
    from papertrail.docs.pbc_client import token_fingerprint, units_spent
    name = _ds(dataset)
    tok = token_totals(db, name)
    with db.connect() as con:
        n_docs = con.execute(f"SELECT count(*) FROM {APP_SCHEMA}.documents WHERE dataset = ?", [name]).fetchone()[0]
        n_ids = con.execute(f"SELECT count(*) FROM {APP_SCHEMA}.pbc_requested WHERE dataset = ?", [name]).fetchone()[0]
        n_down = con.execute(f"SELECT count(*) FROM {APP_SCHEMA}.documents WHERE dataset = ? AND local_path IS NOT NULL", [name]).fetchone()[0]
        try:
            n_read = con.execute(f"SELECT count(*) FROM {APP_SCHEMA}.doc_facts WHERE dataset = ? AND status = 'ok'", [name]).fetchone()[0]
        except Exception:
            n_read = 0
        try:
            per_case = con.execute(f"""SELECT case_id, sum(tokens_in + tokens_out), sum(cost_usd) FROM {APP_SCHEMA}.llm_calls
                                       WHERE dataset = ? AND case_id <> '' GROUP BY 1""", [name]).fetchall()
        except Exception:
            per_case = []
    # tokens per case (person): their own calls (triage, judge, reasoning) + reading the case's documents
    per_person = []
    try:
        with db.connect() as con:
            rows = con.execute(f"SELECT person_id, name, verdict, payload_json FROM {APP_SCHEMA}.cases WHERE dataset = ?",
                               [name]).fetchall()
        for pid, pname, verdict, payload in rows:
            t = token_totals(db, name, pid, _case_ids(json.loads(payload)))
            if t["calls"]:
                per_person.append({"person_id": pid, "name": pname, "verdict": verdict, "calls": t["calls"],
                                   "tokens": t["tokens_in"] + t["tokens_out"], "cost_usd": t["cost_usd"],
                                   "steps": [{"step": x["step"], "model": x["model"], "tokens": x["tokens_in"] + x["tokens_out"]}
                                             for x in t["steps"]]})
    except Exception:          # no cases yet
        per_person = []
    per_person.sort(key=lambda x: -x["tokens"])
    return {"dataset": name, "units": units_spent(db, name, token_fingerprint(settings)),
            "budget": settings.pbc.budgets.get(name, settings.pbc.default_budget),
            "budget_scope": settings.pbc.budget_scope.get(name, "team"), "requested_ids": n_ids, "documents": n_docs,
            "documents_downloaded": n_down, "documents_read": n_read,
            "units_all_tokens": units_spent(db, name),
            "tokens": tok["tokens_in"] + tok["tokens_out"], "cost_usd": tok["cost_usd"], "llm_calls": tok["calls"],
            "steps": tok["steps"], "models": settings.llm.models,
            "per_case": {r[0]: {"tokens": r[1], "cost_usd": round(r[2] or 0, 5)} for r in per_case},
            "per_person": per_person}


@router.get("/runlog/{dataset}")
def runlog(dataset: str, limit: int = Query(60, ge=1, le=1000), db: Database = Depends(db_dep)) -> dict:
    """Every external call PaperTrail made (from app.api_calls), grouped by endpoint, plus the latest calls."""
    name = _ds(dataset)
    pattern = r"/(documents)/[^/]+(/.*)?$"
    try:
        with db.connect() as con:
            groups = con.execute(f"""SELECT method, regexp_replace(endpoint, '{pattern}', '/\\1/{{id}}') ep, status,
                                            count(*), coalesce(sum(units), 0), min(ts), max(ts)
                                     FROM {APP_SCHEMA}.api_calls WHERE dataset = ? GROUP BY ALL ORDER BY 2, 3""",
                                 [name]).fetchall()
            recent = con.execute(f"""SELECT ts, method, endpoint, status, units, len(coalesce(transaction_ids, [])), duration_ms, error
                                     FROM {APP_SCHEMA}.api_calls WHERE dataset = ? ORDER BY ts DESC LIMIT ?""",
                                 [name, max(1, min(limit, 500))]).fetchall()
    except Exception:
        groups, recent = [], []
    return {"dataset": name,
            "by_endpoint": [{"method": g[0], "endpoint": g[1], "status": g[2], "calls": g[3], "units": int(g[4]),
                             "first": str(g[5]), "last": str(g[6])} for g in groups],
            "recent": [{"ts": str(r[0]), "method": r[1], "endpoint": r[2], "status": r[3], "units": r[4], "ids": r[5],
                        "duration_ms": r[6], "error": (r[7] or "")[:160]} for r in recent],
            "tokens": token_totals(db, name)} | _unit_split(db, name)


def _unit_split(db: Database, name: str) -> dict:
    try:
        with db.connect() as con:
            rows = con.execute(f"""SELECT coalesce(token_fp, ''), coalesce(sum(units), 0), count(*) FROM {APP_SCHEMA}.api_calls
                                   WHERE dataset = ? AND endpoint LIKE '%/pbc' AND status = 200 GROUP BY 1 ORDER BY 2 DESC""",
                               [name]).fetchall()
            failed = con.execute(f"""SELECT count(*) FROM {APP_SCHEMA}.api_calls WHERE dataset = ? AND endpoint LIKE '%/documents/%'
                                     AND (status IS NULL OR status = 0 OR status >= 400)""", [name]).fetchone()[0]
    except Exception:
        rows, failed = [], 0
    return {"units_by_token": [{"token": r[0][:8] or "unknown", "units": int(r[1]), "calls": r[2]} for r in rows],
            "failed_downloads": failed}


@router.post("/triage/{dataset}/run")
def triage_run(dataset: str, settings: Settings = Depends(settings_dep), db: Database = Depends(db_dep)) -> dict:
    """Pre-PBC triage: Gemini votes on each document-eligible suspect (0 units; tokens logged). Re-plan afterwards."""
    from papertrail.llm.triage import run_triage
    require_dataset(dataset)
    rows = run_triage(settings, db, dataset)
    return {"triaged": len(rows), "vetoed": [r["name"] for r in rows if r["vetoed"]],
            "rows": [{k: r[k] for k in ("person_id", "name", "model", "sql_score", "worth", "priority", "combined", "vetoed")}
                     | {"reason": ((r["output"] or {}).get("reason") or "")[:300],
                        "innocent_explanation": ((r["output"] or {}).get("innocent_explanation") or "")[:300]} for r in rows]}


@router.get("/triage/{dataset}")
def triage_get(dataset: str, db: Database = Depends(db_dep)) -> list[dict]:
    from papertrail.llm.triage import load_triage
    require_dataset(dataset)
    return sorted(({k: v for k, v in r.items() if k != "summary_sent"} for r in load_triage(db, dataset).values()),
                  key=lambda r: -r["combined"])


@router.get("/extract/{dataset}/audit")
def extract_audit(dataset: str, db: Database = Depends(db_dep)) -> dict:
    """Per document type: documents, lowest coverage, spot-check agreement, documents filled by tier 1, fields added."""
    require_dataset(dataset)
    try:
        with db.connect() as con:
            rows = con.execute(f"""SELECT doc_type, count(*), round(min(coverage), 3), any_value(spot_agreement),
                                          count(*) FILTER (WHERE action = 'fill'),
                                          count(*) FILTER (WHERE action = 'flagged_rules_only'),
                                          list(DISTINCT model_fields_json) FILTER (WHERE model_fields_json <> '[]')
                                   FROM {APP_SCHEMA}.extract_audit WHERE dataset = ? GROUP BY 1 ORDER BY 4 NULLS LAST, 3""",
                               [dataset]).fetchall()
    except Exception:
        return {"types": []}
    return {"types": [{"doc_type": r[0], "documents": r[1], "min_coverage": r[2], "spot_agreement": r[3],
                       "filled": r[4], "flagged": r[5],
                       "fields_added": sorted({f for j in (r[6] or []) for f in json.loads(j)})} for r in rows]}
