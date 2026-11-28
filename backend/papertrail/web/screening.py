"""Screening and graph routes. Zero metered units and zero model calls: everything is local SQL."""

from __future__ import annotations

from dataclasses import asdict

from fastapi import APIRouter, Depends, HTTPException, Query

from papertrail.config import Settings, require_dataset
from papertrail.db import Database
from papertrail.graph.builder import neighbours
from papertrail.profile.service import NotIngested
from papertrail.screening.engine import ALL_RULES, run_screening
from papertrail.screening.entries import MissingRoles
from papertrail.screening.query import last_run, person_hits, summary
from papertrail.web.deps import db_dep, settings_dep

router = APIRouter(tags=["screening"])


def _ds(dataset: str) -> str:
    try:
        return require_dataset(dataset)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


def _run(settings: Settings, db: Database, dataset: str, only: list[str] | None = None) -> dict:
    try:
        return asdict(run_screening(settings, db, dataset, only))
    except NotIngested as e:
        raise HTTPException(404, str(e)) from e
    except MissingRoles as e:
        raise HTTPException(422, str(e)) from e


@router.get("/screening/rules")
def list_rules() -> list[dict]:
    return [r.meta() for r in ALL_RULES]


@router.post("/screening/{dataset}/run")
def run(dataset: str, rule: list[str] | None = Query(None), settings: Settings = Depends(settings_dep),
        db: Database = Depends(db_dep)) -> dict:
    """Rebuild entries, record views, all rule hits and the graph for a dataset (about 1 s on practice)."""
    return _run(settings, db, _ds(dataset), rule)


@router.get("/screening/{dataset}")
def get_screening(dataset: str, rule: str | None = None, person: str | None = None, severity: str | None = None,
                  hits_per_rule: int = Query(50, ge=1, le=1000), settings: Settings = Depends(settings_dep),
                  db: Database = Depends(db_dep)) -> dict:
    """Hits per rule and per person, each with its entry IDs. Runs the screening first if it never ran."""
    name = _ds(dataset)
    with db.connect() as con:
        ran = last_run(con, name) is not None
    if not ran:
        _run(settings, db, name)
    with db.connect() as con:
        return summary(con, name, rule, person, severity, hits_per_rule)


@router.get("/screening/{dataset}/people/{person_id}")
def get_person(dataset: str, person_id: str, db: Database = Depends(db_dep)) -> dict:
    name = _ds(dataset)
    with db.connect() as con:
        if last_run(con, name) is None:
            raise HTTPException(404, f"screening has not run for {name}: POST /screening/{name}/run")
        graph = neighbours(con, name, person_id)
        hits = person_hits(con, name, person_id)
    if graph["node"] is None and not hits:
        raise HTTPException(404, f"unknown person {person_id!r}")
    return {"person": graph["node"], "hits": hits, "links": graph["edges"]}


@router.get("/graph/{dataset}/nodes/{node_id}")
def get_node(dataset: str, node_id: str, limit: int = Query(200, ge=1, le=2000), db: Database = Depends(db_dep)) -> dict:
    name = _ds(dataset)
    with db.connect() as con:
        if last_run(con, name) is None:
            raise HTTPException(404, f"screening has not run for {name}: POST /screening/{name}/run")
        out = neighbours(con, name, node_id, limit)
    if out["node"] is None:
        raise HTTPException(404, f"unknown node {node_id!r}")
    return out
