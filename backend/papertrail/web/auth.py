"""Login with Vonage Verify (v2) 2FA. Protects the human-decision routes (review / approve / withdraw).

Flow: POST /auth/start {name} -> Vonage sends a code by SMS to that reviewer's phone (phones live in .env,
PAPERTRAIL_REVIEWERS="Name:+4915...,Other:+49..."); POST /auth/check {request_id, code} -> httpOnly session
cookie (SameSite=Strict, 12 h). Sessions are in memory: a backend restart logs everyone out.
With auth.enabled false (no Vonage keys yet) the routes stay open and /auth/status says so loudly.
Secrets (VONAGE_API_KEY/SECRET, phones) are never logged or returned.
"""

from __future__ import annotations

import base64
import logging
import secrets
import threading
import time

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from papertrail.config import Settings
from papertrail.web.deps import settings_dep

log = logging.getLogger(__name__)
router = APIRouter(tags=["auth"])
VERIFY_URL = "https://api.nexmo.com/v2/verify"
COOKIE = "pt_session"
SESSION_SECONDS = 12 * 3600

_sessions: dict[str, tuple[str, float]] = {}          # token -> (reviewer name, expiry)
_pending: dict[str, tuple[str, float]] = {}           # Vonage request_id -> (reviewer name, expiry)
_attempts: dict[str, list[float]] = {}                # name -> recent start times (abuse guard)
_lock = threading.Lock()


def _reviewers(settings: Settings) -> dict[str, tuple[str, str]]:
    """normalised name -> (name as configured, phone)"""
    raw = settings.secrets.papertrail_reviewers.get_secret_value()
    out = {}
    for part in raw.split(","):
        if ":" in part:
            name, phone = part.split(":", 1)
            out[" ".join(name.split()).lower()] = (" ".join(name.split()), phone.strip())
    return out


def _basic(settings: Settings) -> str:
    k, s = settings.secrets.vonage_api_key.get_secret_value(), settings.secrets.vonage_api_secret.get_secret_value()
    if not (k and s):
        raise HTTPException(503, "Vonage keys missing in .env (VONAGE_API_KEY, VONAGE_API_SECRET)")
    return "Basic " + base64.b64encode(f"{k}:{s}".encode()).decode()


def current_user(request: Request, settings: Settings) -> str | None:
    tok = request.cookies.get(COOKIE)
    if not tok:
        return None
    with _lock:
        s = _sessions.get(tok)
        if not s or s[1] < time.time():
            _sessions.pop(tok, None)
            return None
        return s[0]


def require_reviewer(request: Request, settings: Settings = Depends(settings_dep)) -> str:
    """Dependency for human-decision routes. Returns the reviewer name ('unauthenticated' when auth is off)."""
    if not settings.auth.enabled:
        return "unauthenticated"
    user = current_user(request, settings)
    if not user:
        raise HTTPException(401, "log in with 2FA first")
    return user


class Start(BaseModel):
    name: str = Field(min_length=2, max_length=80)


class Check(BaseModel):
    request_id: str = Field(min_length=8, max_length=64)
    code: str = Field(min_length=4, max_length=10, pattern=r"^[0-9]+$")


@router.get("/auth/status")
def status(request: Request, settings: Settings = Depends(settings_dep)) -> dict:
    return {"enabled": settings.auth.enabled, "user": current_user(request, settings),
            "vonage_configured": bool(settings.secrets.vonage_api_key.get_secret_value()
                                      and settings.secrets.vonage_api_secret.get_secret_value()),
            "warning": None if settings.auth.enabled else "2FA is off (auth.enabled false): approvals are not protected"}


@router.post("/auth/start")
def start(body: Start, settings: Settings = Depends(settings_dep)) -> dict:
    name = " ".join(body.name.split()).lower()
    display, phone = _reviewers(settings).get(name, ("", ""))
    now = time.time()
    with _lock:
        recent = [t for t in _attempts.get(name, []) if now - t < 600]
        if len(recent) >= 3:
            raise HTTPException(429, "too many codes requested; wait 10 minutes")
        _attempts[name] = recent + [now]
    if not phone:      # same answer as success shape would leak who exists; keep it generic
        raise HTTPException(403, "not an approved reviewer")
    with httpx.Client(timeout=20) as c:
        r = c.post(VERIFY_URL, headers={"Authorization": _basic(settings)},
                   json={"brand": settings.auth.brand, "code_length": 6,
                         "workflow": [{"channel": "sms", "to": phone.lstrip("+")}]})
    if r.status_code not in (200, 202):
        log.warning("vonage verify start failed: %s", r.status_code)
        raise HTTPException(502, f"Vonage Verify refused the request ({r.status_code})")
    rid = r.json()["request_id"]
    with _lock:
        _pending[rid] = (display, now + 600)
    return {"request_id": rid, "sent_to": "SMS to the phone on file"}


@router.post("/auth/check")
def check(body: Check, response: Response, settings: Settings = Depends(settings_dep)) -> dict:
    with _lock:
        p = _pending.get(body.request_id)
    if not p or p[1] < time.time():
        raise HTTPException(400, "code expired; request a new one")
    with httpx.Client(timeout=20) as c:
        r = c.post(f"{VERIFY_URL}/{body.request_id}", headers={"Authorization": _basic(settings)},
                   json={"code": body.code})
    if r.status_code != 200 or r.json().get("status") != "completed":
        raise HTTPException(401, "wrong code")
    tok = secrets.token_urlsafe(32)
    with _lock:
        _pending.pop(body.request_id, None)
        _sessions[tok] = (p[0], time.time() + SESSION_SECONDS)
    response.set_cookie(COOKIE, tok, httponly=True, samesite="strict", max_age=SESSION_SECONDS,
                        secure=settings.auth.secure_cookie)
    return {"user": p[0]}


@router.post("/auth/logout")
def logout(request: Request, response: Response) -> dict:
    tok = request.cookies.get(COOKIE)
    with _lock:
        _sessions.pop(tok or "", None)
    response.delete_cookie(COOKIE)
    return {"ok": True}
