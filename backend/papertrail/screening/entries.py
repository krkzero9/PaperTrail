"""Build `<dataset>._entries`: one row per journal entry, with the fields every rule needs.

Ledger columns come from the SchemaProfile (never hard-coded); keys hidden in the description
(counterparty, invoice, employee number...) come from the regexes in config.yaml (screening.memo_patterns).
Lines stay in the ledger table; `_entries.line_rows` keeps the `_row` numbers for traceability.
"""

from __future__ import annotations

import duckdb

from papertrail.config import ScreeningConfig
from papertrail.db import ident, qualified
from papertrail.profile.profiler import Role, SchemaProfile
from papertrail.screening.records import norm_sql

SYSTEM_NAMES = ("system", "sys", "batch", "auto", "interface", "automatic")


def _lit(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def _extract(memo: str, patterns: list[str]) -> str:
    """First non-empty capture of the first matching pattern, as SQL."""
    if not patterns:
        return "NULL::VARCHAR"
    parts = [f"nullif(trim(regexp_extract({memo}, {_lit(p)}, 1)), '')" for p in patterns]
    return parts[0] if len(parts) == 1 else f"coalesce({', '.join(parts)})"


class MissingRoles(ValueError):
    pass


def build_entries(con: duckdb.DuckDBPyConnection, profile: SchemaProfile, cfg: ScreeningConfig) -> int:
    if profile.missing_required:
        raise MissingRoles(f"ledger roles missing: {', '.join(profile.missing_required)} "
                           "(set them in config.yaml profile.overrides)")
    s = profile.dataset
    L = qualified(s, profile.table)
    col = lambda r: profile.column(r)
    c = lambda r, default="NULL": f"l.{ident(col(r))}" if col(r) else default

    if col(Role.DEBIT) or col(Role.CREDIT):
        debit, credit = f"coalesce({c(Role.DEBIT, '0')}, 0)", f"coalesce({c(Role.CREDIT, '0')}, 0)"
    else:   # one signed amount column
        debit = f"greatest({c(Role.AMOUNT, '0')}, 0)"
        credit = f"greatest(-{c(Role.AMOUNT, '0')}, 0)"

    memo = "e.memo"
    mp = cfg.memo_patterns
    cp_expr = "e.cp_column" if col(Role.COUNTERPARTY) else _extract(memo, mp.get("counterparty", []))
    marker = lambda k: f"regexp_matches(coalesce({memo}, ''), {_lit(cfg.markers[k])})" if k in cfg.markers else "false"
    sys_list = ", ".join(_lit(x) for x in SYSTEM_NAMES)

    con.execute(f"""
        CREATE OR REPLACE TABLE {qualified(s, '_entries')} AS
        WITH e AS (
            SELECT CAST({c(Role.ENTRY_ID)} AS VARCHAR) AS entry_id,
                   min({c(Role.DATE)})::DATE AS entry_date,
                   coalesce(CAST(any_value({c(Role.SOURCE)}) AS VARCHAR), 'ledger') AS source,   -- no process column: one stream
                   CAST(any_value({c(Role.DOCUMENT_REF)}) AS VARCHAR) AS doc_ref,
                   CAST(min({c(Role.DESCRIPTION)}) AS VARCHAR) AS memo,
                   CAST(any_value({c(Role.COUNTERPARTY)}) AS VARCHAR) AS cp_column,
                   CAST(any_value({c(Role.PREPARER_ID)}) AS VARCHAR) AS preparer_id,
                   CAST(any_value({c(Role.PREPARER_NAME)}) AS VARCHAR) AS preparer_name,
                   CAST(any_value({c(Role.APPROVER_ID)}) AS VARCHAR) AS approver_id,
                   CAST(any_value({c(Role.APPROVER_NAME)}) AS VARCHAR) AS approver_name,
                   round(greatest(sum({debit}), sum({credit}))::DOUBLE, 2) AS amount,
                   round((sum({debit}) - sum({credit}))::DOUBLE, 2) AS imbalance,
                   count(*) AS n_lines,
                   list(DISTINCT CAST({c(Role.ACCOUNT)} AS VARCHAR) ORDER BY CAST({c(Role.ACCOUNT)} AS VARCHAR)) AS accounts,
                   list(DISTINCT CAST({c(Role.ACCOUNT)} AS VARCHAR)) FILTER (WHERE {debit} > 0) AS debit_accounts,
                   list(DISTINCT CAST({c(Role.ACCOUNT)} AS VARCHAR)) FILTER (WHERE {credit} > 0) AS credit_accounts,
                   list(l._row ORDER BY l._row) AS line_rows
            FROM {L} l
            GROUP BY 1
        )
        SELECT e.* EXCLUDE (cp_column),
               {cp_expr} AS counterparty,
               {norm_sql(cp_expr)} AS cp_norm,
               {_extract(memo, mp.get('invoice', []))} AS invoice_no,
               {_extract(memo, mp.get('credit_note', []))} AS credit_note_no,
               {_extract(memo, mp.get('employee_no', []))} AS employee_no,
               {_extract(memo, mp.get('rep_no', []))} AS rep_no,
               {_extract(memo, mp.get('reversal_of', []))} AS reversal_of,
               {marker('leaving')} AS is_leaving,
               {marker('severance')} AS is_severance,
               {marker('void')} AS is_void,
               e.preparer_id IS NOT NULL AND lower(coalesce(e.preparer_name, '')) NOT IN ({sys_list}) AS manual,
               date_trunc('month', e.entry_date)::DATE AS period,
               isodow(e.entry_date) AS weekday,
               -- entry "kind": source + first two words of the memo with digits blanked (e.g. "General|wire payment")
               coalesce(e.source, '') || '|' || array_to_string(list_slice(string_split(
                   trim(regexp_replace(regexp_replace(regexp_replace(lower(coalesce(e.memo, '')), '[0-9]+', '#', 'g'),
                        '[^a-z# ]', ' ', 'g'), ' +', ' ', 'g')), ' '), 1, 2), ' ')
                   AS kind
        FROM e
    """)
    return con.execute(f"SELECT count(*) FROM {qualified(s, '_entries')}").fetchone()[0]
