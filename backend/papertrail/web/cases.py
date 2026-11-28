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
