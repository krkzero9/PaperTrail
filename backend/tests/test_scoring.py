"""Suspect scoring and innocence checks on the planted ledger from test_screening."""

from __future__ import annotations

from test_screening import planted  # noqa: F401  (fixture)

from papertrail.scoring.service import compute_suspects


def _by_id(res):
    return {s["person_id"]: s for s in res.suspects}


def test_ranking_and_status(planted, settings, db):  # noqa: F811
    res = compute_suspects(settings, db, "acme")
    s = _by_id(res)
    # self-approval + paying an employee: two families and a control bypass
    assert s["U1001"]["status"] == "candidate" and set(s["U1001"]["families"]) >= {"approval", "related_party"}
    # one strong signal (splitting) and the money goes to them (own employee number)
    assert s["U1004"]["status"] == "candidate"
    assert any(b["type"] == "own_employee_number" for b in s["U1004"]["benefit"])
    # re-keyed duplicate alone: one signal, a bypass, no benefit -> lead that needs documents
    assert s["U1006"]["status"] == "lead" and s["U1006"]["involvement"].get("bypassed_controls")
    assert "documents must show who received the money" in s["U1006"]["summary"]
    # candidates come first
    statuses = [x["status"] for x in res.suspects]
    assert statuses == sorted(statuses, key=lambda st: st != "candidate")


def test_payee_benefit_detected(planted, settings, db):  # noqa: F811
    s = _by_id(compute_suspects(settings, db, "acme"))
    assert any(b["type"] == "paid_directly" and planted["to_emp"] in b["entry_ids"] for b in s["U1003"]["benefit"])


def test_approver_within_limit_is_cleared_with_reason(planted, settings, db):  # noqa: F811
    res = compute_suspects(settings, db, "acme")
    cleared = {c["person_id"]: c for c in res.cleared}
    assert "U3003" in cleared and "U3003" not in _by_id(res)
    assert "within their limit of 10,000.00" in cleared["U3003"]["reason"]
    near = {c["person_id"]: c for c in _by_id(res)["U1006"]["cleared_nearby"]}
    assert "U3003" in near and near["U3003"]["reason"].startswith("for these entries:")


def test_over_limit_approver_not_cleared(planted, settings, db):  # noqa: F811
    res = compute_suspects(settings, db, "acme")
    assert "U2002" not in {c["person_id"] for c in res.cleared}
    assert _by_id(res)["U2002"]["involvement"]["bypassed_controls"] >= 1


def test_ml_scores_are_blended(planted, settings, db):  # noqa: F811
    before = _by_id(compute_suspects(settings, db, "acme"))["U1006"]
    with db.write() as con:
        con.execute("CREATE TABLE app.ml_scores (dataset VARCHAR, person_id VARCHAR, score DOUBLE, model VARCHAR, "
                    "features_json VARCHAR, created_at TIMESTAMP DEFAULT current_timestamp)")
        con.execute("INSERT INTO app.ml_scores (dataset, person_id, score, model) VALUES ('acme', 'U1006', 1.0, 'test')")
    res = compute_suspects(settings, db, "acme")
    after = _by_id(res)["U1006"]
    assert res.ml_blended and after["ml_score"] == 1.0
    assert abs(after["score"] - (0.8 * before["rule_score"] + 0.2)) < 1e-3


def test_suspects_api(planted, settings, db):  # noqa: F811
    from fastapi.testclient import TestClient
    from papertrail.web.app import app
    from papertrail.web.deps import db_dep, settings_dep
    app.dependency_overrides[settings_dep] = lambda: settings
    app.dependency_overrides[db_dep] = lambda: db
    try:
        c = TestClient(app)
        r = c.get("/suspects/acme").json()
        assert r["suspects"][0]["rank"] == 1 and r["counts"]["candidates"] >= 2
        assert all("summary" in s and "cleared_nearby" in s for s in r["suspects"])
        assert {x["person_id"] for x in r["cleared"]} >= {"U3003"}
        assert c.get("/suspects/acme?status=lead").json()["suspects"][0]["status"] == "lead"
        assert c.get("/suspects/acme/U1001").json()["person_id"] == "U1001"
        assert c.get("/suspects/acme/U3003").status_code == 404     # cleared, not a suspect
        assert c.get("/suspects/nope").status_code == 404
    finally:
        app.dependency_overrides.clear()
