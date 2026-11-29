"""Document planner and PBC routes. The plan is free; executing a plan spends metered units and needs
the plan ID plus confirm=true (a human decision, never automatic)."""

from __future__ import annotations

import mimetypes
from dataclasses import asdict
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse

from papertrail.config import Settings, require_dataset
from papertrail.db import APP_SCHEMA, Database
from papertrail.docs.pbc_client import PbcClient, PbcError, units_spent
from papertrail.docs.service import PlanNotFound, execute_plan, list_documents, make_plan
from papertrail.scoring.service import NotScreened
from papertrail.web.auth import require_reviewer
from papertrail.web.deps import db_dep, settings_dep

router = APIRouter(tags=["documents"])


def _ds(dataset: str) -> str:
    try:
        return require_dataset(dataset)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@router.get("/docs/{dataset}/plan")
def plan(dataset: str, max_units: int | None = Query(None, ge=0), person: list[str] | None = Query(None),
         settings: Settings = Depends(settings_dep), db: Database = Depends(db_dep)) -> dict:
    """DRY RUN: which entries we would request, why, and the unit cost. Requests nothing."""
    try:
        return asdict(make_plan(settings, db, _ds(dataset), max_units, person))
    except NotScreened as e:
        raise HTTPException(404, str(e)) from e


@router.post("/docs/{dataset}/plans/{plan_id}/execute")
def execute(dataset: str, plan_id: str, confirm: bool = False, settings: Settings = Depends(settings_dep),
            db: Database = Depends(db_dep), user: str = Depends(require_reviewer)) -> dict:
    """Spend metered units: request the documents of exactly the entries in this plan (minus any already held)."""
    name = _ds(dataset)
    if not confirm:
        raise HTTPException(400, "This spends metered units. Repeat with ?confirm=true after reviewing the plan.")
    try:
        return execute_plan(settings, db, name, plan_id)
    except PlanNotFound as e:
        raise HTTPException(404, str(e)) from e
    except PbcError as e:
        raise HTTPException(502, str(e)) from e


@router.get("/docs/{dataset}/usage")
def usage(dataset: str, settings: Settings = Depends(settings_dep), db: Database = Depends(db_dep)) -> dict:
    """Units spent: our own log and the server's count (free call)."""
    name = _ds(dataset)
    out = {"dataset": name, "local_units": units_spent(db, name),
           "budget": settings.pbc.budgets.get(name, settings.pbc.default_budget)}
    client = PbcClient(settings, db, name)
    try:
        out["server"] = client.usage()
    except PbcError as e:
        out["server_error"] = str(e)
    finally:
        client.close()
    with db.connect() as con:
        out["requested_ids"] = con.execute(f"SELECT count(*) FROM {APP_SCHEMA}.pbc_requested WHERE dataset = ?",
                                           [name]).fetchone()[0]
    return out


@router.get("/docs/{dataset}/documents")
def documents(dataset: str, transaction_id: str | None = None, db: Database = Depends(db_dep)) -> list[dict]:
    return list_documents(db, _ds(dataset), transaction_id)


@router.get("/docs/{dataset}/documents/{document_id}/file")
def document_file(dataset: str, document_id: str, settings: Settings = Depends(settings_dep),
                  db: Database = Depends(db_dep)) -> FileResponse:
    """Serve a downloaded document for preview (local file, no API call)."""
    name = _ds(dataset)
    with db.connect() as con:
        row = con.execute(f"SELECT local_path, filename, content_type FROM {APP_SCHEMA}.documents "
                          "WHERE dataset = ? AND document_id = ?", [name, document_id]).fetchone()
    if not row or not row[0]:
        raise HTTPException(404, "document not downloaded")
    path = Path(row[0]).resolve()
    root = (settings.dataset_dir(name) / "docs").resolve()
    if root not in path.parents or not path.is_file():
        raise HTTPException(404, "document not available")
    ctype = row[2] or mimetypes.guess_type(row[1] or "")[0] or "application/octet-stream"
    # HTML documents are untrusted markup: no scripts, no forms, no same-origin access. PDFs/images need the
    # browser viewer, so they only get nosniff and a no-network policy.
    # The dashboard shows documents in an iframe: framing is allowed for our own origin only.
    csp = ("sandbox; frame-ancestors 'self'" if "html" in ctype else
           "default-src 'none'; img-src 'self' data:; style-src 'unsafe-inline'; object-src 'self'; frame-ancestors 'self'")
    return FileResponse(path, media_type=ctype, filename=row[1], content_disposition_type="inline",
                        headers={"Content-Security-Policy": csp, "X-Content-Type-Options": "nosniff",
                                 "X-Frame-Options": "SAMEORIGIN"})


@router.post("/docs/{dataset}/download-missing")
def download_missing_route(dataset: str, settings: Settings = Depends(settings_dep), db: Database = Depends(db_dep),
                           user: str = Depends(require_reviewer)) -> dict:
    """Free: fetch again every document we were given but whose download failed or never ran (0 units)."""
    from papertrail.docs.service import download_missing
    name = _ds(dataset)
    client = PbcClient(settings, db, name)
    try:
        r = download_missing(settings, db, name, client)
        return {"downloaded": r.get("downloaded", 0), "failed": len(r.get("failed") or [])}
    except PbcError as e:
        raise HTTPException(502, str(e)) from e
    finally:
        client.close()
