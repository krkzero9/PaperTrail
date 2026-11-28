"""Admin endpoints: ingest a dataset and inspect the detected SchemaProfile."""

from __future__ import annotations

from dataclasses import asdict

from fastapi import APIRouter, Depends, HTTPException, Query

from papertrail.config import Settings, require_dataset
from papertrail.db import Database
from papertrail.ingest.download import DownloadError
from papertrail.ingest.service import ingest
from papertrail.ingest.unpack import UnsafeArchiveError
from papertrail.profile.service import NotIngested, get_profile, latest_dataset, list_tables
from papertrail.web.deps import db_dep, settings_dep

router = APIRouter(prefix="/admin", tags=["admin"])


def _dataset(name: str) -> str:
    try:
        return require_dataset(name)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@router.post("/ingest/{dataset}")
def ingest_dataset(dataset: str, refresh: bool = Query(False, description="re-download even if files exist"),
                   settings: Settings = Depends(settings_dep), db: Database = Depends(db_dep)) -> dict:
    """Download ledger + records (free, 0 units), unpack and load every CSV into DuckDB schema <dataset>."""
    name = _dataset(dataset)   # validated outside the try so its 400 is not turned into a 500
    try:
        return asdict(ingest(settings, db, name, refresh=refresh))
    except DownloadError as e:
        raise HTTPException(status_code=502, detail=str(e)) from e
    except (FileNotFoundError, UnsafeArchiveError, ValueError) as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    except Exception as e:  # e.g. a malformed ledger: say what failed instead of a bare 500
        raise HTTPException(status_code=500, detail=f"Ingest failed: {str(e).splitlines()[0][:300]}") from e


@router.get("/profile")
def profile(dataset: str | None = None, settings: Settings = Depends(settings_dep),
            db: Database = Depends(db_dep)) -> dict:
    """Detected column roles of the ledger. Defaults to the most recently ingested dataset."""
    name = _dataset(dataset) if dataset else latest_dataset(db)
    if not name:
        raise HTTPException(status_code=404, detail="Nothing ingested yet: POST /admin/ingest/{dataset} first")
    try:
        p = get_profile(settings, db, name)
    except NotIngested as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    out = p.to_dict()
    out["tables"] = list_tables(db, name)
    return out


@router.get("/profile/{dataset}")
def profile_for(dataset: str, settings: Settings = Depends(settings_dep), db: Database = Depends(db_dep)) -> dict:
    return profile(dataset=dataset, settings=settings, db=db)
