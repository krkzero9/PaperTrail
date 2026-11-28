"""Run every screening rule for a dataset and store the hits in app.rule_hits. Zero model calls.

Also reports coverage of the memo patterns (how many entries yielded a counterparty, invoice, employee...),
so on a new ledger we see at once when the memo wording differs and the config patterns need adjusting.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field

from papertrail.config import Settings, require_dataset
from papertrail.db import APP_SCHEMA, Database, qualified
from papertrail.graph.builder import build_graph
from papertrail.profile.service import get_profile
from papertrail.screening.base import Rule, RuleContext, Skip
from papertrail.screening.entries import build_entries
from papertrail.screening.records import RecordCatalog, build_catalog
from papertrail.screening.rules_journals import RULES as JOURNAL_RULES
from papertrail.screening.rules_parties import RULES as PARTY_RULES

log = logging.getLogger(__name__)

ALL_RULES: list[Rule] = JOURNAL_RULES + PARTY_RULES


@dataclass
class ScreeningResult:
    dataset: str
    entries: int
    catalog: dict
    coverage: dict
    runs: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    graph: dict = field(default_factory=dict)
    duration_ms: int = 0


def _coverage(con, dataset: str) -> tuple[dict, list[str]]:
    E = qualified(dataset, "_entries")
    keys = ["counterparty", "invoice_no", "credit_note_no", "employee_no", "rep_no", "reversal_of"]
    row = con.execute(f"SELECT count(*), {', '.join(f'count({k})' for k in keys)}, "
                      f"count(*) FILTER (WHERE is_leaving), count(*) FILTER (WHERE manual) FROM {E}").fetchone()
    total = row[0] or 1
    cov = {"entries": row[0], **{k: row[i + 1] for i, k in enumerate(keys)},
           "leaving_marker": row[len(keys) + 1], "manual": row[len(keys) + 2]}
    by_source = con.execute(f"""SELECT coalesce(source, '?'), count(*), count(counterparty), count(invoice_no), count(employee_no)
                                FROM {E} GROUP BY 1 ORDER BY 2 DESC""").fetchall()
    cov["by_source"] = [{"source": s, "entries": n, "counterparty": c, "invoice_no": i, "employee_no": e}
                        for s, n, c, i, e in by_source]
    warnings = []
    if cov["counterparty"] / total < 0.3:
        warnings.append(f"memo patterns found a counterparty in only {cov['counterparty']} of {row[0]} entries: "
                        "check screening.memo_patterns.counterparty against this ledger's memos")
    for k in ("invoice_no", "employee_no"):
        if cov[k] == 0:
            warnings.append(f"memo pattern '{k}' matched nothing in this ledger; rules using it will find nothing")
    if cov["manual"] == 0:
        warnings.append("no manual entries detected (all preparers empty or system): check the preparer role")
    return cov, warnings


def run_screening(settings: Settings, db: Database, dataset: str, only: list[str] | None = None) -> ScreeningResult:
    require_dataset(dataset)
    t0 = time.monotonic()
    profile = get_profile(settings, db, dataset)          # opens its own short connection
    cfg = settings.screening
    with db.write() as con:
        n = build_entries(con, profile, cfg)
        E = qualified(dataset, "_entries")
        catalog: RecordCatalog = build_catalog(
            con, dataset, f"SELECT preparer_id FROM {E} UNION SELECT approver_id FROM {E}", cfg.records)
        tables = {t: [c["name"] for c in json.loads(cols)] for t, cols in con.execute(
            f"SELECT table_name, columns_json FROM {APP_SCHEMA}.ingest_tables WHERE dataset = ?", [dataset]).fetchall()}
        ctx = RuleContext(dataset=dataset, cfg=cfg, catalog=catalog, tables=tables)
        coverage, warnings = _coverage(con, dataset)
        result = ScreeningResult(dataset, n, catalog.to_dict(), coverage, warnings=warnings)
        cap = cfg.max_entry_ids_per_hit
        for rule in ALL_RULES:
            if only and rule.id not in only:
                continue
            r0 = time.monotonic()
            status, reason, hits = "ok", "", 0
            con.execute(f"DELETE FROM {APP_SCHEMA}.rule_hits WHERE dataset = ? AND rule_id = ?", [dataset, rule.id])
            try:
                missing = [k for k in rule.requires if not catalog.has(k)]
                if missing:
                    raise Skip("records missing: " + "; ".join(f"{k} ({catalog.missing.get(k, 'not found')})" for k in missing))
                q = rule.sql(ctx)
                con.execute(f"""
                    INSERT INTO {APP_SCHEMA}.rule_hits
                    SELECT ?, ?, {'h.severity' if rule.hit_severity else '?'}, h.hit_key,
                           list_sort(list_distinct(list_transform(list_filter(h.persons, lambda p: p.id IS NOT NULL), lambda p: p.id))),
                           CAST(to_json(list_distinct(list_filter(h.persons, lambda p: p.id IS NOT NULL))) AS VARCHAR),
                           list_slice(list_filter(h.entry_ids, lambda x: x IS NOT NULL), 1, {cap}),
                           len(list_filter(h.entry_ids, lambda x: x IS NOT NULL)),
                           round(h.amount, 2), h.explanation, CAST(h.details AS VARCHAR), current_timestamp
                    FROM ({q}
                    ) h
                    WHERE h.hit_key IS NOT NULL""", [dataset, rule.id] + ([] if rule.hit_severity else [rule.severity]))
                hits = con.execute(f"SELECT count(*) FROM {APP_SCHEMA}.rule_hits WHERE dataset = ? AND rule_id = ?",
                                   [dataset, rule.id]).fetchone()[0]
            except Skip as e:
                status, reason = "skipped", str(e)
            except Exception as e:   # one broken rule must not stop the others
                log.exception("rule %s failed", rule.id)
                status, reason = "error", f"{type(e).__name__}: {str(e).splitlines()[0][:300]}"
            ms = int((time.monotonic() - r0) * 1000)
            con.execute(f"DELETE FROM {APP_SCHEMA}.rule_runs WHERE dataset = ? AND rule_id = ?", [dataset, rule.id])
            con.execute(f"INSERT INTO {APP_SCHEMA}.rule_runs VALUES (?, ?, ?, ?, ?, ?, ?, current_timestamp)",
                        [dataset, rule.id, status, hits, ms, reason, json.dumps(rule.meta())])
            result.runs.append({"rule_id": rule.id, "status": status, "hits": hits, "duration_ms": ms, "reason": reason})
        result.graph = build_graph(con, dataset, catalog, cap)
        result.warnings += [f"rule {r['rule_id']} failed: {r['reason']}" for r in result.runs if r["status"] == "error"]
        result.duration_ms = int((time.monotonic() - t0) * 1000)
        con.execute(f"DELETE FROM {APP_SCHEMA}.screening_runs WHERE dataset = ?", [dataset])
        con.execute(f"INSERT INTO {APP_SCHEMA}.screening_runs VALUES (?, current_timestamp, ?, ?, ?, ?, ?, ?)",
                    [dataset, n, result.duration_ms, json.dumps(coverage, default=str), json.dumps(result.catalog),
                     json.dumps(result.graph), json.dumps(result.warnings)])
    return result
