from conftest import FIXTURES, place_dataset

from papertrail.ingest.service import ingest
from papertrail.profile.service import get_profile


def _roles(profile):
    return {r: m.column for r, m in profile.roles.items()}


def test_practice_style_ledger_roles(settings, db):
    place_dataset(settings, "demo", FIXTURES / "ledger_small.csv")
    ingest(settings, db, "demo")
    p = get_profile(settings, db, "demo")
    roles = _roles(p)
    assert roles["entry_id"] == "Entry number"
    assert roles["line_id"] == "Line ID"
    assert roles["date"] == "Posting date"
    assert roles["debit"] == "Debit" and roles["credit"] == "Credit"
    assert p.roles["amount"].confidence == "derived"
    assert roles["account"] == "Account"
    assert roles["description"] == "Memo"
    assert roles["document_ref"] == "Document number"
    assert roles["preparer_id"] == "Preparer ID" and roles["preparer_name"] == "Preparer"
    assert roles["approver_id"] == "Approver ID" and roles["approver_name"] == "Approver"
    assert p.missing_required == []
    assert any("counterparties must be parsed" in w for w in p.warnings)


def test_differently_named_ledger_is_still_understood(settings, db):
    """Generic engine: other names, semicolons, DD.MM.YYYY, decimal commas, signed amount."""
    place_dataset(settings, "other", FIXTURES / "ledger_foreign.csv")
    ingest(settings, db, "other")
    roles = _roles(get_profile(settings, db, "other"))
    assert roles["entry_id"] == "JE No"
    assert roles["date"] == "Booking Date"
    assert roles["account"] == "GL Account"
    assert roles["counterparty"] == "Vendor"
    assert roles["description"] == "Line Description"
    assert roles["amount"] == "Amount"
    assert roles["preparer_id"] == "Created By ID" and roles["preparer_name"] == "Created By"
    assert roles["approver_id"] == "Approved By ID" and roles["approver_name"] == "Approved By"
    assert roles["document_ref"] == "Reference"


def test_override_wins(settings, db):
    place_dataset(settings, "demo", FIXTURES / "ledger_small.csv")
    ingest(settings, db, "demo")
    settings.profile.overrides = {"demo": {"description": "Document number", "bogus": "x"}}
    p = get_profile(settings, db, "demo")
    assert p.roles["description"].column == "Document number"
    assert p.roles["description"].confidence == "override"
    assert p.roles["document_ref"].column != "Document number"   # a column serves one role
    assert any("unknown role" in w for w in p.warnings)
