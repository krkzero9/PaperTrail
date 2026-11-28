from pathlib import Path

from papertrail.ingest.csvfile import detect_delimiter, detect_header_line, inspect_csv, unique_names

from conftest import FIXTURES


def test_preamble_is_skipped_and_kept_as_metadata():
    layout = inspect_csv(FIXTURES / "records" / "company" / "staff-directory.csv")
    assert layout.header_line == 4
    assert layout.columns[:3] == ["Person ID", "Employee no", "Name"]
    assert layout.preamble["Record"] == "Staff directory"
    assert layout.preamble["Source"] == "Test Co, Inc."


def test_plain_csv_header_is_first_line():
    layout = inspect_csv(FIXTURES / "ledger_small.csv")
    assert layout.header_line == 0
    assert layout.columns[0] == "Entry number"
    assert layout.preamble == {}


def test_semicolon_delimiter_detected():
    layout = inspect_csv(FIXTURES / "ledger_foreign.csv")
    assert layout.delimiter == ";"
    assert "Created By ID" in layout.columns


def test_blank_line_inside_data_is_not_a_preamble():
    head = ["a,b,c", "1,2,3", "", "4,5,6"]
    assert detect_header_line(head) == 0


def test_two_column_preamble_then_header():
    head = ["Record,Trial balance", "Period,2025-01", "", "Account,Opening,Debits,Credits"]
    assert detect_header_line(head) == 3


def test_delimiter_ignores_commas_in_quotes():
    assert detect_delimiter('"a,b";c;d') == ";"


def test_unique_names_handles_blanks_and_duplicates():
    assert unique_names(["Amount", "", "amount", "_row"]) == ["Amount", "column_2", "amount_2", "_row_2"]


def test_bom_is_stripped(tmp_path: Path):
    p = tmp_path / "bom.csv"
    p.write_bytes("﻿ID,Name\n1,x\n".encode("utf-8"))
    assert inspect_csv(p).columns == ["ID", "Name"]
