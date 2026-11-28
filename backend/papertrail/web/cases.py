"""Document reading, case building and token-ledger routes (no metered units, no accusations)."""

from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException

from papertrail.cases.judge import build_cases
from papertrail.config import Settings, require_dataset
from papertrail.db import APP_SCHEMA, Database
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
    ext = extract_all(settings, db, name)
    cases = build_cases(settings, db, name, use_model=use_model)
    return {"extraction": ext, "cases": [_brief(c) for c in cases], "tokens": token_totals(db, name)}


def _brief(c: dict) -> dict:
    return {k: c[k] for k in ("person_id", "name", "title", "rank", "score", "verdict", "confidence",
                              "independent_signals")} | {"reasons": c["tier0"]["reasons"], "model_tier": c["model"]["tier"],
                                                         "documents": len(c["documents"]), "findings": len(c["findings"])}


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
    return [_brief(c) for c in cases]


@router.get("/cases/{dataset}/{person_id}")
def get_case(dataset: str, person_id: str, db: Database = Depends(db_dep)) -> dict:
    name = _ds(dataset)
    with db.connect() as con:
        row = con.execute(f"SELECT payload_json FROM {APP_SCHEMA}.cases WHERE dataset = ? AND person_id = ?",
                          [name, person_id]).fetchone()
    if not row:
        raise HTTPException(404, "no case for this person: run POST /cases/{dataset}/run first")
    case = json.loads(row[0])
    case["tokens"] = token_totals(db, name, person_id)
    return case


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
        cur = con.execute(f"SELECT * FROM {name}._entries WHERE entry_id = ?", [entry_id])
        row = cur.fetchone()
        if not row:
            raise HTTPException(404, f"entry {entry_id} not in the {name} ledger")
        entry = {c[0]: (str(v) if v is not None and not isinstance(v, (int, float, str, bool, list)) else v)
                 for c, v in zip(cur.description, row)}
        table = con.execute(f"SELECT table_name, source_path FROM {APP_SCHEMA}.ingest_tables WHERE dataset = ? AND kind = 'ledger'",
                            [name]).fetchone()
        lines = []
        if table:
            lc = con.execute(f'SELECT * FROM {name}."{table[0]}" WHERE _row IN (SELECT unnest(?)) ORDER BY _row',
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
    from papertrail.docs.pbc_client import units_spent
    name = _ds(dataset)
    tok = token_totals(db, name)
    with db.connect() as con:
        n_docs = con.execute(f"SELECT count(*) FROM {APP_SCHEMA}.documents WHERE dataset = ?", [name]).fetchone()[0]
        n_ids = con.execute(f"SELECT count(*) FROM {APP_SCHEMA}.pbc_requested WHERE dataset = ?", [name]).fetchone()[0]
        try:
            per_case = con.execute(f"""SELECT case_id, sum(tokens_in + tokens_out), sum(cost_usd) FROM {APP_SCHEMA}.llm_calls
                                       WHERE dataset = ? AND case_id <> '' GROUP BY 1""", [name]).fetchall()
        except Exception:
            per_case = []
    return {"dataset": name, "units": units_spent(db, name),
            "budget": settings.pbc.budgets.get(name, settings.pbc.default_budget),
            "budget_scope": settings.pbc.budget_scope.get(name, "team"), "requested_ids": n_ids, "documents": n_docs,
            "tokens": tok["tokens_in"] + tok["tokens_out"], "cost_usd": tok["cost_usd"], "llm_calls": tok["calls"],
            "steps": tok["steps"], "models": settings.llm.models,
            "per_case": {r[0]: {"tokens": r[1], "cost_usd": round(r[2] or 0, 5)} for r in per_case}}
