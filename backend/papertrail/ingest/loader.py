"""Load one CSV into DuckDB: stage as text, infer types, create the typed table with a `_row` column that
points back to the data row in the source file (1 = first row after the header).

Every file is first parsed with Python's strict csv module and rewritten as clean UTF-8. DuckDB's reader
silently drops rows after an unterminated quote, so we never let it parse raw client files; after loading,
the DuckDB row count must equal the rows we parsed.
"""

from __future__ import annotations

import csv
import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import duckdb

from papertrail.db import ident, qualified
from papertrail.ingest.coltypes import ColumnType, cast_expr, infer_types
from papertrail.ingest.csvfile import CsvLayout

csv.field_size_limit(16 * 1024 * 1024)


class MalformedCsvError(ValueError):
    pass


@dataclass
class LoadedTable:
    table: str
    kind: str
    source_path: str
    rows: int
    columns: list[ColumnType]
    preamble: dict[str, str] = field(default_factory=dict)
    encoding: str = "utf-8"
    padded_rows: int = 0     # rows shorter than the header, filled with NULLs
    footer: dict[str, str] = field(default_factory=dict)   # trailing totals rows, not loaded as data


def _sql_str(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def _is_footer_like(rec: list[str], width: int) -> bool:
    """Short "label,value" rows such as "Total debits,34573292.97" (only meaningful for 3+ column tables)."""
    filled = [f for f in rec if f.strip()]
    return (width >= 3 and len(rec) < width and 1 <= len(filled) <= 2
            and bool(rec[0].strip()) and any(ch.isalpha() for ch in rec[0]))


@contextmanager
def _normalised(layout: CsvLayout) -> Iterator[tuple[Path, int, int, dict[str, str]]]:
    """Yield (clean_path, data_rows, padded_rows, footer). A trailing run of short label/value rows is a
    footer (totals), kept as metadata instead of data. Raises MalformedCsvError with the line number on
    broken quoting or rows wider than the header."""
    width = len(layout.columns)
    src_encoding = "utf-8-sig" if layout.encoding == "utf-8" else layout.encoding
    fd, tmp = tempfile.mkstemp(suffix=".csv")
    rows = padded = 0
    pending: list[list[str]] = []   # short rows that may turn out to be a footer
    footer: dict[str, str] = {}

    def emit(rec: list[str], writer) -> None:
        nonlocal rows, padded
        if len(rec) < width:
            rec = rec + [""] * (width - len(rec))
            padded += 1
        writer.writerow(rec)
        rows += 1

    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as out, \
                layout.path.open("r", encoding=src_encoding, newline="") as src:
            for _ in range(layout.header_line + 1):
                if not src.readline():
                    break
            reader = csv.reader(src, delimiter=layout.delimiter, quotechar='"', doublequote=True, strict=True)
            writer = csv.writer(out, lineterminator="\n")
            try:
                for rec in reader:
                    if not rec or all(not f.strip() for f in rec):
                        continue  # blank line
                    if len(rec) > width:
                        if any(f.strip() for f in rec[width:]):
                            raise MalformedCsvError(
                                f"line {layout.header_line + 1 + reader.line_num}: {len(rec)} fields, header has {width}")
                        rec = rec[:width]   # trailing empty fields (a trailing delimiter)
                    if _is_footer_like(rec, width):
                        pending.append(rec)
                        continue
                    for p in pending:        # short rows followed by data: they were data after all
                        emit(p, writer)
                    pending.clear()
                    emit(rec, writer)
            except csv.Error as e:
                raise MalformedCsvError(f"line {layout.header_line + 1 + reader.line_num}: {e}") from e
            for p in pending:
                key = p[0].strip() or f"footer_{len(footer) + 1}"
                footer[key] = " ".join(f.strip() for f in p[1:] if f.strip())
        yield Path(tmp), rows, padded, footer
    finally:
        os.unlink(tmp)


def load_csv(con: duckdb.DuckDBPyConnection, layout: CsvLayout, schema: str, table: str, kind: str,
             source_path: str, ambiguous_slash_order: str = "MDY") -> LoadedTable:
    if not layout.columns:
        raise MalformedCsvError(f"{source_path}: no header found")
    staging = ident(f"_stage_{table}")
    col_spec = "{" + ", ".join(f"{_sql_str(c)}: 'VARCHAR'" for c in layout.columns) + "}"
    with _normalised(layout) as (clean, parsed_rows, padded, footer):
        con.execute(f"""
            CREATE OR REPLACE TEMP TABLE {staging} AS
            SELECT * FROM read_csv({_sql_str(str(clean))},
                delim = ',', quote = '"', escape = '"', header = false, auto_detect = false,
                columns = {col_spec}, strict_mode = true, parallel = false)""")
    staged = con.execute(f"SELECT count(*) FROM {staging}").fetchone()[0]
    if staged != parsed_rows:
        con.execute(f"DROP TABLE {staging}")
        raise MalformedCsvError(f"{source_path}: parsed {parsed_rows} rows but DuckDB loaded {staged}")
    types = infer_types(con, staging, layout.columns, ambiguous_slash_order)
    select_list = ", ".join(cast_expr(t) for t in types)
    target = qualified(schema, table)
    con.execute(f"CREATE OR REPLACE TABLE {target} AS SELECT row_number() OVER () AS _row, {select_list} FROM {staging}")
    con.execute(f"DROP TABLE {staging}")
    rows = con.execute(f"SELECT count(*) FROM {target}").fetchone()[0]
    return LoadedTable(table=table, kind=kind, source_path=source_path, rows=rows, columns=types,
                       preamble=layout.preamble, encoding=layout.encoding, padded_rows=padded,
                       footer=footer)
