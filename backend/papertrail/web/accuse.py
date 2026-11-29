"""Accusation routes. Drafting is free and safe; sending happens only from the dashboard Approve button:
the dashboard asks for a one-time approval token, the reviewer types the accused person's name, and the
approve call must carry the dashboard origin and X-PaperTrail-UI header (required for final)."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field

from papertrail.accuse import service as acc
from papertrail.config import Settings, require_dataset
from papertrail.db import Database
from papertrail.docs.pbc_client import PbcError
from papertrail.web.auth import require_reviewer
from papertrail.web.deps import db_dep, settings_dep

router = APIRouter(tags=["accusations"])
DECISIONS = Path(__file__).resolve().parents[3] / "docs" / "decisions.md"


def _ds(dataset: str) -> str:
    try:
        return require_dataset(dataset)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


def _via_ui(settings: Settings, origin: str | None, ui_header: str | None) -> bool:
    return ui_header == "1" and origin in settings.accuse.ui_origins


def _err(e: Exception) -> HTTPException:
    return HTTPException(400 if isinstance(e, acc.AccuseError) else 502, str(e))


class Approval(BaseModel):
    approval_token: str = Field(min_length=10)
    typed_name: str = Field(min_length=2)
    approved_by: str = Field(min_length=2, max_length=80)


class Reviewer(BaseModel):
    by: str = Field(min_length=2, max_length=80)


class DraftEdit(BaseModel):
    by: str = Field(min_length=2, max_length=80)
    reasoning: str | None = Field(None, max_length=4000)
    transaction_ids: list[str] | None = Field(None, max_length=100)
    document_ids: list[str] | None = Field(None, max_length=20)


@router.post("/accuse/{dataset}/drafts")
def draft_all(dataset: str, min_confidence: float | None = None, use_model: bool = True,
              settings: Settings = Depends(settings_dep), db: Database = Depends(db_dep)) -> list[dict]:
    """Create drafts for all 'knowing' cases above the threshold. Sends nothing."""
    return acc.draft_all(settings, db, _ds(dataset), min_confidence, use_model)


@router.post("/accuse/{dataset}/drafts/{person_id}")
def draft_one(dataset: str, person_id: str, use_model: bool = True, settings: Settings = Depends(settings_dep),
              db: Database = Depends(db_dep)) -> dict:
    try:
        return acc.create_draft(settings, db, _ds(dataset), person_id, use_model=use_model)
    except acc.AccuseError as e:
        raise _err(e) from e


@router.get("/accuse/{dataset}/drafts")
def drafts(dataset: str, db: Database = Depends(db_dep)) -> list[dict]:
    return acc.list_drafts(db, _ds(dataset))


@router.post("/accuse/drafts/{draft_id}/review")
def review(draft_id: str, origin: str | None = Header(None), x_papertrail_ui: str | None = Header(None),
           settings: Settings = Depends(settings_dep), db: Database = Depends(db_dep),
           user: str = Depends(require_reviewer)) -> dict:
    """The dashboard opens a draft for approval: returns it with a one-time approval token."""
    try:
        d = acc.get_draft(db, draft_id)
        if d["dataset"] == "final" and not _via_ui(settings, origin, x_papertrail_ui):
            raise acc.AccuseError("final drafts can only be reviewed in the dashboard")
        return {"draft": d, "approval_token": acc.issue_approval_token(db, draft_id)}
    except acc.AccuseError as e:
        raise _err(e) from e


@router.post("/accuse/drafts/{draft_id}/approve")
def approve(draft_id: str, body: Approval, origin: str | None = Header(None),
            x_papertrail_ui: str | None = Header(None), settings: Settings = Depends(settings_dep),
            db: Database = Depends(db_dep), user: str = Depends(require_reviewer)) -> dict:
    """Human approval: sends this one accusation to the challenge API."""
    try:
        by = body.approved_by if user == "unauthenticated" else f"{user} (2FA)"
        return acc.approve_and_submit(settings, db, draft_id, approval_token=body.approval_token,
                                      typed_name=body.typed_name, approved_by=by,
                                      via_ui=_via_ui(settings, origin, x_papertrail_ui))
    except (acc.AccuseError, PbcError) as e:
        raise _err(e) from e


@router.post("/accuse/drafts/{draft_id}/edit")
def edit(draft_id: str, body: DraftEdit, origin: str | None = Header(None), x_papertrail_ui: str | None = Header(None),
         settings: Settings = Depends(settings_dep), db: Database = Depends(db_dep),
         user: str = Depends(require_reviewer)) -> dict:
    """The auditor edits an open draft: rewrite the reasoning, remove entries or documents. Sends nothing."""
    try:
        if acc.get_draft(db, draft_id)["dataset"] == "final" and not _via_ui(settings, origin, x_papertrail_ui):
            raise acc.AccuseError("final drafts can only be edited in the dashboard")
        by = body.by if user == "unauthenticated" else user
        return acc.edit_draft(db, draft_id, by=by, reasoning=body.reasoning,
                              transaction_ids=body.transaction_ids, document_ids=body.document_ids)
    except acc.AccuseError as e:
        raise _err(e) from e


@router.post("/accuse/drafts/{draft_id}/reject")
def reject(draft_id: str, body: Reviewer, db: Database = Depends(db_dep), user: str = Depends(require_reviewer)) -> dict:
    try:
        return acc.reject_draft(db, draft_id, body.by)
    except acc.AccuseError as e:
        raise _err(e) from e


@router.post("/accuse/drafts/{draft_id}/withdraw")
def withdraw(draft_id: str, origin: str | None = Header(None), x_papertrail_ui: str | None = Header(None),
             settings: Settings = Depends(settings_dep), db: Database = Depends(db_dep),
             user: str = Depends(require_reviewer)) -> dict:
    try:
        return acc.withdraw(settings, db, draft_id, via_ui=_via_ui(settings, origin, x_papertrail_ui))
    except acc.AccuseError as e:
        raise _err(e) from e


@router.get("/accuse/{dataset}/remote")
def remote(dataset: str, settings: Settings = Depends(settings_dep), db: Database = Depends(db_dep)) -> dict:
    """Standing accusations as the challenge server sees them (free GET)."""
    try:
        return acc.remote_accusations(settings, db, _ds(dataset))
    except PbcError as e:
        raise _err(e) from e


@router.get("/accuse/{dataset}/calibration")
def calibration(dataset: str, db: Database = Depends(db_dep)) -> dict:
    return acc.calibration(db, _ds(dataset))


@router.post("/accuse/{dataset}/calibration/write")
def write_calibration(dataset: str, db: Database = Depends(db_dep)) -> dict:
    """Append the calibration report to docs/decisions.md (newest first)."""
    c = acc.calibration(db, _ds(dataset))
    md = acc.calibration_markdown(c)
    s = DECISIONS.read_text() if DECISIONS.exists() else "# Decisions\n"
    i = s.find("\n## ")
    DECISIONS.write_text(s[:i] + "\n" + md + s[i:] if i >= 0 else s + "\n" + md)
    return {"written": str(DECISIONS), "report": c}
