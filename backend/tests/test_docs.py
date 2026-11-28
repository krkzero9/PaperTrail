"""PBC client, cache and plan execution against a mocked challenge API (no real calls, no units)."""

from __future__ import annotations

import hashlib
import json

import httpx
import pytest
import respx

from test_screening import planted  # noqa: F401  (fixture: screened 'acme' dataset)

from papertrail.docs.pbc_client import BudgetExceeded, PbcClient, RateLimiter, idempotency_key
from papertrail.docs.service import execute_plan, list_documents, make_plan, requested_ids

BASE = "https://audit-clue.exe.xyz"
PDF = b"%PDF-1.4 fake invoice"


def _ready(tid: str, doc_id: str) -> dict:
    return {"request_id": f"r-{tid}", "dataset": "acme", "dataset_version": "1", "status": "ready",
            "resolved_scope": {"transaction_ids": [tid], "sources": []},
            "documents": [{"document_id": doc_id, "filename": f"{doc_id}.pdf", "content_type": "application/pdf",
                           "bytes": None, "sha256": None, "download_path": f"/api/acme/documents/{doc_id}"}],
            "unavailable": [], "usage": {"metered_units": 1}, "metered": {"transaction_units": 1}}


def _client(settings, db, **kw) -> PbcClient:
    return PbcClient(settings, db, "acme", client=httpx.Client(base_url=BASE),
                     limiter=RateLimiter(1000, 4, sleep=lambda s: None), sleep=lambda s: None, **kw)


def test_idempotency_key_is_stable_and_body_bound():
    a = idempotency_key("acme", {"transaction_ids": ["A", "B"]})
    assert a == idempotency_key("acme", {"transaction_ids": ["A", "B"]})
    assert a != idempotency_key("acme", {"transaction_ids": ["B", "A"]}) != idempotency_key("other", {"transaction_ids": ["A", "B"]})
    assert len(a) <= 128 and a.isascii()


@respx.mock
def test_429_then_success_reuses_key_and_logs(settings, db):
    route = respx.post(f"{BASE}/api/acme/pbc").mock(side_effect=[
        httpx.Response(429, headers={"Retry-After": "1"}, json={"code": "RATE", "message": "slow", "retryable": True}),
        httpx.Response(200, json=_ready("T1", "D1"))])
    settings.pbc.budgets["acme"] = 5
    body = _client(settings, db).request_documents(["T1"])
    assert body["documents"][0]["document_id"] == "D1"
    keys = {c.request.headers["Idempotency-Key"] for c in route.calls}
    assert len(route.calls) == 2 and len(keys) == 1
    with db.connect() as con:
        rows = con.execute("SELECT status, units FROM app.api_calls WHERE endpoint = '/api/acme/pbc' ORDER BY ts").fetchall()
    assert rows == [(429, 0), (200, 1)]


@respx.mock
def test_budget_refuses_before_sending(settings, db):
    route = respx.post(f"{BASE}/api/acme/pbc").mock(return_value=httpx.Response(200, json=_ready("T1", "D1")))
    settings.pbc.budgets["acme"] = 1
    with pytest.raises(BudgetExceeded):
        _client(settings, db).request_documents(["T1", "T2"])
    assert not route.called


@respx.mock
def test_execute_plan_never_requests_twice(planted, settings, db):  # noqa: F811
    settings.pbc.budgets["acme"] = 50
    plan = make_plan(settings, db, "acme")
    assert plan.units > 0 and plan.units == len(plan.transaction_ids)
    assert plan.remaining_after == 50 - plan.units
    first = plan.transaction_ids[0]

    def pbc(request):
        tid = json.loads(request.content)["transaction_ids"][0]
        if tid == first:
            return httpx.Response(422, json={"code": "CLARIFICATION_REQUIRED", "message": "none", "retryable": False,
                                             "reason": "no_evidence"})
        return httpx.Response(200, json=_ready(tid, "D-" + tid.replace("/", "_")))

    respx.get(f"{BASE}/api/acme/usage").mock(return_value=httpx.Response(200, json={"metered_units": 0}))
    route = respx.post(f"{BASE}/api/acme/pbc").mock(side_effect=pbc)
    respx.get(url__startswith=f"{BASE}/api/acme/documents/").mock(
        return_value=httpx.Response(200, content=PDF, headers={"X-Content-SHA256": hashlib.sha256(PDF).hexdigest()}))
    out = execute_plan(settings, db, "acme", plan.plan_id, client=_client(settings, db))
    assert out["no_evidence"] == [first] and len(out["requested"]) == plan.units - 1
    assert out["downloads"]["downloaded"] == plan.units - 1 and not out["downloads"]["failed"]
    assert requested_ids(db, "acme") == set(plan.transaction_ids)
    docs = list_documents(db, "acme")
    assert all(d["verified"] and d["downloaded"] and len(d["transaction_ids"]) == 1 for d in docs)

    # second execution of the same plan: nothing is sent again
    calls = len(route.calls)
    again = execute_plan(settings, db, "acme", plan.plan_id, client=_client(settings, db))
    assert len(route.calls) == calls and sorted(again["already_held"]) == plan.transaction_ids
    # and a new plan skips entries already held
    assert not set(make_plan(settings, db, "acme").transaction_ids) & set(plan.transaction_ids)


@respx.mock
def test_checksum_mismatch_is_flagged(planted, settings, db):  # noqa: F811
    settings.pbc.budgets["acme"] = 50
    plan = make_plan(settings, db, "acme", max_units=1)
    respx.get(f"{BASE}/api/acme/usage").mock(return_value=httpx.Response(200, json={"metered_units": 0}))
    respx.post(f"{BASE}/api/acme/pbc").mock(return_value=httpx.Response(200, json=_ready(plan.transaction_ids[0], "DX")))
    respx.get(f"{BASE}/api/acme/documents/DX").mock(return_value=httpx.Response(200, content=PDF,
                                                                                headers={"X-Content-SHA256": "0" * 64}))
    out = execute_plan(settings, db, "acme", plan.plan_id, client=_client(settings, db))
    assert out["downloads"]["failed"] == [{"document_id": "DX", "error": "checksum mismatch"}]


def test_execute_requires_confirm(planted, settings, db):  # noqa: F811
    from fastapi.testclient import TestClient
    from papertrail.web.app import app
    from papertrail.web.deps import db_dep, settings_dep
    app.dependency_overrides[settings_dep] = lambda: settings
    app.dependency_overrides[db_dep] = lambda: db
    try:
        c = TestClient(app)
        plan = c.get("/docs/acme/plan").json()
        assert plan["units"] >= 1 and plan["note"].startswith("dry run")
        r = c.post(f"/docs/acme/plans/{plan['plan_id']}/execute")
        assert r.status_code == 400 and "confirm=true" in r.json()["detail"]
        assert c.post("/docs/acme/plans/plan-nope/execute?confirm=true").status_code == 404
    finally:
        app.dependency_overrides.clear()


@respx.mock
def test_budget_scope_team_vs_own(settings, db):
    route = respx.post(f"{BASE}/api/acme/pbc").mock(return_value=httpx.Response(200, json=_ready("T1", "D1")))
    settings.pbc.budgets["acme"] = 40
    settings.pbc.budget_scope.pop("acme", None)            # default = team: teammates' 1926 units count
    with pytest.raises(BudgetExceeded, match="by the team"):
        _client(settings, db).request_documents(["T1"], server_units=1926)
    assert not route.called
    settings.pbc.budget_scope["acme"] = "own"             # only our own spend counts
    _client(settings, db).request_documents(["T1"], server_units=1926)
    assert route.called
