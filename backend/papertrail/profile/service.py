"""Compute column statistics from a sample of the loaded ledger and build the SchemaProfile."""

from __future__ import annotations

import json

from papertrail.config import Settings, require_dataset
from papertrail.db import APP_SCHEMA, Database, ident, qualified
from papertrail.ingest.service import LEDGER_TABLE
from papertrail.profile.profiler import ColumnStats, SchemaProfile, build_profile

PERSON_ID_RE = r"^[A-Za-z]{1,4}[-_]?[0-9]{2,8}$"
ENTRY_CODE_RE = r"^[A-Za-z]{1,6}[-_/]?[0-9]{2,4}[-_/]?[0-9]{3,10}$"
PERSON_NAME_RE = r"^(SYSTEM|[A-Z][a-z]+( [A-Z]\.?)*( [A-Z][a-z-]+)+)$"


class NotIngested(LookupError):
    pass


def latest_dataset(db: Database) -> str | None:
    if not db.path.exists():
        return None
    with db.connect() as con:
        try:
            row = con.execute(
                f"SELECT dataset FROM {APP_SCHEMA}.ingest_tables ORDER BY ingested_at DESC LIMIT 1").fetchone()
        except Exception:
            return None
    return row[0] if row else None


def column_stats(db: Database, dataset: str, table: str, sample_rows: int) -> tuple[int, list[ColumnStats]]:
    target = qualified(dataset, table)
    with db.connect() as con:
        try:
            cols = con.execute(
                "SELECT column_name, data_type FROM information_schema.columns "
                "WHERE table_schema = ? AND table_name = ? AND column_name <> '_row' ORDER BY ordinal_position",
                [dataset, table]).fetchall()
        except Exception as e:
            raise NotIngested(str(e)) from e
        if not cols:
            raise NotIngested(f"{dataset}.{table} not found: run POST /admin/ingest/{dataset} first")
        row_count = con.execute(f"SELECT count(*) FROM {target}").fetchone()[0]
        con.execute(f"CREATE OR REPLACE TEMP TABLE _sample AS SELECT * FROM {target} "
                    f"USING SAMPLE {int(sample_rows)} ROWS (reservoir, 42)")
        n = con.execute("SELECT count(*) FROM _sample").fetchone()[0] or 1
        stats: list[ColumnStats] = []
        for name, dtype in cols:
            c = ident(name)
            v = f"CAST({c} AS VARCHAR)"
            nn, distinct, avg_len, pid, ecode, pname = con.execute(
                f"SELECT count({c}), count(DISTINCT {c}), avg(length({v})), "
                f"count(*) FILTER (WHERE regexp_matches({v}, '{PERSON_ID_RE}')), "
                f"count(*) FILTER (WHERE regexp_matches({v}, '{ENTRY_CODE_RE}')), "
                f"count(*) FILTER (WHERE regexp_matches({v}, '{PERSON_NAME_RE}')) FROM _sample").fetchone()
            nn_safe = nn or 1
            stats.append(ColumnStats(
                name=name, sql_type="VARCHAR" if dtype.upper() == "VARCHAR" else dtype.upper(),
                non_null_ratio=round(nn / n, 4), distinct_ratio=round(distinct / nn_safe, 4),
                avg_len=round(avg_len or 0, 1), person_id_share=round(pid / nn_safe, 4),
                entry_code_share=round(ecode / nn_safe, 4), person_name_share=round(pname / nn_safe, 4),
                numeric=dtype.upper().startswith(("DECIMAL", "BIGINT", "INTEGER", "DOUBLE", "HUGEINT")),
                is_date=dtype.upper() in ("DATE", "TIMESTAMP")))
    return row_count, stats


def get_profile(settings: Settings, db: Database, dataset: str) -> SchemaProfile:
    require_dataset(dataset)
    row_count, stats = column_stats(db, dataset, LEDGER_TABLE, settings.profile.sample_rows)
    profile = build_profile(dataset, LEDGER_TABLE, row_count, stats, settings.profile.overrides_for(dataset))
    with db.connect() as con:
        row = con.execute(f"SELECT columns_json FROM {APP_SCHEMA}.ingest_tables WHERE dataset = ? AND table_name = ?",
                          [dataset, LEDGER_TABLE]).fetchone()
    if row:
        for c in json.loads(row[0]):
            if c.get("date_format"):
                note = f" ({c['note']})" if c.get("note") else ""
                profile.warnings.insert(0, f"date column {c['name']!r} parsed as {c['date_format']}{note}")
    return profile


def list_tables(db: Database, dataset: str) -> list[dict]:
    with db.connect() as con:
        rows = con.execute(
            f"SELECT table_name, kind, source_path, row_count, columns_json FROM {APP_SCHEMA}.ingest_tables "
            "WHERE dataset = ? ORDER BY table_name", [dataset]).fetchall()
    return [{"table": t, "kind": k, "source": s, "rows": n,
             "columns": [{"name": c["name"], "type": c["sql_type"]} for c in json.loads(cj)]}
            for t, k, s, n, cj in rows]
