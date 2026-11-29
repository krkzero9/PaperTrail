"""Load every table and normalised view of a dataset from DuckDB into ClickHouse (MergeTree).

DuckDB writes each table to Parquet, the file is streamed to ClickHouse: the full ledger never sits in Python memory.
Table design, derived from the data (no dataset names or column positions hard-coded):
  - ENGINE MergeTree, ORDER BY (first date column, first entry/ID column) when the table has them, else tuple().
    The ledger and the entries view are read by date range and joined / grouped by entry ID, so this is their sort key.
  - LowCardinality for text columns with few distinct values (IDs, accounts, sources, kinds): distinct / rows below
    clickhouse.low_cardinality_max_share. Arrays of text become Array(LowCardinality(String)).
  - Nullable where DuckDB had NULLs (the rules test IS NULL); nullable sort keys are allowed per table.
"""

from __future__ import annotations

import logging
import re
import time
from pathlib import Path

from papertrail.clickhouse.client import SAFE_NAME, ClickHouse, table_ref
from papertrail.config import REPO_ROOT, Settings, require_dataset
from papertrail.db import APP_SCHEMA, Database, ident

log = logging.getLogger(__name__)

SCALAR = {"VARCHAR": "String", "DATE": "Date32", "DOUBLE": "Float64", "FLOAT": "Float32", "BIGINT": "Int64",
          "INTEGER": "Int32", "SMALLINT": "Int16", "TINYINT": "Int8", "HUGEINT": "Int128", "UBIGINT": "UInt64",
          "BOOLEAN": "Bool", "TIMESTAMP": "DateTime64(6)", "TIMESTAMP WITH TIME ZONE": "DateTime64(6)", "JSON": "String"}
DATE_TYPES = {"DATE", "TIMESTAMP", "TIMESTAMP WITH TIME ZONE"}
KEY_COL = re.compile(r"(?i)(^entry_id$|entry (number|no)|^entry$|_id$|\bid$|number$)")


def ch_type(duck_type: str, low_card: bool) -> str:
    t = duck_type.upper()
    if t.endswith("[]"):
        inner = SCALAR.get(t[:-2], "String")       # arrays are never Nullable in ClickHouse; NULL list -> []
        return f"Array({'LowCardinality(String)' if inner == 'String' and low_card else inner})"
    m = re.match(r"DECIMAL\((\d+),\s*(\d+)\)", t)
    base = f"Decimal({m.group(1)}, {m.group(2)})" if m else SCALAR.get(t, "String")
    if low_card and base == "String":
        return "LowCardinality(Nullable(String))"
    return f"Nullable({base})"


def _columns(con, dataset: str, table: str) -> list[tuple[str, str]]:
    return con.execute("SELECT column_name, data_type FROM information_schema.columns WHERE table_schema = ? "
                       "AND table_name = ? ORDER BY ordinal_position", [dataset, table]).fetchall()


def _low_card(con, dataset: str, table: str, cols: list[tuple[str, str]], rows: int, settings: Settings) -> set[str]:
    cfg = settings.clickhouse
    text = [c for c, t in cols if t.upper() in ("VARCHAR", "VARCHAR[]")]
    if not text or rows == 0:
        return set()
    scal = [c for c, t in cols if c in text and not t.upper().endswith("[]")]
    out: set[str] = set()
    if scal:
        vals = con.execute(f"SELECT {', '.join(f'approx_count_distinct({ident(c)})' for c in scal)} "
                           f"FROM {ident(dataset)}.{ident(table)}").fetchone()
        for c, n in zip(scal, vals):
            if n <= cfg.low_cardinality_max_distinct and n <= max(50, cfg.low_cardinality_max_share * rows):
                out.add(c)
    for c, t in cols:
        if c in text and t.upper().endswith("[]"):
            n = con.execute(f"SELECT approx_count_distinct(x) FROM (SELECT unnest({ident(c)}) AS x "
                            f"FROM {ident(dataset)}.{ident(table)})").fetchone()[0] or 0
            if n <= cfg.low_cardinality_max_distinct:
                out.add(c)
    return out


def sort_key(cols: list[tuple[str, str]]) -> list[str]:
    """(first date column, first entry/ID column) when present: the access path the rules use."""
    key = []
    date = next((c for c, t in cols if t.upper() in DATE_TYPES), None)
    if date:
        key.append(date)
    idc = next((c for c, t in cols if KEY_COL.search(c) and not t.upper().endswith("[]")), None)
    if idc and idc not in key:
        key.append(idc)
    return key


def table_ddl(db_name: str, table: str, cols: list[tuple[str, str]], low: set[str]) -> str:
    target = table_ref(db_name, table)          # validated identifiers (raises ValueError otherwise)
    key = sort_key(cols)
    body = ",\n  ".join(f"{ident(c)} {ch_type(t, c in low)}" for c, t in cols)
    order = f"({', '.join(ident(k) for k in key)})" if key else "tuple()"
    return (f"CREATE TABLE {target} (\n  {body}\n) ENGINE = MergeTree ORDER BY {order} "
            f"SETTINGS allow_nullable_key = 1")


def load_dataset(settings: Settings, db: Database, dataset: str, ch: ClickHouse | None = None) -> dict:
    """Replace the ClickHouse copy of every table / view of the dataset. Returns per-table rows and timings."""
    require_dataset(dataset)
    stage = (REPO_ROOT / settings.clickhouse.stage_dir / dataset)
    stage.mkdir(parents=True, exist_ok=True)
    own = ch is None
    ch = ch or ClickHouse(settings)
    t0 = time.monotonic()
    out: list[dict] = []
    try:
        if not SAFE_NAME.fullmatch(dataset):
            raise ValueError("Invalid input")
        ch.command(f'CREATE DATABASE IF NOT EXISTS "{dataset}"')
        with db.connect() as con:
            tables = [r[0] for r in con.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = ? ORDER BY 1", [dataset]).fetchall()]
            for table in tables:
                r0 = time.monotonic()
                cols = _columns(con, dataset, table)
                rows = con.execute(f"SELECT count(*) FROM {ident(dataset)}.{ident(table)}").fetchone()[0]
                low = _low_card(con, dataset, table, cols, rows, settings)
                path = stage / f"{table}.parquet"
                con.execute(f"COPY (SELECT * FROM {ident(dataset)}.{ident(table)}) TO '{path.as_posix()}' (FORMAT parquet)")
                target = table_ref(dataset, table)
                ch.command(f"DROP TABLE IF EXISTS {target}")
                ch.command(table_ddl(dataset, table, cols, low))
                ch.insert_parquet(dataset, table, path)
                got = int(ch.scalar(f"SELECT count() FROM {target}"))
                path.unlink(missing_ok=True)
                out.append({"table": table, "rows": rows, "loaded": got, "ok": got == rows,
                            "order_by": sort_key(cols), "low_cardinality": sorted(low),
                            "ms": int((time.monotonic() - r0) * 1000)})
    finally:
        if own:
            ch.close()
    res = {"dataset": dataset, "tables": out, "rows": sum(t["rows"] for t in out),
           "ok": all(t["ok"] for t in out), "ms": int((time.monotonic() - t0) * 1000)}
    with db.write() as con:
        con.execute(f"""CREATE TABLE IF NOT EXISTS {APP_SCHEMA}.clickhouse_loads (
            dataset VARCHAR, loaded_at TIMESTAMP DEFAULT current_timestamp, tables INT, rows BIGINT, ok BOOLEAN, ms BIGINT)""")
        con.execute(f"INSERT INTO {APP_SCHEMA}.clickhouse_loads VALUES (?, current_timestamp, ?, ?, ?, ?)",
                    [dataset, len(out), res["rows"], res["ok"], res["ms"]])
    return res
