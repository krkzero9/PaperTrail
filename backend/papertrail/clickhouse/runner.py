"""Run every screening rule on ClickHouse, timed per rule, with a parity check against the DuckDB hits.

Each rule keeps ONE definition (its DuckDB SQL in screening/); translate.to_clickhouse turns it into ClickHouse SQL.
The hits that feed the pipeline stay in DuckDB (app.rule_hits): ClickHouse runs alongside, for speed at ~1M rows.
Parity per rule = the same set of hit keys as the last DuckDB screening run (shown in the UI; a mismatch is a warning).
"""

from __future__ import annotations

import json
import logging
import time

from papertrail.clickhouse.client import ClickHouse, ClickHouseError, table_ref
from papertrail.clickhouse.loader import load_dataset
from papertrail.clickhouse.translate import to_clickhouse
from papertrail.config import Settings, require_dataset
from papertrail.db import APP_SCHEMA, Database, qualified
from papertrail.screening.base import RuleContext, Skip
from papertrail.screening.engine import ALL_RULES
from papertrail.screening.records import build_catalog

log = logging.getLogger(__name__)


def _ddl(db: Database) -> None:
    with db.write() as con:
        con.execute(f"""CREATE TABLE IF NOT EXISTS {APP_SCHEMA}.engine_runs (
            dataset VARCHAR, engine VARCHAR, run_at TIMESTAMP, ledger_rows BIGINT, entries BIGINT, rules_total INT,
            rules_ok INT, rules_skipped INT, rules_error INT, parity_ok INT, parity_diff INT, load_ms BIGINT,
            rules_ms BIGINT, total_ms BIGINT)""")
        con.execute(f"""CREATE TABLE IF NOT EXISTS {APP_SCHEMA}.engine_rule_runs (
            dataset VARCHAR, engine VARCHAR, rule_id VARCHAR, status VARCHAR, hits INT, duration_ms BIGINT,
            parity VARCHAR, reason VARCHAR, run_at TIMESTAMP)""")


def run_clickhouse_screening(settings: Settings, db: Database, dataset: str, load: bool = True,
                             ch: ClickHouse | None = None) -> dict:
    require_dataset(dataset)
    _ddl(db)
    own = ch is None
    ch = ch or ClickHouse(settings)
    t0 = time.monotonic()
    try:
        load_ms = load_dataset(settings, db, dataset, ch)["ms"] if load else 0
        cfg = settings.screening
        with db.connect() as con:
            E = qualified(dataset, "_entries")
            catalog = build_catalog(con, dataset, f"SELECT preparer_id FROM {E} UNION SELECT approver_id FROM {E}", cfg.records)
            tables = {t: [c["name"] for c in json.loads(cols)] for t, cols in con.execute(
                f"SELECT table_name, columns_json FROM {APP_SCHEMA}.ingest_tables WHERE dataset = ?", [dataset]).fetchall()}
            columns: dict[str, list[str]] = {}
            for t, c in con.execute("SELECT table_name, column_name FROM information_schema.columns "
                                    "WHERE table_schema = ? ORDER BY ordinal_position", [dataset]).fetchall():
                columns.setdefault(t, []).append(c)
            duck: dict[str, set[str]] = {}
            for rid, key in con.execute(f"SELECT rule_id, hit_key FROM {APP_SCHEMA}.rule_hits WHERE dataset = ?",
                                        [dataset]).fetchall():
                duck.setdefault(rid, set()).add(key)
            duck_ran = {r[0] for r in con.execute(f"SELECT rule_id FROM {APP_SCHEMA}.rule_runs WHERE dataset = ? "
                                                  "AND status = 'ok'", [dataset]).fetchall()}
        ctx = RuleContext(dataset=dataset, cfg=cfg, catalog=catalog, tables=tables)
        ledger_rows = int(ch.scalar(f"SELECT sum(n_lines) FROM {table_ref(dataset, '_entries')}") or 0)
        entries = int(ch.scalar(f"SELECT count() FROM {table_ref(dataset, '_entries')}") or 0)
        runs = []
        r_all = time.monotonic()
        for rule in ALL_RULES:
            status, reason, hits, parity = "ok", "", 0, ""
            r0 = time.monotonic()
            try:
                missing = [k for k in rule.requires if not catalog.has(k)]
                if missing:
                    raise Skip("records missing: " + ", ".join(missing))
                sql = to_clickhouse(rule.sql(ctx), columns)
                keys = {r["k"] for r in ch.rows(f"SELECT toString(hit_key) AS k FROM ({sql}) WHERE hit_key IS NOT NULL")}
                hits = len(keys)
                if rule.id in duck_ran:
                    d = duck.get(rule.id, set())
                    parity = "same" if d == keys else f"differs ({len(keys - d)} only ClickHouse, {len(d - keys)} only DuckDB)"
            except Skip as e:
                status, reason = "skipped", str(e)
            except (ClickHouseError, Exception) as e:     # one rule must not stop the others
                log.warning("clickhouse rule %s failed: %s", rule.id, e)
                status, reason = "error", f"{type(e).__name__}: {str(e).splitlines()[0][:300]}"
            runs.append({"rule_id": rule.id, "status": status, "hits": hits, "parity": parity, "reason": reason,
                         "duration_ms": int((time.monotonic() - r0) * 1000)})
        rules_ms = int((time.monotonic() - r_all) * 1000)
    finally:
        if own:
            ch.close()
    res = {"dataset": dataset, "engine": "clickhouse", "ledger_rows": ledger_rows, "entries": entries,
           "rules_total": len(runs), "rules_ok": sum(r["status"] == "ok" for r in runs),
           "rules_skipped": sum(r["status"] == "skipped" for r in runs),
           "rules_error": sum(r["status"] == "error" for r in runs),
           "parity_ok": sum(r["parity"] == "same" for r in runs),
           "parity_diff": sum(r["parity"].startswith("differs") for r in runs),
           "load_ms": load_ms, "rules_ms": rules_ms, "total_ms": int((time.monotonic() - t0) * 1000), "rules": runs}
    with db.write() as con:
        con.execute(f"DELETE FROM {APP_SCHEMA}.engine_rule_runs WHERE dataset = ? AND engine = 'clickhouse'", [dataset])
        for r in runs:
            con.execute(f"INSERT INTO {APP_SCHEMA}.engine_rule_runs VALUES (?, 'clickhouse', ?, ?, ?, ?, ?, ?, current_timestamp)",
                        [dataset, r["rule_id"], r["status"], r["hits"], r["duration_ms"], r["parity"], r["reason"]])
        con.execute(f"INSERT INTO {APP_SCHEMA}.engine_runs VALUES (?, 'clickhouse', current_timestamp, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    [dataset, ledger_rows, entries, res["rules_total"], res["rules_ok"], res["rules_skipped"],
                     res["rules_error"], res["parity_ok"], res["parity_diff"], load_ms, rules_ms, res["total_ms"]])
    return res


def screening_metrics(db: Database, dataset: str) -> dict:
    """Latest timing per engine: 'N rules on X rows in Y seconds', plus the per-rule table."""
    require_dataset(dataset)
    _ddl(db)
    out: dict = {"dataset": dataset, "engines": {}}
    with db.connect() as con:
        r = con.execute(f"""SELECT * FROM {APP_SCHEMA}.engine_runs WHERE dataset = ? AND engine = 'clickhouse'
                            ORDER BY run_at DESC LIMIT 1""", [dataset]).fetchone()
        if r:
            cols = [d[0] for d in con.description]
            ch = dict(zip(cols, r))
            ch["run_at"] = str(ch["run_at"])
            ch["rules"] = [dict(zip(["rule_id", "status", "hits", "duration_ms", "parity", "reason"], x)) for x in con.execute(
                f"""SELECT rule_id, status, hits, duration_ms, parity, reason FROM {APP_SCHEMA}.engine_rule_runs
                    WHERE dataset = ? AND engine = 'clickhouse' ORDER BY duration_ms DESC""", [dataset]).fetchall()]
            out["engines"]["clickhouse"] = ch
        try:
            d = con.execute(f"SELECT run_at, entries, duration_ms FROM {APP_SCHEMA}.screening_runs WHERE dataset = ?",
                            [dataset]).fetchone()
            rr = con.execute(f"""SELECT rule_id, status, hits, duration_ms, reason FROM {APP_SCHEMA}.rule_runs
                                 WHERE dataset = ? ORDER BY duration_ms DESC""", [dataset]).fetchall()
            lines = con.execute(f"SELECT sum(n_lines) FROM {qualified(dataset, '_entries')}").fetchone()[0]
        except Exception:      # dataset not screened yet
            d, rr, lines = None, [], 0
        if d:
            out["engines"]["duckdb"] = {
                "engine": "duckdb", "run_at": str(d[0]), "entries": d[1], "ledger_rows": int(lines or 0),
                "rules_total": len(rr), "rules_ok": sum(x[1] == "ok" for x in rr),
                "rules_skipped": sum(x[1] == "skipped" for x in rr), "rules_error": sum(x[1] == "error" for x in rr),
                "rules_ms": sum(x[3] or 0 for x in rr), "total_ms": d[2],   # total includes building entries + graph
                "rules": [dict(zip(["rule_id", "status", "hits", "duration_ms", "reason"], x)) for x in rr]}
    for e in out["engines"].values():
        e["headline"] = (f"{e['rules_ok']} rules on {e['ledger_rows']:,} ledger lines "
                         f"in {e['rules_ms'] / 1000:.2f} s ({e['engine']})")
    return out
