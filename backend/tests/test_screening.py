"""Screening on a ledger that looks nothing like practice: other column names, semicolons, decimal commas,
DD.MM.YYYY dates, signed amounts, counterparty column instead of memo parsing, differently named record
files. Each planted fraud must be found; the clean background must not produce high-severity hits."""

from __future__ import annotations

import random
from pathlib import Path

import pytest

from papertrail.ingest.service import ingest
from papertrail.screening.engine import run_screening
from papertrail.screening.query import person_hits, summary

STAFF = [  # id, name, title, manager, payroll no
    ("U9000", "Greta Boss", "Managing director", "", "9000"),
    ("U2002", "Eva Chef", "Team lead", "U9000", "2002"),
    ("U3003", "Ana Pruef", "Team lead", "U9000", "3003"),
    ("U1001", "Max Muster", "Bookkeeper", "U2002", "1001"),
    ("U1003", "Lena Klein", "Bookkeeper", "U2002", "1003"),
    ("U1004", "Tom Lang", "Field engineer", "U2002", "1004"),
    ("U1006", "Ida Roth", "Bookkeeper", "U2002", "1006"),
    ("U5005", "Paul Weg", "Field engineer", "U2002", "5005"),
]
VENDORS = [("V-01", "Nordwind GmbH"), ("V-02", "Berater AG"), ("V-03", "Stahl KG"), ("V-04", "Papier OHG")]


def _amt(x: float) -> str:
    return f"{x:.2f}".replace(".", ",")


class Ledger:
    def __init__(self) -> None:
        self.rows: list[str] = []
        self.n = 0

    def entry(self, day: str, vendor: str, memo: str, amount: float, prep: tuple[str, str] | None,
              appr: tuple[str, str] | None, debit_acct: str, credit_acct: str, ref: str = "") -> str:
        self.n += 1
        je = f"JE/24/{self.n:04d}"
        p_name, p_id = prep or ("SYSTEM", "")
        a_name, a_id = appr or ("", "")
        for acct, sign in ((debit_acct, 1), (credit_acct, -1)):
            self.rows.append(";".join([je, day, acct, vendor, memo, _amt(sign * amount), p_name, p_id, a_name, a_id, ref]))
        return je

    def write(self, path: Path) -> None:
        head = "JE No;Booking Date;GL Account;Vendor;Line Description;Amount;Created By;Created By ID;Approved By;Approved By ID;Reference"
        path.write_text("\n".join([head, *self.rows]) + "\n", encoding="utf-8")


@pytest.fixture
def planted(settings, db, tmp_path):
    rnd = random.Random(7)
    who = {s[0]: (s[1], s[0]) for s in STAFF}
    L = Ledger()
    days = [f"{d:02d}.{m:02d}.2024" for m in range(1, 7) for d in (2, 9, 16, 23)]  # spread over 6 months
    # clean background: bookkeepers enter vendor invoices, the team lead approves, varied amounts
    for i in range(240):
        v = VENDORS[i % 3][1]
        prep = who[["U1001", "U1003", "U1006"][i % 3]]
        L.entry(rnd.choice(days), v, f"Invoice {10000 + i} goods", round(rnd.uniform(50, 9000), 2), prep, who["U2002"],
                "5000 Purchases", "1600 Payables", f"R-{10000 + i}")
    # 1) self-approval: Max approves his own consulting payments
    selfies = [L.entry(days[i], "Berater AG", f"Consulting retainer {i}", 3000 + i, who["U1001"], who["U1001"],
                       "6300 Consulting", "1800 Bank") for i in range(10)]
    # 2) over limit: team lead (limit 10 000) approves 25 000
    over = L.entry("15.03.2024", "Stahl KG", "Invoice 777 special steel", 25000, who["U1003"], who["U2002"],
                   "5000 Purchases", "1600 Payables", "R-777")
    # 3) re-keyed duplicate: invoice 4711 and 4711R, same vendor and amount, keyed by Ida
    orig = L.entry("05.02.2024", "Papier OHG", "Invoice 4711 paper", 1234.5, who["U1006"], who["U3003"],
                   "5000 Purchases", "1600 Payables", "R-4711")
    copy = L.entry("19.02.2024", "Papier OHG", "Invoice 4711R paper", 1234.5, who["U1006"], who["U2002"],
                   "5000 Purchases", "1600 Payables", "R-4711R")
    # 4) splitting: Tom's expense claims sit just under the 5 000 threshold
    for i in range(12):
        L.entry(days[i], "", f"Expense claim {i} employee 1004", 4800 + i * 10, who["U1004"], who["U2002"],
                "6800 Travel", "1800 Bank")
    for i in range(30):   # other claimants: varied amounts
        claimant = who[["U1001", "U1003", "U1006"][i % 3]]
        L.entry(rnd.choice(days), "", f"Expense claim x{i}", round(rnd.uniform(20, 3000), 2), claimant, who["U2002"],
                "6800 Travel", "1800 Bank")
    # 5) payment to a payee with an employee's name
    to_emp = L.entry("12.04.2024", "Lena Klein", "Payment - Lena Klein consulting", 7000, who["U1001"], who["U2002"],
                     "6300 Consulting", "1800 Bank")
    # 6) payroll continues after final pay (system postings)
    pay = [L.entry(f"28.{m:02d}.2024", "", f"Salary 2024-{m:02d} employee 5005{' final pay' if m == 3 else ''}", 3100,
                   None, None, "7000 Wages", "1810 Payroll bank") for m in range(1, 7)]
    for m in range(1, 7):
        L.entry(f"28.{m:02d}.2024", "", f"Salary 2024-{m:02d} employee 1003", 3300, None, None, "7000 Wages", "1810 Payroll bank")

    base = settings.dataset_dir("acme")
    (base / "ledger").mkdir(parents=True)
    L.write(base / "ledger" / "journal_export.csv")
    rec = base / "records"
    (rec / "hr").mkdir(parents=True)
    (rec / "hr" / "people.csv").write_text("Staff ID,Full name,Job title,Reports to,Payroll number\n" +
                                           "\n".join(",".join(s) for s in STAFF) + "\n")
    (rec / "vendors.csv").write_text("Vendor code;Vendor name;Country\n" +
                                     "\n".join(f"{c};{n};DE" for c, n in VENDORS) + "\n")
    (rec / "signing_authority.csv").write_text(
        "Job title,Signing limit\nManaging director,unlimited\nTeam lead,\"10,000.00\"\nBookkeeper,0\nField engineer,0\n")
    ingest(settings, db, "acme")
    result = run_screening(settings, db, "acme")
    return {"result": result, "selfies": selfies, "over": over, "orig": orig, "copy": copy, "to_emp": to_emp, "pay": pay}


def _hits(db, rule):
    with db.connect() as con:
        return summary(con, "acme", rule=rule)["by_rule"][0]["items"]


def test_records_found_by_content_not_name(planted):
    found = planted["result"].catalog["found"]
    assert found["staff"]["table"] == "rec_hr_people" and found["staff"]["columns"]["person_id"] == "Staff ID"
    assert found["staff"]["columns"]["manager_id"] == "Reports to"
    assert found["staff"]["columns"]["employee_no"] == "Payroll number"
    assert found["suppliers"]["table"] == "rec_vendors"
    assert found["limits"]["columns"]["limit"] == "Signing limit"


def test_no_rule_errors(planted):
    errors = [r for r in planted["result"].runs if r["status"] == "error"]
    assert errors == []


def test_self_approval(planted, db):
    h = _hits(db, "SELF_APPROVAL")
    assert len(h) == 1 and h[0]["person_ids"] == ["U1001"] and sorted(h[0]["entry_ids"]) == sorted(planted["selfies"])


def test_over_limit(planted, db):
    h = _hits(db, "APPROVAL_OVER_LIMIT")
    assert len(h) == 1 and h[0]["entry_ids"] == [planted["over"]]
    assert {"id": "U2002", "role": "approver"} in h[0]["persons"]


def test_bookkeepers_have_no_authority(planted, db):
    # bookkeepers (limit 0) approve nothing in the data, so this rule must stay quiet ...
    approvers = {p for h in _hits(db, "APPROVAL_WITHOUT_AUTHORITY") for p in h["person_ids"]}
    assert "U2002" not in approvers   # ... and the team lead has a limit


def test_rekeyed_invoice(planted, db):
    h = _hits(db, "DUP_INVOICE_REKEYED")
    assert len(h) == 1 and h[0]["hit_key"] == planted["copy"]
    assert set(h[0]["entry_ids"]) == {planted["orig"], planted["copy"]}
    assert {"id": "U1006", "role": "preparer"} in h[0]["persons"]


def test_just_below_threshold(planted, db):
    h = _hits(db, "JUST_BELOW_THRESHOLD")
    assert [x["person_ids"] for x in h] == [["U1004"]]
    assert h[0]["details"]["threshold"] == 5000


def test_payee_is_employee(planted, db):
    h = _hits(db, "PAYEE_IS_EMPLOYEE")
    assert len(h) == 1 and h[0]["entry_ids"] == [planted["to_emp"]]
    assert {"id": "U1003", "role": "payee"} in h[0]["persons"]


def test_pay_after_leaving(planted, db):
    h = _hits(db, "PAY_AFTER_LEAVING")
    assert len(h) == 1 and h[0]["hit_key"] == "5005"
    assert set(planted["pay"][3:]) <= set(h[0]["entry_ids"])          # April-June paid after March final pay
    assert {"id": "U5005", "role": "paid_after_leaving"} in h[0]["persons"]


def test_document_stage_rules_are_skipped_with_reason(planted):
    runs = {r["rule_id"]: r for r in planted["result"].runs}
    assert runs["SHARED_CONTACT_DETAILS"]["status"] == "skipped" and "PBC" in runs["SHARED_CONTACT_DETAILS"]["reason"]


def test_clean_people_have_no_high_hits(planted, db):
    with db.connect() as con:
        s = summary(con, "acme")
    high = {p["person_id"] for p in s["by_person"] if p["high"]}
    assert high <= {"U2002", "U1003", "U1006", "U5005"}   # over-limit approver, preparers, re-keyer, payroll subject


def test_graph_and_person_view(planted, db):
    assert planted["result"].graph["nodes"] >= len(STAFF) + len(VENDORS)
    with db.connect() as con:
        hits = person_hits(con, "acme", "U1006")
    assert any(h["rule_id"] == "DUP_INVOICE_REKEYED" for h in hits)


def test_api(planted, settings, db):
    from fastapi.testclient import TestClient
    from papertrail.web.app import app
    from papertrail.web.deps import db_dep, settings_dep
    app.dependency_overrides[settings_dep] = lambda: settings
    app.dependency_overrides[db_dep] = lambda: db
    try:
        c = TestClient(app)
        r = c.get("/screening/acme").json()
        assert {x["rule_id"] for x in r["by_rule"]} >= {"SELF_APPROVAL", "DUP_INVOICE_REKEYED"}
        assert any(p["person_id"] == "U1001" and p["entry_ids"] for p in r["by_person"])
        assert c.get("/screening/acme/people/U1006").status_code == 200
        assert c.get("/graph/acme/nodes/V-04").json()["node"]["label"] == "Papier OHG"
        assert c.get("/screening/Bad-Name").status_code == 400
        assert c.get("/screening/nope").status_code == 404
    finally:
        app.dependency_overrides.clear()
