"""ClickHouse routes (runs alongside DuckDB) and screening timing. Zero metered units, zero model calls."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query

from papertrail.clickhouse.client import ClickHouse, ClickHouseError
from papertrail.clickhouse.loader import load_dataset
from papertrail.clickhouse.runner import run_clickhouse_screening, screening_metrics
from papertrail.config import Settings, require_dataset
from papertrail.db import Database
from papertrail.web.deps import db_dep, settings_dep

router = APIRouter(tags=["clickhouse"])


def _ds(dataset: str) -> str:
    try:
        return require_dataset(dataset)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


def _ch(settings: Settings) -> ClickHouse:
    if not settings.clickhouse.enabled:
        raise HTTPException(409, "ClickHouse is disabled (clickhouse.enabled in config.yaml)")
    ch = ClickHouse(settings)
    if not ch.ping():
        ch.close()
        raise HTTPException(503, "ClickHouse is not reachable: docker compose up -d clickhouse")
    return ch


@router.post("/clickhouse/{dataset}/load")
def load(dataset: str, settings: Settings = Depends(settings_dep), db: Database = Depends(db_dep)) -> dict:
    """Copy every table / view of the dataset from DuckDB into ClickHouse MergeTree tables."""
    with _ch(settings) as ch:
        try:
            return load_dataset(settings, db, _ds(dataset), ch)
        except ClickHouseError as e:
            raise HTTPException(502, f"ClickHouse: {e}") from e


@router.post("/clickhouse/{dataset}/screen")
def screen(dataset: str, load: bool = Query(True, description="reload the tables from DuckDB first"),
           settings: Settings = Depends(settings_dep), db: Database = Depends(db_dep)) -> dict:
    """Full screening on ClickHouse in one call: load, run every rule (timed), check parity with DuckDB."""
    with _ch(settings) as ch:
        try:
            return run_clickhouse_screening(settings, db, _ds(dataset), load=load, ch=ch)
        except ClickHouseError as e:
            raise HTTPException(502, f"ClickHouse: {e}") from e


@router.get("/metrics/screening")
def metrics(dataset: str = Query("practice"), db: Database = Depends(db_dep)) -> dict:
    """Latest screening timing per engine: 'N rules on X rows in Y seconds' plus per-rule durations."""
    return screening_metrics(db, _ds(dataset))
