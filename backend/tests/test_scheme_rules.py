"""Document rules ported from the team's rule catalog: ghost payroll (PAY1/PAY3), stock counts raised (K1).

Pure functions over parsed documents; PersonIndex is replaced by a tiny stub (no database)."""
import re

from papertrail.cases import evidence as ev


class Idx:
    def __init__(self, people: dict[str, str]):
        self.by_id = people
        self.by_name = {ev._norm(n): p for p, n in people.items()}

    def people_in(self, text):
        found = set(re.findall(r"p-\d+", text or ""))
        n = f" {ev._norm(text)} "
        found.update(p for nm, p in self.by_name.items() if f" {nm} " in n)
        return found


STAFF = Idx({"p-1": "Lucas K. Fairmore", "p-2": "Wei T. Cromwood", "p-3": "Ana B. Stockwell", "p-4": "Real T. Worker"})


def _change(rows):
    return {"doc_type": "entry_change_history", "fields": {}, "tables": [{
        "columns": ["Changed at", "Changed by", "Record", "Record type", "Field", "Old value", "New value"], "rows": rows}]}


def _personnel(pid, name, hr_rows, acct, home="1 Elm Road; Ashby", household=()):
    return {"doc_type": "personnel_file", "fields": {"Employee": name, "Person ID": pid, "Home address": home,
                                                     "Payroll account": acct},
            "tables": [{"heading": "HR actions", "columns": ["HR action", "Effective on", "Amount", "Reference"], "rows": hr_rows},
                       {"heading": "Emergency contacts and household", "columns": ["Contact", "Relationship", "Address"],
                        "rows": [list(h) for h in household]}]}


def _holder(acct, holder, addr):
    return {"doc_type": "account_holder", "fields": {"Account": acct, "Account holder": holder, "Holder address": addr}, "tables": []}


def test_ghost_record_paid_to_creators_household_is_strong():
    parsed = [
        ("d1", ["GJ-1"], _change([["2025-05-07 10:00", "Lucas K. Fairmore (p-1)", "p-2", "people", "record", "-", "created"]])),
        ("d2", ["GJ-1"], _personnel("p-2", "Wei T. Cromwood", [["None recorded", "-", "-", "-"]], "ACCT-111111")),
        ("d3", ["GJ-1"], _holder("ACCT-111111", "Mira Fairmore", "9 Oak Lane; Tolland")),
        ("d4", ["GJ-9"], _personnel("p-1", "Lucas K. Fairmore", [["hire", "2019-01-01", "-", "-"]], "ACCT-999999",
                                    home="9 Oak Lane; Tolland", household=[("Mira Fairmore", "spouse", "9 Oak Lane; Tolland")])),
    ]
    out = ev.people_payee_findings(None, "x", parsed, STAFF)
    kinds = [(f["kind"], f["strength"]) for f in out["p-1"]]
    assert ("ghost_paid_to_creator", "strong") in kinds


def test_record_with_hr_hire_action_is_not_a_ghost():
    parsed = [
        ("d1", ["GJ-1"], _change([["2025-05-07 10:00", "Lucas K. Fairmore (p-1)", "p-4", "people", "record", "-", "created"]])),
        ("d2", ["GJ-1"], _personnel("p-4", "Real T. Worker", [["hire", "2025-05-12", "-", "HR-1"]], "ACCT-222222")),
    ]
    assert ev.people_payee_findings(None, "x", parsed, STAFF).get("p-1") is None


def test_ghost_without_link_is_only_a_lead():
    parsed = [
        ("d1", ["GJ-1"], _change([["2025-05-07 10:00", "Lucas K. Fairmore (p-1)", "p-2", "people", "record", "-", "created"]])),
        ("d2", ["GJ-1"], _personnel("p-2", "Wei T. Cromwood", [["None recorded", "-", "-", "-"]], "ACCT-111111")),
        ("d3", ["GJ-1"], _holder("ACCT-111111", "Somebody Else", "77 Far Street; Elsewhere")),
    ]
    out = ev.people_payee_findings(None, "x", parsed, STAFF)
    assert [(f["kind"], f["strength"]) for f in out["p-1"]] == [("record_created_no_hire", "medium")]


def _corr(text):
    return {"doc_type": "entry_correspondence", "fields": {}, "tables": [], "text": text}


def _bonus(pid, name, payout):
    return {"doc_type": "bonus_plan_statement", "fields": {"Employee": name, "Person ID": pid}, "tables": [{
        "columns": ["Plan", "Period", "Target", "Site's net stock count variance", "Payout", "Paid in"],
        "rows": [["Site plan", "2025", "1000.00", "1200.00", payout, "2025-10"]]}]}


COUNT_CHANGE = _change([["2025-09-30 18:00", "Clerk A. Person (p-9)", "SC-1", "stock_counts", "counted_quantity",
                         "P-07: 120", "P-07: 480"]])


def test_count_raised_on_own_figures_with_stock_bonus_is_strong():
    sheet = {"doc_type": "stock_count_sheet", "fields": {"Net variance": "USD 900.00"}, "tables": []}
    parsed = [("c1", ["GJ-5"], COUNT_CHANGE), ("s1", ["GJ-5"], sheet),
              ("c2", ["GJ-5"], _corr("From: | Ana B. Stockwell (p-3) | Sent: | 2025-09-30 | Please enter P-07 480. I will "
                                     "countersign and attach the hall count sheet. | From: | Clerk A. Person (p-9) | I still do "
                                     "not have the hall count sheet.")),
              ("b1", ["GJ-7"], _bonus("p-3", "Ana B. Stockwell", "2500.00"))]
    out = ev.stock_count_findings(parsed, STAFF)
    assert [(f["kind"], f["strength"]) for f in out["p-3"]] == [
        ("count_raised_own_figures", "strong"), ("stock_bonus_depends", "strong"), ("count_support_missing", "medium")]


def test_count_change_explained_on_file_is_cleared():
    parsed = [("c1", ["GJ-5"], COUNT_CHANGE),
              ("c2", ["GJ-5"], _corr("From: | Ana B. Stockwell (p-3) | P-07: 480. This corrects the book quantity "
                                     "(unit of measure was boxes)."))]
    assert ev.stock_count_findings(parsed, STAFF) == {}


def test_count_lowered_is_ignored():
    lowered = _change([["2025-09-30", "Clerk A. Person (p-9)", "SC-1", "stock_counts", "counted_quantity", "P-07: 480", "P-07: 120"]])
    parsed = [("c1", ["GJ-5"], lowered), ("c2", ["GJ-5"], _corr("From: | Ana B. Stockwell (p-3) | P-07: 120"))]
    assert ev.stock_count_findings(parsed, STAFF) == {}
