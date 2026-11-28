"""Suspect ranking routes. Local only: zero metered units, zero model calls."""

from __future__ import annotations

import json
from dataclasses import asdict

from fastapi import APIRouter, Depends, HTTPException, Query

from papertrail.config import Settings, require_dataset
from papertrail.db import APP_SCHEMA, Database
from papertrail.profile.service import NotIngested
from papertrail.scoring.service import NotScreened, compute_suspects
from papertrail.screening.engine import run_screening
from papertrail.screening.entries import MissingRoles
from papertrail.web.deps import db_dep, settings_dep

router = APIRouter(tags=["suspects"])


def _ds(dataset: str) -> str:
    try:
        return require_dataset(dataset)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


def _compute(settings: Settings, db: Database, dataset: str) -> dict:
    try:
        try:
            return asdict(compute_suspects(settings, db, dataset))
        except NotScreened:
            run_screening(settings, db, dataset)
            return asdict(compute_suspects(settings, db, dataset))
    except NotIngested as e:
        raise HTTPException(404, str(e)) from e
    except MissingRoles as e:
        raise HTTPException(422, str(e)) from e


def _trim(s: dict, signals: int) -> dict:
    return {**s, "signals": s["signals"][:signals]}


@router.post("/suspects/{dataset}/run")
def run(dataset: str, settings: Settings = Depends(settings_dep), db: Database = Depends(db_dep)) -> dict:
    """Recompute the ranking from the stored rule hits (screening runs first if it never ran)."""
    out = _compute(settings, db, _ds(dataset))
    return {"dataset": out["dataset"], "suspects": len(out["suspects"]), "cleared": len(out["cleared"]),
            "duration_ms": out["duration_ms"], "ml_blended": out["ml_blended"]}


@router.get("/suspects/{dataset}")
def get_suspects(dataset: str, status: str | None = Query(None, pattern="^(candidate|lead)$"),
                 signals_per_suspect: int = Query(10, ge=1, le=200),
                 settings: Settings = Depends(settings_dep), db: Database = Depends(db_dep)) -> dict:
    """Ranked suspects (candidates first) with score, signals, benefit, entries, who was cleared nearby and why,
    plus the people cleared overall. Always recomputed (about 0.2 s), so it reflects the latest screening."""
    out = _compute(settings, db, _ds(dataset))
    suspects = [s for s in out["suspects"] if status is None or s["status"] == status]
    return {"dataset": out["dataset"], "params": out["params"], "ml_blended": out["ml_blended"],
            "duration_ms": out["duration_ms"], "counts": {
                "candidates": sum(s["status"] == "candidate" for s in out["suspects"]),
                "leads": sum(s["status"] == "lead" for s in out["suspects"]), "cleared": len(out["cleared"])},
            "suspects": [_trim(s, signals_per_suspect) for s in suspects], "cleared": out["cleared"]}


@router.get("/suspects/{dataset}/{person_id}")
def get_suspect(dataset: str, person_id: str, db: Database = Depends(db_dep)) -> dict:
    name = _ds(dataset)
    with db.connect() as con:
        exists = con.execute("SELECT count(*) FROM duckdb_tables() WHERE schema_name = ? AND table_name = 'suspects'",
                             [APP_SCHEMA]).fetchone()[0]
        row = con.execute(f"SELECT payload_json FROM {APP_SCHEMA}.suspects WHERE dataset = ? AND person_id = ?",
                          [name, person_id]).fetchone() if exists else None
    if not row:
        raise HTTPException(404, f"{person_id!r} is not on the suspect list for {name} (GET /suspects/{name} first)")
    return json.loads(row[0])
