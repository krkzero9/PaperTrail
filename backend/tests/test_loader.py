from pathlib import Path

import duckdb
import pytest

from papertrail.ingest.csvfile import inspect_csv
from papertrail.ingest.loader import load_csv

from conftest import FIXTURES


def _load(path: Path, ambiguous: str = "MDY"):
    con = duckdb.connect()
    con.execute("CREATE SCHEMA t")
    loaded = load_csv(con, inspect_csv(path), "t", "x", "test", path.name, ambiguous)
    return con, {c.name: c for c in loaded.columns}, loaded


def test_ledger_types_are_inferred():
    con, cols, loaded = _load(FIXTURES / "ledger_small.csv")
    assert loaded.rows == 8
    assert cols["Posting date"].sql_type == "DATE"
    assert cols["Posting date"].date_format == "%m/%d/%Y"   # 01/13/2025 proves month-first
    assert cols["Debit"].sql_type == "DECIMAL(38,2)"
    assert cols["Line"].sql_type == "BIGINT"
    assert cols["Entry number"].sql_type == "VARCHAR"
    d = con.execute('SELECT "Posting date", "Debit" FROM t.x WHERE _row = 3').fetchone()
    assert str(d[0]) == "2025-01-13" and float(d[1]) == 1200.50
    # empty cells are NULL, quoted commas stay inside the memo
    assert con.execute('SELECT count(*) FROM t.x WHERE "Approver ID" IS NULL').fetchone()[0] == 2
    assert con.execute("SELECT Memo FROM t.x WHERE _row = 3").fetchone()[0] == "AP pymt - Acme Bolts Ltd, inv INV-1001"


def test_row_numbers_point_back_to_source_rows():
    con, _, _ = _load(FIXTURES / "ledger_small.csv")
    assert con.execute('SELECT "Line ID" FROM t.x WHERE _row = 1').fetchone()[0] == "JEL-00000001"
    assert con.execute('SELECT "Line ID" FROM t.x WHERE _row = 8').fetchone()[0] == "JEL-00000008"


def test_foreign_format_decimal_comma_and_dotted_dates():
    con, cols, _ = _load(FIXTURES / "ledger_foreign.csv")
    assert cols["Booking Date"].sql_type == "DATE" and cols["Booking Date"].date_format == "%d.%m.%Y"
    assert cols["Amount"].sql_type.startswith("DECIMAL") and cols["Amount"].decimal_comma
    assert float(con.execute("SELECT sum(Amount) FROM t.x").fetchone()[0]) == 0.0
    assert float(con.execute("SELECT max(Amount) FROM t.x").fetchone()[0]) == 15000.0


def test_leading_zero_ids_stay_text():
    _, cols, _ = _load(FIXTURES / "records" / "company" / "staff-directory.csv")
    assert cols["Employee no"].sql_type == "VARCHAR"   # 007004 must not become 7004
    assert cols["Person ID"].sql_type == "VARCHAR"


@pytest.mark.parametrize("order,expected", [("MDY", "2025-03-04"), ("DMY", "2025-04-03")])
def test_ambiguous_slash_dates_follow_config(tmp_path: Path, order: str, expected: str):
    p = tmp_path / "amb.csv"
    p.write_text("id,when\n1,03/04/2025\n2,05/06/2025\n")
    con, cols, _ = _load(p, order)
    assert "AMBIGUOUS" in cols["when"].note
    assert str(con.execute("SELECT \"when\" FROM t.x WHERE id = 1").fetchone()[0]) == expected


def test_mixed_column_stays_text(tmp_path: Path):
    p = tmp_path / "mixed.csv"
    p.write_text("limit\n250000.00\nUnlimited\n")
    _, cols, _ = _load(p)
    assert cols["limit"].sql_type == "VARCHAR"
