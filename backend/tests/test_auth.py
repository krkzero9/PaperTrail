"""Vonage Verify 2FA login (mocked) and protection of the human-decision routes."""

from __future__ import annotations

import httpx
import respx
from fastapi.testclient import TestClient
from pydantic import SecretStr

from papertrail.web.app import app
from papertrail.web.auth import VERIFY_URL
from papertrail.web.deps import db_dep, settings_dep


def _client(settings, db) -> TestClient:
    app.dependency_overrides[settings_dep] = lambda: settings
    app.dependency_overrides[db_dep] = lambda: db
    return TestClient(app)


@respx.mock
def test_2fa_login_and_protected_routes(settings, db):
    settings.auth.enabled = True
    settings.secrets.vonage_api_key = SecretStr("k")
    settings.secrets.vonage_api_secret = SecretStr("s")
    from papertrail.web.auth import hash_password
    settings.secrets.papertrail_reviewers = SecretStr("Rita Reviewer:+4915100000000:" + hash_password("rita-secret-pw"))
    start = respx.post(VERIFY_URL).mock(return_value=httpx.Response(202, json={"request_id": "req-12345678"}))
    respx.post(f"{VERIFY_URL}/req-12345678").mock(side_effect=lambda r: httpx.Response(
        200, json={"request_id": "req-12345678", "status": "completed"}) if b'"123456"' in r.content
        else httpx.Response(400, json={"title": "Invalid code"}))
    try:
        c = _client(settings, db)
        # decision routes are locked without a session
        assert c.post("/accuse/drafts/x/review").status_code == 401
        assert c.post("/docs/practice/plans/p/execute?confirm=true").status_code == 401
        assert c.post("/auth/start", json={"name": "Someone Else", "password": "x"}).status_code == 403
        assert c.post("/auth/start", json={"name": "rita reviewer", "password": "wrong"}).status_code == 403
        r = c.post("/auth/start", json={"name": "rita  reviewer", "password": "rita-secret-pw"})
        assert r.status_code == 200 and "+49" not in r.text and start.calls[0].request.headers["Authorization"].startswith("Basic ")
        assert c.post("/auth/check", json={"request_id": "req-12345678", "code": "000000"}).status_code == 401
        ok = c.post("/auth/check", json={"request_id": "req-12345678", "code": "123456"})
        assert ok.status_code == 200 and ok.json()["user"] == "Rita Reviewer"
        assert c.get("/auth/status").json()["user"] == "Rita Reviewer"
        # now the route is reachable (404: no such draft, not 401)
        assert c.post("/accuse/drafts/x/review").status_code == 400
    finally:
        app.dependency_overrides.clear()


def test_auth_off_reports_warning(settings, db):
    settings.auth.enabled = False
    try:
        st = _client(settings, db).get("/auth/status").json()
        assert st["enabled"] is False and "2FA is off" in st["warning"]
    finally:
        app.dependency_overrides.clear()
