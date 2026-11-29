"""Final rule set adapter: scans with no text layer are passed on as our vision reading, in doctext's layout."""
from papertrail.finalrules import service as fr


def test_placeholder_is_recognised():
    assert fr.PLACEHOLDER.match("[scanned PDF, 1 page(s), no text layer: view it as an image]")
    assert fr.PLACEHOLDER.match("[.jpg file: 20480 bytes, view it as an image]")
    assert not fr.PLACEHOLDER.match("Receipt\nTotal: 12.00")


def test_vision_text_uses_label_value_and_rows():
    t = fr._vision_text({"title": "RECEIPT", "fields": {"Merchant": "The Copper Pot", "Total": "401.76", "Empty": ""},
                         "tables": [{"columns": ["Item", "Amount"], "rows": [["Dinner", "401.76"], ["Tip", None]]}],
                         "text": "thank you"})
    assert t.splitlines() == ["RECEIPT", "Merchant: The Copper Pot", "Total: 401.76", "Item | Amount", "Dinner | 401.76",
                              "Tip | ", "thank you"]


def test_store_and_view_round_trip(settings, db):
    """The dry run's findings and drafts land in DuckDB keyed by person id; only people with a draft are 'ready'."""
    import json
    rec = settings.dataset_dir("practice") / "records" / "company"
    rec.mkdir(parents=True)
    (rec / "staff-directory.csv").write_text(
        "Staff directory\n\nPerson ID,Name,Employee no,Title\np-1,Ana B. Stockwell,E001,Stores supervisor\np-2,Clerk A. Person,E002,AP clerk\n",
        encoding="utf-8")
    out = fr.workspace(settings) / "analysis" / "out" / "practice"
    (out / "accusations").mkdir(parents=True)
    (out / "case_findings.json").write_text(json.dumps([
        {"person": "Ana B. Stockwell", "level": "RED", "code": "K1", "rule": "count raised", "entries": ["GJ-2025-0000005"],
         "detail": "raised to own figures", "docs": ["doc-aa11"]},
        {"person": "Ana B. Stockwell", "level": "AMBER", "code": "K1a", "rule": "asked the counter", "entries": ["GJ-2025-0000005"],
         "detail": "email", "docs": ["doc-aa12"]},
        {"person": "Clerk A. Person", "level": "AMBER", "code": "AP1", "rule": "overrode duplicate check", "entries": ["GJ-2025-0000009"],
         "detail": "paid to the genuine supplier", "docs": []}]), encoding="utf-8")
    (out / "accusations" / "draft_ana_b_stockwell.json").write_text(json.dumps({
        "name": "Ana B. Stockwell", "employee_id": "E001", "transaction_ids": ["GJ-2025-0000005"], "document_ids": ["doc-aa11"],
        "reasoning": "Ana B. Stockwell meets the accusation standard: money-trail rules K1 on the same entries as their own act. Findings: K1: raised"}),
        encoding="utf-8")
    assert fr.store(settings, db, "practice") == {"findings": 3, "ready": 1}
    v = fr.ruleset_view(db, "practice")
    assert v["ran"] and set(v["ready"]) == {"p-1"}
    assert v["ready"]["p-1"]["money_rules"] == ["K1"] and v["ready"]["p-1"]["acts"] == ["K1a"]
    assert [f["code"] for f in v["findings"]["p-2"]] == ["AP1"]            # a clerk with an AMBER only: shown, never ready
    assert fr.ruleset_view(db, "final") == {"ran": False, "findings": {}, "ready": {}}
