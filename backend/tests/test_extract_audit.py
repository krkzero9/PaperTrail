"""Code parser layouts found by the extraction audit, and the audit itself (fake model)."""

from __future__ import annotations

import json

from papertrail.llm.extract_audit import agreement, conflicts, coverages, missed_tables
from papertrail.llm.extract_code import parse_html


def test_layouts_seen_in_challenge_documents():
    f = parse_html(
        '<div><span class="k">Accepted by <span class="dots">....</span>:</span><b><div>Ann B. (p-1)</div></b></div>'
        '<div class="big">USD 321.25</div><div class="biglb">Amount debited</div>'
        '<div><div class="lb">Amount</div><div class="big">USD 10.00</div></div>'
        '<div class="code"><div><span class="lb">Registration number</span> REG-81659597</div></div>'
        '<div class="cell"><span class="n">01</span><div class="lb">Entity</div><div class="vl">Yarview Ltd</div></div>'
        '<div class="ref">Registration no <b>REG-1</b></div><div class="sub">No. PS-2025-1 · Pay date 2025-07-25</div>'
        '<div>Employee number 416896</div><h3>Shareholders</h3><table><tr><th>Name</th><th>Holding</th></tr>'
        '<tr><td>A</td><td>50</td></tr></table>', "x-1.html")
    fl = f["fields"]
    assert fl["Accepted by"] == "Ann B. (p-1)" and fl["Amount debited"] == "USD 321.25" and fl["Amount"] == "USD 10.00"
    assert fl["Registration number"] == "REG-81659597" and fl["Entity"] == "Yarview Ltd" and fl["Registration no"] == "REG-1"
    assert fl["Pay date"] == "2025-07-25" and fl["Employee number"] == "416896"
    assert f["tables"][0]["heading"] == "Shareholders"


def test_coverage_ignores_letterhead_repeated_across_documents():
    # letterhead "Acme Inc. - <type> <no>" in 5 types; "Accepted on <date>" lost in every goods receipt (one type)
    docs = [{"document_id": f"d{i}", "facts": {"doc_type": f"type{i}", "coverage": {"total": 70, "got": 50,
             "missed": [f"Acme Inc. - Record {i}{i}{i}{i}"]}}} for i in range(5)]
    docs += [{"document_id": f"g{i}", "facts": {"doc_type": "goods_receipt", "coverage": {"total": 70, "got": 50,
              "missed": [f"Accepted on 2025-0{i + 1}-01"]}}} for i in range(5)]
    cov = coverages(docs, 0.1)
    assert cov["d1"][0] > 0.9                                   # letterhead removed
    assert cov["g1"][1] == ["Accepted on 2025-02-01"] and cov["g1"][0] < 0.8      # a broken layout is NOT letterhead


def test_agreement_counts_missed_values_conflicts_and_tables_not_letterhead():
    code = {"title": "", "fields": {"Accepted by": "Bob", "Order": "PO-1"}, "tables": []}
    model = {"Accepted by": "Ann B.", "Order": "PO-1", "Company": "Acme Letterhead Inc", "Due": "2025-01-02",
             "_table:Name / Holding": "A 50"}
    a, problems = agreement(code, model, real_missed=["Due 2025-01-02", "Name", "Holding", "A", "50"])
    assert set(problems) == {"Accepted by", "Due", "table: Name / Holding"}      # letterhead 'Company' not counted
    assert conflicts(code, model) == [{"label": "Accepted by", "code": "Bob", "model": "Ann B."}]
    assert missed_tables(code, model) == ["Name / Holding"] and a < 0.8


class _Fake:
    def __init__(self, fields):
        self.fields, self.calls = fields, 0

    def generate_json(self, **kw):
        from papertrail.llm.models import ModelReply
        self.calls += 1
        return ModelReply({"doc_type": "t", "fields": [{"label": k, "value": v} for k, v in self.fields.items()]},
                          "fake", 1, 1, 1, 0.0)


def test_audit_fills_only_real_gaps_and_one_spot_check_per_type(settings, db, tmp_path):
    from papertrail.db import APP_SCHEMA
    from papertrail.llm.extract import _ddl
    from papertrail.llm.extract_audit import run_audit
    _ddl(db)
    with db.write() as con:
        con.execute(f"""CREATE TABLE IF NOT EXISTS {APP_SCHEMA}.documents (dataset VARCHAR, document_id VARCHAR,
                        transaction_ids VARCHAR[], filename VARCHAR, content_type VARCHAR, size INTEGER, sha256 VARCHAR,
                        download_path VARCHAR, local_path VARCHAR, verified BOOLEAN, downloaded_at TIMESTAMP)""")
        for i in range(3):
            p = tmp_path / f"r{i}.html"
            p.write_text(f"<div>Due soon 2025-01-0{i + 1}</div>")
            facts = {"doc_type": "receipt", "title": "", "fields": {}, "tables": [], "ids": {}, "amounts": [], "text": "",
                     "coverage": {"total": 20, "got": 0, "missed": [f"Due soon 2025-01-0{i + 1}"]}}
            con.execute(f"INSERT INTO {APP_SCHEMA}.documents VALUES ('acme', ?, ['E1'], ?, 'text/html', 1, ?, '', ?, true, current_timestamp)",
                        [f"d{i}", p.name, f"s{i}", str(p)])
            con.execute(f"INSERT INTO {APP_SCHEMA}.doc_facts VALUES ('acme', ?, ?, 0, '', 'ok', ?, current_timestamp)",
                        [f"d{i}", f"s{i}", json.dumps(facts)])
    m = _Fake({"Due soon": "2025-01-01", "Company": "Letterhead Inc"})
    r = run_audit(settings, db, "acme", model=m)
    assert r["spot_checks"]["receipt"]["agreement"] < 0.8          # the type is weak -> every document read once
    assert r["filled"]["d0"] == ["Due soon"] and m.calls == 3           # Company (not in the text) never added
    free = run_audit(settings, db, "acme", model=_Fake({}), use_model=False)     # rules-only re-run: no model call,
    assert free["model_reads"] == 0 and free["spot_checks"]["receipt"]["agreement"] < 0.8   # last check kept
    assert free["filled"]["d0"] == ["Due soon"]                                             # and the filled fields
