"""DuckDB access.

One file (settings.duckdb_path). Schema per dataset (`practice`, `final`) for loaded tables, schema `app`
for application tables. Connections are short-lived: DuckDB lets only one process write the file, so we
never hold a connection across requests (a notebook can open the file while the backend is idle).
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import duckdb

from papertrail.config import require_dataset

APP_SCHEMA = "app"

# serialises writers inside this process; DuckDB itself serialises across processes with a file lock
_write_lock = threading.RLock()

_APP_DDL = [
    f"CREATE SCHEMA IF NOT EXISTS {APP_SCHEMA}",
    # every external call, for the demo and for unit accounting
    f"""CREATE TABLE IF NOT EXISTS {APP_SCHEMA}.api_calls (
        ts TIMESTAMP DEFAULT current_timestamp,
        dataset VARCHAR,
        method VARCHAR,
        endpoint VARCHAR,
        transaction_ids VARCHAR[],
        units INTEGER,
        status INTEGER,
        bytes BIGINT,
        duration_ms INTEGER,
        idempotency_key VARCHAR,
        error VARCHAR)""",
    # which AUDIT_TOKEN made the call (sha256 prefix, not the secret): units are metered per token/team
    f"ALTER TABLE {APP_SCHEMA}.api_calls ADD COLUMN IF NOT EXISTS token_fp VARCHAR",
    # which tables each ingest produced
    f"""CREATE TABLE IF NOT EXISTS {APP_SCHEMA}.ingest_tables (
        dataset VARCHAR,
        table_name VARCHAR,
        kind VARCHAR,
        source_path VARCHAR,
        row_count BIGINT,
        columns_json VARCHAR,
        preamble_json VARCHAR,
        ingested_at TIMESTAMP DEFAULT current_timestamp,
        PRIMARY KEY (dataset, table_name))""",
    # non-tabular record files (PDF/HTML/...) kept on disk, catalogued for later reading
    f"""CREATE TABLE IF NOT EXISTS {APP_SCHEMA}.ingest_files (
        dataset VARCHAR,
        path VARCHAR,
        kind VARCHAR,
        subject_ids VARCHAR,
        title VARCHAR,
        content_type VARCHAR,
        bytes BIGINT,
        sha256 VARCHAR,
        ingested_at TIMESTAMP DEFAULT current_timestamp,
        PRIMARY KEY (dataset, path))""",
    # screening output: one row per rule hit, entry_ids are the evidence (and the PBC transaction IDs)
    f"""CREATE TABLE IF NOT EXISTS {APP_SCHEMA}.rule_hits (
        dataset VARCHAR, rule_id VARCHAR, severity VARCHAR, hit_key VARCHAR,
        person_ids VARCHAR[], persons_json VARCHAR, entry_ids VARCHAR[], n_entries INTEGER,
        amount DOUBLE, explanation VARCHAR, details_json VARCHAR, run_at TIMESTAMP,
        PRIMARY KEY (dataset, rule_id, hit_key))""",
    f"""CREATE TABLE IF NOT EXISTS {APP_SCHEMA}.rule_runs (
        dataset VARCHAR, rule_id VARCHAR, status VARCHAR, hits INTEGER, duration_ms INTEGER, reason VARCHAR,
        meta_json VARCHAR, run_at TIMESTAMP, PRIMARY KEY (dataset, rule_id))""",
    # PBC cache: one row per transaction ID ever requested (never requested twice), plus the documents
    f"""CREATE TABLE IF NOT EXISTS {APP_SCHEMA}.pbc_requested (
        dataset VARCHAR, transaction_id VARCHAR, request_id VARCHAR, status VARCHAR, n_documents INTEGER,
        document_ids VARCHAR[], unavailable_json VARCHAR, requested_at TIMESTAMP, PRIMARY KEY (dataset, transaction_id))""",
    f"""CREATE TABLE IF NOT EXISTS {APP_SCHEMA}.documents (
        dataset VARCHAR, document_id VARCHAR, transaction_ids VARCHAR[], filename VARCHAR, content_type VARCHAR,
        bytes BIGINT, sha256 VARCHAR, download_path VARCHAR, local_path VARCHAR, verified BOOLEAN, fetched_at TIMESTAMP,
        PRIMARY KEY (dataset, document_id))""",
    f"""CREATE TABLE IF NOT EXISTS {APP_SCHEMA}.doc_plans (
        plan_id VARCHAR PRIMARY KEY, dataset VARCHAR, transaction_ids VARCHAR[], units INTEGER, payload_json VARCHAR,
        created_at TIMESTAMP, executed_at TIMESTAMP, result_json VARCHAR)""",
    f"""CREATE TABLE IF NOT EXISTS {APP_SCHEMA}.screening_runs (
        dataset VARCHAR PRIMARY KEY, run_at TIMESTAMP, entries INTEGER, duration_ms INTEGER,
        coverage_json VARCHAR, catalog_json VARCHAR, graph_json VARCHAR, warnings_json VARCHAR)""",
]


def ident(name: str) -> str:
    """Double-quote an identifier so any CSV header is safe in SQL."""
    return '"' + name.replace('"', '""') + '"'


def qualified(schema: str, table: str) -> str:
    return f"{ident(schema)}.{ident(table)}"


def dataset_schema(dataset: str) -> str:
    return require_dataset(dataset)


class Database:
    def __init__(self, path: Path):
        self.path = Path(path)

    @contextmanager
    def connect(self) -> Iterator[duckdb.DuckDBPyConnection]:
        """Read-write connection. Inside one process DuckDB refuses to mix read-only and read-write
        connections to the same file, so the backend always uses read-write; external tools (notebooks)
        may open the file read-only while the backend is idle."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # another process (backend vs. a batch script) may hold the file for a moment: wait instead of failing
        for attempt in range(120):
            try:
                con = duckdb.connect(str(self.path))
                break
            except duckdb.IOException as e:
                if "lock" not in str(e).lower() or attempt == 119:
                    raise
                time.sleep(0.25)
        try:
            for ddl in _APP_DDL:  # idempotent and cheap; also recreates tables after a reset
                con.execute(ddl)
            yield con
        finally:
            con.close()

    @contextmanager
    def write(self) -> Iterator[duckdb.DuckDBPyConnection]:
        with _write_lock, self.connect() as con:
            yield con
