"""Auditor login: username + password, then a one-time code by SMS via Vonage Verify v2.

DEV flag: VONAGE_ENABLED=false in .env skips the SMS step (password only) so local work and the demo are never
blocked by SMS problems; /auth/status then warns. Default true.

With auth.enabled every API and dashboard route needs a verified session (middleware in web/app.py); only
/health and the /auth/* login routes stay public.

Flow: POST /auth/start {name, password} -> password checked against its scrypt hash -> Vonage Verify sends a
6-digit code by SMS (POST https://api.nexmo.com/v2/verify/, Basic auth, workflow [{channel: sms, to: E.164 without
'+'}]) -> POST /auth/check {request_id, code} (POST .../v2/verify/{request_id}, success = status "completed")
-> httpOnly session cookie (SameSite=Strict, 12 h). Sessions live in memory: a backend restart logs everyone out.

Accounts live in .env only: PAPERTRAIL_REVIEWERS="Name:+4915...:scrypt$<salt>$<hash>,Other:..."
Make a hash with:  .venv/bin/python -m papertrail.web.auth     (asks for the password, prints the hash)
Secrets (VONAGE_API_KEY / VONAGE_API_SECRET, phones, passwords, codes) are never logged or returned.
"""

from __future__ import annotations

import base64
import getpass
import hashlib
import hmac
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
_ip_attempts: dict[str, list[float]] = {}             # client IP -> recent login / code attempts
_code_fails: dict[str, int] = {}                      # request_id -> wrong codes so far
IP_LIMIT, IP_WINDOW, CODE_TRIES = 10, 600, 3


def _ip_guard(request: Request) -> None:
    """At most IP_LIMIT login or code attempts per client IP in IP_WINDOW seconds (password guessing, SMS cost)."""
    ip = request.client.host if request.client else "?"
    now = time.time()
    with _lock:
        recent = [t for t in _ip_attempts.get(ip, []) if now - t < IP_WINDOW]
        if len(recent) >= IP_LIMIT:
            raise HTTPException(429, "too many login attempts from this address; wait 10 minutes")
        _ip_attempts[ip] = recent + [now]
_lock = threading.Lock()


SCRYPT = {"n": 2 ** 14, "r": 8, "p": 1, "dklen": 32}


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    return "scrypt$" + salt.hex() + "$" + hashlib.scrypt(password.encode(), salt=salt, **SCRYPT).hex()


_DUMMY = hash_password(secrets.token_urlsafe(12))     # verify against this for unknown users: same timing


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, salt, digest = stored.split("$")
        if algo != "scrypt":
            return False
        got = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), **SCRYPT).hex()
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(got, digest)


def _reviewers(settings: Settings) -> dict[str, tuple[str, str, str]]:
    """normalised name -> (name as configured, phone, password hash or '')"""
    raw = settings.secrets.papertrail_reviewers.get_secret_value()
    out = {}
    for part in raw.split(","):
        bits = part.split(":")
        if len(bits) >= 2:
            name = " ".join(bits[0].split())
            out[name.lower()] = (name, bits[1].strip(), bits[2].strip() if len(bits) > 2 else "")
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
    password: str = Field(min_length=1, max_length=200)


class Check(BaseModel):
    request_id: str = Field(min_length=8, max_length=64)
    code: str = Field(min_length=4, max_length=10, pattern=r"^[0-9]+$")


@router.get("/auth/status")
def status(request: Request, settings: Settings = Depends(settings_dep)) -> dict:
    sms = settings.secrets.vonage_enabled
    return {"enabled": settings.auth.enabled, "user": current_user(request, settings),
            "steps": ["password", "sms_code"] if sms else ["password"], "sms_enabled": sms,
            "vonage_configured": bool(settings.secrets.vonage_api_key.get_secret_value()
                                      and settings.secrets.vonage_api_secret.get_secret_value()),
            "warning": ("2FA is off (auth.enabled false): approvals are not protected" if not settings.auth.enabled
                        else None if sms else "DEV: SMS step skipped (VONAGE_ENABLED=false): password only")}


@router.post("/auth/start")
def start(body: Start, request: Request, response: Response, settings: Settings = Depends(settings_dep)) -> dict:
    _ip_guard(request)
    name = " ".join(body.name.split()).lower()
    display, phone, pw_hash = _reviewers(settings).get(name, ("", "", ""))
    now = time.time()
    with _lock:
        recent = [t for t in _attempts.get(name, []) if now - t < 600]
        if len(recent) >= 3:
            raise HTTPException(429, "too many codes requested; wait 10 minutes")
        _attempts[name] = recent + [now]
    ok = verify_password(body.password, pw_hash or _DUMMY)      # always hash: no timing hint about who exists
    if not (phone and pw_hash and ok):                         # one generic answer for unknown user / wrong password
        raise HTTPException(403, "wrong name or password")
    if not settings.secrets.vonage_enabled:     # DEV flag: password only, no SMS
        _new_session(response, settings, display)
        log.warning("login without SMS code (VONAGE_ENABLED=false)")
        return {"user": display, "sms": "skipped (VONAGE_ENABLED=false)"}
    with httpx.Client(timeout=20) as c:
        r = c.post(VERIFY_URL, headers={"Authorization": _basic(settings)},
                   json={"brand": settings.auth.brand, "code_length": 6,
                         "workflow": [{"channel": "sms", "to": phone.lstrip("+")}]})
    if not 200 <= r.status_code < 300:          # the docs give no fixed code for "started"
        log.warning("vonage verify start failed: %s", r.status_code)
        raise HTTPException(502, f"Vonage Verify refused the request ({r.status_code})")
    rid = r.json()["request_id"]
    with _lock:
        _pending[rid] = (display, now + 600)
    return {"request_id": rid, "sent_to": "SMS to the phone on file"}


@router.post("/auth/check")
def check(body: Check, request: Request, response: Response, settings: Settings = Depends(settings_dep)) -> dict:
    _ip_guard(request)
    with _lock:
        p = _pending.get(body.request_id)
    if not p or p[1] < time.time():
        raise HTTPException(400, "code expired; request a new one")
    with httpx.Client(timeout=20) as c:
        r = c.post(f"{VERIFY_URL}/{body.request_id}", headers={"Authorization": _basic(settings)},
                   json={"code": body.code})
    if r.status_code != 200 or r.json().get("status") != "completed":
        with _lock:                           # Vonage allows 3 tries; we drop the request after 3 wrong codes too
            _code_fails[body.request_id] = _code_fails.get(body.request_id, 0) + 1
            if _code_fails[body.request_id] >= CODE_TRIES:
                _pending.pop(body.request_id, None)
        raise HTTPException(401, "wrong code")
    with _lock:
        _pending.pop(body.request_id, None)
    _new_session(response, settings, p[0])
    return {"user": p[0]}


def _new_session(response: Response, settings: Settings, user: str) -> None:
    tok = secrets.token_urlsafe(32)
    with _lock:
        _sessions[tok] = (user, time.time() + SESSION_SECONDS)
    response.set_cookie(COOKIE, tok, httponly=True, samesite="strict", max_age=SESSION_SECONDS,
                        secure=settings.auth.secure_cookie)


@router.post("/auth/logout")
def logout(request: Request, response: Response) -> dict:
    tok = request.cookies.get(COOKIE)
    with _lock:
        _sessions.pop(tok or "", None)
    response.delete_cookie(COOKIE)
    return {"ok": True}


if __name__ == "__main__":      # make a password hash for PAPERTRAIL_REVIEWERS (the password is never stored)
    pw = getpass.getpass("New password: ")
    if pw != getpass.getpass("Repeat: ") or len(pw) < 10:
        raise SystemExit("passwords differ or shorter than 10 characters")
    print(hash_password(pw))
