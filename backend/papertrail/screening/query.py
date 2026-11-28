"""Read the stored screening results: per rule, per person, one person's hits."""

from __future__ import annotations

import json

import duckdb

from papertrail.db import APP_SCHEMA, qualified

SEV_ORDER = "CASE severity WHEN 'H' THEN 0 WHEN 'M' THEN 1 ELSE 2 END"


def _hit(row) -> dict:
    rule_id, sev, key, pids, persons, eids, n, amount, expl, details = row
    return {"rule_id": rule_id, "severity": sev, "hit_key": key, "person_ids": pids, "persons": json.loads(persons or "[]"),
            "entry_ids": eids, "n_entries": n, "amount": amount, "explanation": expl,
            "details": json.loads(details) if details else None}


HIT_COLS = "rule_id, severity, hit_key, person_ids, persons_json, entry_ids, n_entries, amount, explanation, details_json"


def last_run(con: duckdb.DuckDBPyConnection, dataset: str) -> dict | None:
    r = con.execute(f"SELECT run_at, entries, duration_ms, coverage_json, catalog_json, graph_json, warnings_json "
                    f"FROM {APP_SCHEMA}.screening_runs WHERE dataset = ?", [dataset]).fetchone()
    if not r:
        return None
    return {"run_at": str(r[0]), "entries": r[1], "duration_ms": r[2], "coverage": json.loads(r[3]),
            "records": json.loads(r[4]), "graph": json.loads(r[5]), "warnings": json.loads(r[6])}


def summary(con: duckdb.DuckDBPyConnection, dataset: str, rule: str | None = None, person: str | None = None,
            severity: str | None = None, hits_per_rule: int = 50) -> dict:
    where, args = ["dataset = ?"], [dataset]
    if rule:
        where.append("rule_id = ?"); args.append(rule)
    if person:
        where.append("list_contains(person_ids, ?)"); args.append(person)
    if severity:
        where.append("severity = ?"); args.append(severity.upper())
    w = " AND ".join(where)

    runs = {r[0]: {"rule_id": r[0], "status": r[1], "hits": r[2], "duration_ms": r[3], "reason": r[4], **json.loads(r[5])}
            for r in con.execute(f"SELECT rule_id, status, hits, duration_ms, reason, meta_json FROM {APP_SCHEMA}.rule_runs "
                                 f"WHERE dataset = ? ORDER BY rule_id", [dataset]).fetchall()}
    by_rule = []
    for rid, meta in runs.items():
        if rule and rid != rule:
            continue
        rows = con.execute(f"SELECT {HIT_COLS} FROM {APP_SCHEMA}.rule_hits WHERE {w} AND rule_id = ? "
                           f"ORDER BY {SEV_ORDER}, amount DESC NULLS LAST LIMIT ?", args + [rid, hits_per_rule]).fetchall()
        total = con.execute(f"SELECT count(*) FROM {APP_SCHEMA}.rule_hits WHERE {w} AND rule_id = ?", args + [rid]).fetchone()[0]
        if (person or severity) and not total:
            continue
        by_rule.append({**meta, "matching_hits": total, "hits_shown": len(rows), "items": [_hit(r) for r in rows]})

    staff = qualified(dataset, "_staff")
    has_staff = con.execute("SELECT count(*) FROM duckdb_views() WHERE schema_name = ? AND view_name = '_staff'",
                            [dataset]).fetchone()[0]
    name_join = f"LEFT JOIN {staff} s ON s.person_id = p.person_id" if has_staff else \
        "LEFT JOIN (SELECT NULL::VARCHAR person_id, NULL::VARCHAR name, NULL::VARCHAR title) s ON false"
    people = con.execute(f"""
        WITH h AS (SELECT * FROM {APP_SCHEMA}.rule_hits WHERE {w}),
             p AS (SELECT unnest(person_ids) AS person_id, rule_id, severity, entry_ids, amount FROM h)
        SELECT p.person_id, any_value(s.name), any_value(s.title), count(*) AS hits,
               count(*) FILTER (WHERE severity = 'H'), count(*) FILTER (WHERE severity = 'M'), count(*) FILTER (WHERE severity = 'L'),
               list_sort(list(DISTINCT rule_id)), list_sort(list_distinct(flatten(list(entry_ids)))), sum(amount)
        FROM p {name_join}
        GROUP BY p.person_id
        ORDER BY 5 DESC, 6 DESC, 4 DESC""", args).fetchall()
    by_person = [{"person_id": r[0], "name": r[1], "title": r[2], "hits": r[3], "high": r[4], "medium": r[5], "low": r[6],
                  "rules": r[7], "entry_ids": r[8], "n_entries": len(r[8]), "amount": r[9]} for r in people]
    return {"dataset": dataset, "run": last_run(con, dataset), "by_rule": by_rule, "by_person": by_person}


def person_hits(con: duckdb.DuckDBPyConnection, dataset: str, person_id: str) -> list[dict]:
    rows = con.execute(f"SELECT {HIT_COLS} FROM {APP_SCHEMA}.rule_hits WHERE dataset = ? AND list_contains(person_ids, ?) "
                       f"ORDER BY {SEV_ORDER}, amount DESC NULLS LAST", [dataset, person_id]).fetchall()
    return [_hit(r) for r in rows]
