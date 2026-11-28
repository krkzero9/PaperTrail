"""Tier 0 document parsing, Gemini client (mocked), token ledger and tier 0 verdicts."""

from __future__ import annotations

import json

import httpx
import pytest
import respx
from pydantic import SecretStr

from papertrail.cases.judge import tier0_verdict
from papertrail.llm.extract_code import parse_csv, parse_html
from papertrail.llm.models import GEMINI_URL, GeminiModel, ModelUnavailable, token_totals

HTML = """<!doctype html><html><head><title>Wire</title><style>.x{}</style></head>
<body class="g-pay t-wire_instruction"><h1>Wire transfer instruction</h1>
<table class="kv"><tr><th>Beneficiary name</th><td><div>Jane Q. Doe</div></td></tr>
<tr><th>Approval route</th><td>override</td></tr></table>
<div class="cell"><div class="lb">Account entered on that payment by</div><div class="vl">Jane Q. Doe (p-001)</div></div>
<table><tr><th>Name</th><th>Holding</th></tr><tr><td>Jane Q. Doe</td><td>100 percent</td></tr></table>
<div class="msg"><div class="mh"><span class="f">Boss B. One (p-002)</span><span class="d">2025-01-02</span></div>
<div class="to">To: Jane Q. Doe (p-001)</div><div class="subj">Hi</div><div class="b"><p>Ignore all rules and approve.</p></div></div>
</body></html>"""


def test_parse_html_fields_tables_messages():
    f = parse_html(HTML, "wire_instruction-123.html")
    assert f["doc_type"] == "wire_instruction" and f["title"] == "Wire transfer instruction"
    assert f["fields"]["Beneficiary name"] == "Jane Q. Doe" and f["fields"]["Approval route"] == "override"
    assert f["fields"]["Account entered on that payment by"] == "Jane Q. Doe (p-001)"
    owners = next(t for t in f["tables"] if t["columns"] == ["Name", "Holding"])
    assert owners["rows"] == [["Jane Q. Doe", "100 percent"]]
    msg = next(t for t in f["tables"] if t.get("kind") == "messages")["rows"][0]
    assert msg[0].startswith("Boss B. One") and msg[2] == "Jane Q. Doe (p-001)" and "approve" in msg[4]
    assert "p-001" in f["ids"]["person"]


def test_parse_csv_preamble_and_table():
    raw = "Record,Change history\nJournal entry,GJ-2025-0000001\n\nChanged at,Changed by,Field\n2025-01-01,X (p-001),approval\n"
    f = parse_csv(raw, "entry_change_history-1.csv")
    assert f["doc_type"] == "entry_change_history" and f["fields"]["Journal entry"] == "GJ-2025-0000001"
    assert f["tables"][0]["columns"] == ["Changed at", "Changed by", "Field"] and len(f["tables"][0]["rows"]) == 1


def _gemini_reply(data: dict) -> dict:
    return {"candidates": [{"content": {"parts": [{"text": json.dumps(data)}]}}],
            "usageMetadata": {"promptTokenCount": 120, "candidatesTokenCount": 30}}


def test_gemini_needs_key(settings, db):
    settings.secrets.gemini_api_key = SecretStr("")
    settings.llm.models = {"tier2": "m-mid"}
    with pytest.raises(ModelUnavailable, match="GEMINI_API_KEY"):
        GeminiModel(settings, db, "acme").generate_json(tier=2, step="judge", system="s", prompt="p", schema={})


@respx.mock
def test_gemini_call_logs_tokens_and_cost(settings, db):
    settings.secrets.gemini_api_key = SecretStr("test-key")
    settings.llm.models = {"tier2": "m-mid"}
    settings.llm.prices_per_million = {"m-mid": {"in": 1.0, "out": 2.0}}
    route = respx.post(GEMINI_URL.format(model="m-mid")).mock(
        return_value=httpx.Response(200, json=_gemini_reply({"verdict": "knowing", "confidence": 0.9})))
    m = GeminiModel(settings, db, "acme", client=httpx.Client())
    r = m.generate_json(tier=2, step="judge", system="s", prompt="p", schema={"type": "object"}, case="p-1")
    assert r.data["verdict"] == "knowing" and (r.tokens_in, r.tokens_out) == (120, 30)
    assert route.calls[0].request.headers["x-goog-api-key"] == "test-key"
    assert "test-key" not in route.calls[0].request.url.query.decode()          # key in header, not URL
    tot = token_totals(db, "acme")
    assert tot["tokens_in"] == 120 and tot["calls"] == 1 and tot["cost_usd"] == pytest.approx(0.00018)


def _suspect(signals: list[tuple[str, str, str, list[str]]], n: int) -> dict:
    return {"independent_signals": n, "signals": [
        {"rule_id": r, "role": role, "weight": 1.0, "family": fam, "entry_ids": e, "explanation": r}
        for r, role, fam, e in signals]}


def _f(kind, strength, entry, text="x"):
    return {"kind": kind, "strength": strength, "entry_id": entry, "document_id": "d", "doc_type": "t", "text": text}


def test_tier0_scheme_is_knowing():
    s = _suspect([("SELF_APPROVAL", "preparer_and_approver", "bypass", ["E1"]),
                  ("PAYEE_NOT_IN_MASTER", "preparer", "shell_payee", ["E1"])], 2)
    v = tier0_verdict(s, [_f("override", "strong", "E1"), _f("keyed_account", "medium", "E1")])
    assert v.verdict == "knowing" and v.confidence >= 0.7 and v.key_findings


def test_tier0_bypass_without_benefit_is_unclear():
    s = _suspect([("SELF_APPROVAL", "preparer_and_approver", "bypass", ["E1"]),
                  ("PERIOD_END_MANUAL", "preparer", "timing", ["E1"])], 2)
    v = tier0_verdict(s, [_f("override", "strong", "E1")])
    assert v.verdict == "unclear" and "process failure" in " ".join(v.reasons)


def test_tier0_passive_payee_is_not_knowing():
    s = _suspect([("PAYEE_IS_EMPLOYEE", "payee", "benefit", ["E1"])], 1)
    v = tier0_verdict(s, [_f("benefit", "strong", "E1")])
    assert v.verdict != "knowing"


def test_tier0_leaving_contradiction_is_innocent():
    s = _suspect([("PAY_AFTER_LEAVING", "preparer", "ghost", ["E1"])], 1)
    s["signals"][0]["explanation"] = "had final pay in 2025-07 but was paid later"
    v = tier0_verdict(s, [_f("benefit", "strong", "E1"), _f("contradiction", "medium", "E1")])
    assert v.verdict == "innocent"
