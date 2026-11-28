import shutil

import pytest

from conftest import FIXTURES, place_dataset

from papertrail.ingest.service import ingest, table_name_for


def _tables(db, dataset):
    with db.connect() as con:
        return dict(con.execute("SELECT table_name, row_count FROM app.ingest_tables WHERE dataset = ?",
                                [dataset]).fetchall())


def test_table_names():
    assert table_name_for("company/staff-directory.csv") == "rec_company_staff_directory"
    assert table_name_for("trial_balance/2025-01.csv") == "rec_trial_balance_2025_01"
    assert table_name_for("index.csv") == "rec_index"


def test_colliding_record_names_do_not_overwrite(settings, db):
    place_dataset(settings, "demo", FIXTURES / "ledger_small.csv")
    rec = settings.dataset_dir("demo") / "records"
    (rec / "a-b.csv").write_text("x\n1\n")
    (rec / "a_b.csv").write_text("y\n1\n2\n")
    result = ingest(settings, db, "demo")
    tables = _tables(db, "demo")
    assert tables["rec_a_b"] in (1, 2) and tables["rec_a_b_2"] in (1, 2)
    assert {tables["rec_a_b"], tables["rec_a_b_2"]} == {1, 2}
    assert result.warnings == []


def test_latin1_file_is_transcoded(settings, db):
    place_dataset(settings, "demo", FIXTURES / "ledger_small.csv")
    rec = settings.dataset_dir("demo") / "records"
    (rec / "suppliers.csv").write_bytes("Name,City\nMüller GmbH,Köln\n".encode("latin-1"))
    result = ingest(settings, db, "demo")
    with db.connect() as con:
        assert con.execute('SELECT Name, City FROM demo.rec_suppliers').fetchone() == ("Müller GmbH", "Köln")
    assert any("not UTF-8" in w for w in result.warnings)


def test_missing_ledger_keeps_previous_load(settings, db):
    place_dataset(settings, "demo", FIXTURES / "ledger_small.csv")
    ingest(settings, db, "demo")
    shutil.rmtree(settings.dataset_dir("demo") / "ledger")
    (settings.dataset_dir("demo") / "ledger").mkdir()   # empty: fetch() would skip, nothing to load
    (settings.dataset_dir("demo") / "ledger" / "notes.md").write_text("no csv here")
    with pytest.raises(FileNotFoundError):
        ingest(settings, db, "demo")
    with db.connect() as con:   # previous data still there
        assert con.execute("SELECT count(*) FROM demo.ledger").fetchone()[0] == 8


def test_bad_record_file_is_a_warning_not_a_failure(settings, db):
    place_dataset(settings, "demo", FIXTURES / "ledger_small.csv")
    rec = settings.dataset_dir("demo") / "records"
    (rec / "broken.csv").write_text('a,b\n1,"unterminated\n')
    result = ingest(settings, db, "demo")
    assert "ledger" in _tables(db, "demo")
    assert any(w.startswith("broken.csv: not loaded") for w in result.warnings)


def test_reingest_replaces_not_duplicates(settings, db):
    place_dataset(settings, "demo", FIXTURES / "ledger_small.csv")
    ingest(settings, db, "demo")
    ingest(settings, db, "demo")
    with db.connect() as con:
        assert con.execute("SELECT count(*) FROM demo.ledger").fetchone()[0] == 8
        assert con.execute("SELECT count(*) FROM app.ingest_tables WHERE dataset = 'demo' AND table_name = 'ledger'"
                           ).fetchone()[0] == 1


def test_unterminated_quote_in_ledger_fails_loudly(settings, db, tmp_path):
    bad = tmp_path / "bad_ledger.csv"
    lines = (FIXTURES / "ledger_small.csv").read_text().splitlines()
    lines[3] = lines[3].replace('"AP pymt', '"AP pymt broken', 1).replace('INV-1001",', "INV-1001,", 1)
    bad.write_text("\n".join(lines) + "\n")
    place_dataset(settings, "demo", bad)
    with pytest.raises(ValueError, match="line"):
        ingest(settings, db, "demo")


def test_short_rows_are_padded_and_reported(settings, db):
    place_dataset(settings, "demo", FIXTURES / "ledger_small.csv")
    (settings.dataset_dir("demo") / "records" / "short.csv").write_text("a,b,c\n1,2,3\n4,5\n")
    result = ingest(settings, db, "demo")
    with db.connect() as con:
        assert con.execute("SELECT c FROM demo.rec_short WHERE a = 4").fetchone()[0] is None
    assert any("rec_short: 1 rows had fewer fields" in w for w in result.warnings)


def test_trailing_totals_are_footer_not_data(settings, db):
    place_dataset(settings, "demo", FIXTURES / "ledger_small.csv")
    (settings.dataset_dir("demo") / "records" / "tb.csv").write_text(
        "Record,Trial balance\nPeriod,2025-01\n\nAccount,Debits,Credits\nCASH,10.00,0.00\nAP,0.00,10.00\n"
        "Total debits,10.00\nTotal credits,10.00\n")
    result = ingest(settings, db, "demo")
    with db.connect() as con:
        assert con.execute("SELECT count(*) FROM demo.rec_tb").fetchone()[0] == 2
        meta = con.execute("SELECT preamble_json FROM app.ingest_tables WHERE table_name = 'rec_tb'").fetchone()[0]
    assert '"Total debits": "10.00"' in meta
    assert not any("rec_tb" in w for w in result.warnings)
