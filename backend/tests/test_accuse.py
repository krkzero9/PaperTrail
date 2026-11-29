"""Accusation drafts and the human-approval gate, against a mocked challenge API (nothing real is sent)."""

from __future__ import annotations

import json

import httpx
import pytest
import respx

from test_docs import BASE, _client
from test_screening import planted  # noqa: F401

from papertrail.accuse import service as acc
from papertrail.db import APP_SCHEMA


def _case(db, dataset="acme", person="U1001", name="Mia Example"):
    case = {"person_id": person, "name": name, "title": "AP clerk", "rank": 1, "score": 0.9, "status": "candidate",
            "verdict": "knowing", "confidence": 0.9, "independent_signals": 2, "benefit": [],
            "tier0": {"verdict": "knowing", "confidence": 0.9, "reasons": ["documents show the person bypassing a control"],
                      "key_findings": [0]},
            "model": {"tier": 0, "name": "", "output": None},
            "signals": [{"rule_id": "SELF_APPROVAL", "role": "preparer_and_approver", "weight": 1.0, "contribution": 2.0,
                         "family": "bypass", "entry_ids": ["E1", "E2"], "explanation": "Mia prepared and approved E1"}],
            "cleared_nearby": [{"name": "Ana Pruef", "summary": "approved within limits"}], "also_involved": [],
            "documents": [], "findings": [{"kind": "override", "strength": "strong", "entry_id": "E1",
                                           "document_id": "D1", "doc_type": "journal_voucher",
                                           "text": "journal_voucher: Approval route = override"}]}
    from papertrail.cases.judge import _ddl
    _ddl(db)
    with db.connect() as con:      # cite real ledger entries: accusations only ever cite entries that exist
        try:
            real = [r[0] for r in con.execute(f"SELECT entry_id FROM {dataset}._entries ORDER BY 1 LIMIT 2").fetchall()]
        except Exception:
            real = []
    if len(real) == 2:
        case = json.loads(json.dumps(case).replace('"E1"', json.dumps(real[0])).replace('"E2"', json.dumps(real[1])))
    e1 = case["findings"][0]["entry_id"]
    with db.write() as con:
        con.execute(f"INSERT INTO {APP_SCHEMA}.cases VALUES (?, ?, ?, 'knowing', 0.9, 'knowing', NULL, '', ?, current_timestamp)",
                    [dataset, person, name, json.dumps(case)])
        con.execute(f"""INSERT INTO {APP_SCHEMA}.documents VALUES (?, 'D1', [?], 'jv.html', 'text/html', 10, 'x',
                        '/api/acme/documents/D1', '/tmp/x', true, current_timestamp)""", [dataset, e1])
    return case


def test_draft_template_reasoning_and_evidence(planted, settings, db):  # noqa: F811
    c = _case(db)
    d = acc.create_draft(settings, db, "acme", "U1001", use_model=False)
    assert d["status"] == "draft" and d["transaction_ids"][0] == c["findings"][0]["entry_id"] and d["document_ids"] == ["D1"]
    assert 50 <= len(d["reasoning"]) <= 4000 and "Ana Pruef" in d["reasoning"] and d["reasoning_source"].startswith("template")


@respx.mock
def test_submit_needs_token_and_typed_name(planted, settings, db):  # noqa: F811
    _case(db)
    d = acc.create_draft(settings, db, "acme", "U1001", use_model=False)
    route = respx.post(f"{BASE}/api/acme/accuse").mock(return_value=httpx.Response(200, json={
        "recorded": True, "correct": True, "message": "ok", "accusation_id": "A1", "found": 1, "culprits": 6, "wrong": 0,
        "entries_matched": 1, "entries_cited": 2}))
    with pytest.raises(acc.AccuseError, match="token"):
        acc.approve_and_submit(settings, db, d["draft_id"], approval_token="nope-nope-nope", typed_name="Mia Example",
                               approved_by="tester", via_ui=True, client=_client(settings, db))
    tok = acc.issue_approval_token(db, d["draft_id"])
    with pytest.raises(acc.AccuseError, match="full name"):
        acc.approve_and_submit(settings, db, d["draft_id"], approval_token=tok, typed_name="Mia",
                               approved_by="tester", via_ui=True, client=_client(settings, db))
    assert not route.called
    out = acc.approve_and_submit(settings, db, d["draft_id"], approval_token=tok, typed_name="mia  example",
                                 approved_by="tester", via_ui=True, client=_client(settings, db))
    assert out["status"] == "submitted" and out["correct"] is True and out["accusation_id"] == "A1"
    sent = json.loads(route.calls[0].request.content)
    assert sent["name"] == "Mia Example" and sent["document_ids"] == ["D1"] and "Idempotency-Key" in route.calls[0].request.headers
    # the token is single use: a second approval cannot send again
    with pytest.raises(acc.AccuseError):
        acc.approve_and_submit(settings, db, d["draft_id"], approval_token=tok, typed_name="Mia Example",
                               approved_by="tester", via_ui=True, client=_client(settings, db))
    assert len(route.calls) == 1
    cal = acc.calibration(db, "acme")
    assert cal["correct"] == 1 and cal["per_rule"]["SELF_APPROVAL"]["precision"] == 1.0
    assert "Calibration" in acc.calibration_markdown(cal)


def test_final_requires_dashboard(settings, db):
    acc._ddl(db)
    with db.write() as con:
        con.execute(f"""INSERT INTO {APP_SCHEMA}.accusation_drafts (draft_id, dataset, person_id, name, transaction_ids,
                        document_ids, reasoning, status) VALUES ('draft-f', 'final', 'p', 'X Y', ['E'], ['D'], ?, 'draft')""",
                    ["x" * 60])
    tok = acc.issue_approval_token(db, "draft-f")
    with pytest.raises(acc.AccuseError, match="dashboard"):
        acc.approve_and_submit(settings, db, "draft-f", approval_token=tok, typed_name="X Y", approved_by="t", via_ui=False)


def test_final_review_route_rejects_non_ui(settings, db):
    from fastapi.testclient import TestClient
    from papertrail.web.app import app
    from papertrail.web.deps import db_dep, settings_dep
    acc._ddl(db)
    with db.write() as con:
        con.execute(f"""INSERT INTO {APP_SCHEMA}.accusation_drafts (draft_id, dataset, person_id, name, transaction_ids,
                        document_ids, reasoning, status) VALUES ('draft-g', 'final', 'p', 'X Y', ['E'], ['D'], ?, 'draft')""",
                    ["x" * 60])
    app.dependency_overrides[settings_dep] = lambda: settings
    app.dependency_overrides[db_dep] = lambda: db
    try:
        c = TestClient(app)
        assert c.post("/accuse/drafts/draft-g/review").status_code == 400
        r = c.post("/accuse/drafts/draft-g/review", headers={"Origin": "http://localhost:5173", "X-PaperTrail-UI": "1"})
        assert r.status_code == 200 and r.json()["approval_token"]
        bad = c.post("/accuse/drafts/draft-g/approve", json={"approval_token": r.json()["approval_token"],
                                                             "typed_name": "X Y", "approved_by": "tester"})
        assert bad.status_code == 400 and "dashboard" in bad.json()["detail"]
    finally:
        app.dependency_overrides.clear()


def test_reasoning_leads_with_document_scheme_and_excludes_cleared_signal():
    case = {"name": "Cal N.", "title": "manager", "cleared_nearby": [],
            "tier0": {"key_findings": [0], "reasons": ["documents show the person redirected a supplier's payments",
                                                       "an HR action (e.g. resignation withdrawn) explains the pay after the final pay"]},
            "signals": [{"rule_id": "PAY_AFTER_LEAVING", "role": "approver", "weight": 1.0, "contribution": 1.0,
                         "family": "payroll", "entry_ids": ["P1", "P2"], "explanation": "X was paid after leaving"}],
            "findings": [{"kind": "redirected_payee", "strength": "strong", "entry_id": "C1", "document_id": "D1",
                          "doc_type": "change", "text": "the person changed Acme's account to A-1", "related_entries": ["PAY9", "REF-1"]},
                         {"kind": "explained", "strength": "strong", "entry_id": "P1", "document_id": "D2", "doc_type": "hr", "text": "withdrawn"}]}
    assert acc._support_signals(case) == [] and acc._cleared_signals(case) == case["signals"]
    r = acc.template_reasoning(case, ["C1", "PAY9"], ["D1"])
    assert r.index("changed Acme") < r.index("Considered and excluded") and "payments to that account: PAY9" in r
    assert "REF-1" not in r and "Why knowing: documents show the person redirected" in r
    assert "explains the pay" not in r.split("Considered and excluded")[0]
