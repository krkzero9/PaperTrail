"""Tier 0 document parsing, Gemini client (mocked), token ledger and tier 0 verdicts."""

from __future__ import annotations

import json

import httpx
import pytest
import respx
from pydantic import SecretStr

from papertrail.cases.judge import tier0_verdict
from test_screening import planted  # noqa: F401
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


def test_tier0_leaving_contradiction_clears_only_the_leaver():
    s = _suspect([("PAY_AFTER_LEAVING", "paid_after_leaving", "payroll", ["E1"])], 1)
    s["signals"][0]["explanation"] = "had final pay in 2025-07 but was paid later"
    v = tier0_verdict(s, [_f("benefit", "strong", "E1"), _f("contradiction", "medium", "E1")])
    assert v.verdict == "innocent"
    # the approver of that pay is not cleared by "the leaver had not left"
    s2 = _suspect([("PAY_AFTER_LEAVING", "approver", "payroll", ["E1"])], 1)
    s2["signals"][0]["explanation"] = "had final pay in 2025-07 but was paid later"
    assert tier0_verdict(s2, [_f("contradiction", "medium", "E1")]).verdict != "innocent"


def test_tier0_own_reimbursement_is_not_benefit():
    from papertrail.cases.judge import CaseContext
    s = _suspect([("JUST_BELOW_THRESHOLD", "preparer", "splitting", ["E1"]),
                  ("SELF_APPROVAL", "preparer_and_approver", "approval", ["E1"])], 2)
    f = [_f("benefit", "strong", "E1")]
    assert tier0_verdict(s, f).verdict == "knowing"
    assert tier0_verdict(s, f, CaseContext(own_pay=frozenset({"E1"}))).verdict != "knowing"


def test_tier0_delegated_override_is_not_a_bypass():
    from papertrail.cases.judge import CaseContext
    s = _suspect([("SELF_APPROVAL", "preparer_and_approver", "approval", ["E1"]),
                  ("PAYEE_NOT_IN_MASTER", "preparer", "shell_payee", ["E1"])], 2)
    f = [_f("override", "strong", "E1"), _f("self_control", "strong", "E1")]
    assert tier0_verdict(s, f).verdict == "knowing"
    assert tier0_verdict(s, f, CaseContext(delegated=frozenset({"E1"}))).verdict != "knowing"


def test_tier0_needs_two_independent_signals():
    s = _suspect([("SELF_APPROVAL", "preparer_and_approver", "approval", ["E1"])], 1)
    assert tier0_verdict(s, [_f("benefit", "strong", "E1"), _f("override", "strong", "E1")]).verdict != "knowing"


def test_concealment_altered_invoice_number(planted, settings, db):  # noqa: F811
    """Two vouchers, same order + amount, invoice number with an added suffix -> strong concealment finding."""
    from papertrail.cases.evidence import findings_for
    from papertrail.db import APP_SCHEMA
    with db.write() as con:
        con.execute(f"""CREATE TABLE IF NOT EXISTS {APP_SCHEMA}.doc_facts (dataset VARCHAR, document_id VARCHAR, sha256 VARCHAR,
                        tier INTEGER, model VARCHAR, status VARCHAR, facts_json VARCHAR, extracted_at TIMESTAMP,
                        PRIMARY KEY (dataset, document_id, sha256))""")
        for doc, entry, inv in (("V1", "E1", "A100"), ("V2", "E2", "A100/2")):
            con.execute(f"INSERT INTO {APP_SCHEMA}.documents VALUES ('acme', ?, [?], 'ap_voucher.html', 'text/html', 1, ?, '', '/x', true, current_timestamp)",
                        [doc, entry, doc])
            facts = {"doc_type": "ap_voucher", "title": "", "tables": [], "ids": {}, "amounts": [], "text": "",
                     "fields": {"Supplier invoice": inv, "Purchase order": "PO-1", "Invoice amount": "9,246.00",
                                "Duplicate check result": "clear"}}
            con.execute(f"INSERT INTO {APP_SCHEMA}.doc_facts VALUES ('acme', ?, ?, 0, '', 'ok', ?, current_timestamp)",
                        [doc, doc, json.dumps(facts)])
    r = findings_for(db, "acme", "U1001", "Mia Example", ["E1", "E2"])
    conc = [f for f in r["findings"] if f["kind"] == "concealment"]
    assert len(conc) == 1 and conc[0]["entry_id"] == "E2" and conc[0]["strength"] == "strong" and "A100/2" in conc[0]["text"]


@respx.mock
def test_identical_model_request_is_cached(settings, db):
    settings.secrets.gemini_api_key = SecretStr("test-key")
    settings.llm.models = {"tier2": "m-mid"}
    route = respx.post(GEMINI_URL.format(model="m-mid")).mock(
        return_value=httpx.Response(200, json=_gemini_reply({"verdict": "unclear", "confidence": 0.5})))
    m = GeminiModel(settings, db, "acme", client=httpx.Client())
    a = m.generate_json(tier=2, step="judge", system="s", prompt="same", schema={"type": "object"})
    b = m.generate_json(tier=2, step="judge", system="s", prompt="same", schema={"type": "object"})
    assert route.call_count == 1 and a.data == b.data and b.tokens_in == 0
    st = token_totals(db, "acme")["steps"][0]
    assert st["cached"] == 1 and st["errors"] == 0 and st["tokens_in"] == 120


def test_tier0_hr_action_explains_pay_after_leaving_for_everyone():
    s = _suspect([("PAY_AFTER_LEAVING", "approver", "payroll", ["E1"]),
                  ("SELF_APPROVAL", "preparer_and_approver", "approval", ["E1"])], 2)
    s["signals"][0]["explanation"] = "had final pay in 2025-07 but was paid later"
    v = tier0_verdict(s, [_f("override", "strong", "E1"), _f("benefit", "strong", "E1"), _f("explained", "strong", "E1")])
    assert v.verdict != "knowing"


def test_negated_override_values_are_not_overrides():
    from papertrail.cases.evidence import _negated
    assert _negated("No exceptions") and _negated("Not applicable") and _negated("None recorded")
    assert not _negated("override") and not _negated("Exception approved by CFO")


def test_money_formats_us_and_european():
    from papertrail.llm.extract_code import MONEY
    assert MONEY.findall("1,234.56 / 1.234,56 / 99,00") == ["1,234.56", "1.234,56", "99,00"]


def _doc(db, doc, entry, facts):
    from papertrail.db import APP_SCHEMA
    with db.write() as con:
        con.execute(f"""CREATE TABLE IF NOT EXISTS {APP_SCHEMA}.doc_facts (dataset VARCHAR, document_id VARCHAR, sha256 VARCHAR,
                        tier INTEGER, model VARCHAR, status VARCHAR, facts_json VARCHAR, extracted_at TIMESTAMP,
                        PRIMARY KEY (dataset, document_id, sha256))""")
        con.execute(f"INSERT INTO {APP_SCHEMA}.documents VALUES ('acme', ?, [?], 'x.html', 'text/html', 1, ?, '', '/x', true, current_timestamp)",
                    [doc, entry, doc])
        full = {"doc_type": "t", "title": "", "tables": [], "ids": {}, "amounts": [], "text": "", "fields": {}, **facts}
        con.execute(f"INSERT INTO {APP_SCHEMA}.doc_facts VALUES ('acme', ?, ?, 0, '', 'ok', ?, current_timestamp)",
                    [doc, doc, json.dumps(full)])


class _Idx:
    def people_in(self, text):
        import re
        return set(re.findall(r"\bp-\d+\b", text or ""))


def test_redirected_payee_needs_foreign_holder_and_purchase_control(planted, settings, db):  # noqa: F811
    from papertrail.cases.evidence import party_control_findings
    chg = {"columns": ["Changed at", "Changed by", "Record", "Record type", "Field", "Old value", "New value"],
           "rows": [["2025-01-01", "A (p-1)", "sup-1", "vendors", "bank_notice", "-", "ACCT-9"],
                    ["2025-01-01", "B (p-2)", "sup-2", "vendors", "bank_notice", "-", "ACCT-8"]]}
    _doc(db, "D1", "E1", {"doc_type": "entry_change_history", "tables": [chg]})
    _doc(db, "D2", "E1", {"fields": {"Account": "ACCT-9", "Account holder": "Jo Private"}})
    _doc(db, "D3", "E1", {"fields": {"Account": "ACCT-8", "Account holder": "Beta Widgets GmbH"}})   # supplier's own
    _doc(db, "D4", "E1", {"doc_type": "purchase_order", "fields": {"Supplier ID": "sup-1", "Supplier": "Acme Tools Ltd", "Requested by": "A (p-1)"}})
    _doc(db, "D5", "E1", {"doc_type": "goods_receipt", "fields": {"Supplier": "Acme Tools Ltd", "Accepted by": "A (p-1)"}})
    _doc(db, "D6", "E1", {"fields": {"Supplier ID": "sup-2", "Supplier": "Beta Widgets GmbH"}})
    pf = party_control_findings(db, "acme", _Idx())
    kinds = {(f["kind"], f["strength"]) for f in pf["p-1"]}
    assert kinds == {("redirected_payee", "strong"), ("purchase_sod", "medium")}
    assert "p-2" not in pf            # the new account belongs to the supplier itself: legitimate change


def test_redirect_counts_as_scheme_and_signal_but_sod_alone_does_not():
    s = _suspect([("APPROVER_NOT_MANAGER", "preparer", "approval", ["E5"])], 1)
    red = {"kind": "redirected_payee", "strength": "strong", "entry_id": "E9", "document_id": "d", "doc_type": "t", "text": "x"}
    sod = {**red, "kind": "purchase_sod", "strength": "medium"}
    assert tier0_verdict(s, [red, sod]).verdict == "knowing"
    assert tier0_verdict(s, [sod]).verdict != "knowing"
    assert tier0_verdict(_suspect([], 0), [sod]).verdict != "knowing"


def test_voided_duplicate_is_corrected_not_concealment():
    s = _suspect([("DUP_INVOICE_REKEYED", "preparer", "duplicate", ["E1"]),
                  ("SELF_APPROVAL", "preparer_and_approver", "bypass", ["E1"])], 2)
    hid = [_f("concealment", "strong", "E1")]
    assert tier0_verdict(s, hid).verdict == "knowing"
    v = tier0_verdict(s, hid + [_f("corrected", "strong", "E1")])
    assert v.verdict != "knowing" and "voided" in " ".join(v.reasons)


def test_owning_a_party_you_act_for_is_a_scheme():
    s = _suspect([("APPROVAL_OVER_LIMIT", "approver", "bypass", ["E1"])], 1)
    v = tier0_verdict(s, [_f("owns_party", "strong", "E1")])
    assert v.verdict == "knowing"          # 1 ledger signal + the registry document signal
    assert tier0_verdict(s, [_f("owns_party", "medium", "E1")]).verdict != "knowing"   # owns, but never acts for it


def test_relative_account_benefit_but_own_reimbursement_is_a_lead():
    s = _suspect([("JUST_BELOW_THRESHOLD", "preparer", "threshold", ["E1"])], 1)
    pay = [{**_f("paid_to_insider", "medium", "E1"), "related_entries": ["E1"]}]
    assert tier0_verdict(s, pay).verdict == "knowing"        # company money (not own pay) to a spouse's account
    from papertrail.cases.judge import CaseContext
    v = tier0_verdict(s, pay, CaseContext(own_pay=frozenset({"E1"})))
    assert v.verdict != "knowing" and "household" in " ".join(v.reasons)
