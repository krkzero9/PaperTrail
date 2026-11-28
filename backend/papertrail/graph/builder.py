"""Entity graph: people, suppliers, customers, other payees (and later bank accounts from documents),
linked through the entries that connect them. Stored as two tables in the dataset schema:

  _graph_nodes(node_id, kind, label, attrs_json)          kind: person | supplier | customer | payee | bank_account
  _graph_edges(src, dst, kind, n_entries, amount, entry_ids, first_date, last_date)
     prepared / approved      person -> party   (entries the person prepared/approved with that party)
     approved_for             approver -> preparer
     reports_to               person -> manager
     delegated_to             delegator -> delegate
     declared_interest        person -> party   (disclosure register)
     same_name                payee -> person   (a payee whose name is an employee's)

Every edge carries entry IDs so any link can be traced back to ledger rows.
Built after the screening views exist (it reuses `_entries`, `_staff`, `_suppliers`, ...).
"""

from __future__ import annotations

import duckdb

from papertrail.db import qualified
from papertrail.screening.records import RecordCatalog


def build_graph(con: duckdb.DuckDBPyConnection, dataset: str, catalog: RecordCatalog, cap: int = 100) -> dict[str, int]:
    t = lambda n: qualified(dataset, n)
    E = t("_entries")
    has = catalog.has

    # party resolution: normalised counterparty name -> node
    party_src = []
    if has("suppliers"):
        party_src.append(f"SELECT name_norm, party_id AS node_id, 'supplier' AS kind, name AS label FROM {t('_suppliers')}")
    if has("customers"):
        party_src.append(f"SELECT name_norm, party_id, 'customer', name FROM {t('_customers')}")
    known = " UNION ALL ".join(party_src) if party_src else \
        "SELECT NULL::VARCHAR name_norm, NULL::VARCHAR node_id, NULL::VARCHAR kind, NULL::VARCHAR label WHERE false"
    con.execute(f"""
        CREATE OR REPLACE TABLE {t('_parties')} AS
        WITH k AS ({known}),
             k1 AS (SELECT * FROM k QUALIFY row_number() OVER (PARTITION BY name_norm ORDER BY kind DESC, node_id) = 1),
             seen AS (SELECT cp_norm, any_value(counterparty) AS label FROM {E} WHERE cp_norm <> '' GROUP BY 1)
        SELECT s.cp_norm, coalesce(k1.node_id, 'payee:' || s.cp_norm) AS node_id, coalesce(k1.kind, 'payee') AS kind,
               coalesce(k1.label, s.label) AS label
        FROM seen s LEFT JOIN k1 ON k1.name_norm = s.cp_norm
        UNION ALL
        SELECT k1.name_norm, k1.node_id, k1.kind, k1.label FROM k1 WHERE k1.name_norm NOT IN (SELECT cp_norm FROM seen)""")

    staff_nodes = (f"""SELECT person_id, 'person', name, CAST(to_json({{'title': title, 'department': department,
                           'manager_id': manager_id, 'employee_no': employee_no}}) AS VARCHAR) FROM {t('_staff')}"""
                   if has("staff") else "SELECT NULL, NULL, NULL, NULL WHERE false")
    con.execute(f"""
        CREATE OR REPLACE TABLE {t('_graph_nodes')} AS
        SELECT * FROM ({staff_nodes}) n(node_id, kind, label, attrs_json)
        UNION ALL
        SELECT DISTINCT node_id, kind, label, NULL FROM {t('_parties')}
        UNION ALL   -- people seen in the ledger but missing from the staff list
        SELECT DISTINCT x.pid, 'person', any_value(x.pname), CAST(to_json({{'not_in_staff_list': true}}) AS VARCHAR)
        FROM (SELECT preparer_id pid, preparer_name pname FROM {E} UNION ALL SELECT approver_id, approver_name FROM {E}) x
        WHERE x.pid IS NOT NULL {f"AND x.pid NOT IN (SELECT person_id FROM {t('_staff')})" if has('staff') else ''}
        GROUP BY x.pid""")

    agg = f"""count(DISTINCT e.entry_id) AS n_entries, round(sum(e.amount), 2) AS amount,
              list_slice(list_sort(list(DISTINCT e.entry_id)), 1, {cap}) AS entry_ids,
              min(e.entry_date) AS first_date, max(e.entry_date) AS last_date"""
    empty = "NULL::BIGINT, NULL::DOUBLE, []::VARCHAR[], NULL::DATE, NULL::DATE"
    parts = [
        f"""SELECT e.preparer_id, p.node_id, 'prepared', {agg} FROM {E} e JOIN {t('_parties')} p ON p.cp_norm = e.cp_norm
            WHERE e.manual GROUP BY 1, 2""",
        f"""SELECT e.approver_id, p.node_id, 'approved', {agg} FROM {E} e JOIN {t('_parties')} p ON p.cp_norm = e.cp_norm
            WHERE e.approver_id IS NOT NULL GROUP BY 1, 2""",
        f"""SELECT e.approver_id, e.preparer_id, 'approved_for', {agg} FROM {E} e
            WHERE e.approver_id IS NOT NULL AND e.preparer_id IS NOT NULL AND e.approver_id <> e.preparer_id GROUP BY 1, 2""",
    ]
    if has("staff"):
        parts.append(f"""SELECT person_id, manager_id, 'reports_to', {empty} FROM {t('_staff')} WHERE manager_id IS NOT NULL""")
        parts.append(f"""SELECT p.node_id, s.person_id, 'same_name', {agg} FROM {t('_parties')} p
            JOIN {t('_staff')} s ON s.name_norm = p.cp_norm JOIN {E} e ON e.cp_norm = p.cp_norm AND e.employee_no IS NULL
            GROUP BY 1, 2""")
    if has("delegations"):
        parts.append(f"""SELECT from_id, to_id, 'delegated_to', NULL::BIGINT, NULL::DOUBLE, []::VARCHAR[], min(valid_from), max(valid_to)
            FROM {t('_delegations')} WHERE from_id IS NOT NULL AND to_id IS NOT NULL GROUP BY 1, 2""")
    if has("disclosures"):
        sup = f"LEFT JOIN {t('_suppliers')} su ON su.party_id = d.supplier_id" if has("suppliers") else \
            "LEFT JOIN (SELECT NULL::VARCHAR party_id, NULL::VARCHAR name_norm) su ON false"
        parts.append(f"""SELECT d.person_id, coalesce(d.supplier_id, p.node_id), 'declared_interest',
                NULL::BIGINT, NULL::DOUBLE, []::VARCHAR[], min(d.filed_on), NULL::DATE
            FROM {t('_disclosures')} d {sup}
            LEFT JOIN {t('_parties')} p ON p.cp_norm = coalesce(su.name_norm, d.supplier_name_norm)
            WHERE d.person_id IS NOT NULL AND coalesce(d.supplier_id, p.node_id) IS NOT NULL GROUP BY 1, 2""")
    con.execute(f"""CREATE OR REPLACE TABLE {t('_graph_edges')} AS
        SELECT * FROM ({' UNION ALL '.join(parts)}) g(src, dst, kind, n_entries, amount, entry_ids, first_date, last_date)
        WHERE src IS NOT NULL AND dst IS NOT NULL""")
    nodes, edges = (con.execute(f"SELECT count(*) FROM {t(x)}").fetchone()[0] for x in ("_graph_nodes", "_graph_edges"))
    return {"nodes": nodes, "edges": edges}


def neighbours(con: duckdb.DuckDBPyConnection, dataset: str, node_id: str, limit: int = 200) -> dict:
    t = lambda n: qualified(dataset, n)
    node = con.execute(f"SELECT node_id, kind, label, attrs_json FROM {t('_graph_nodes')} WHERE node_id = ?", [node_id]).fetchone()
    rows = con.execute(f"""
        SELECT g.src, g.dst, g.kind, g.n_entries, g.amount, g.entry_ids, g.first_date, g.last_date,
               n.kind AS other_kind, n.label AS other_label, g.src = ? AS outgoing
        FROM {t('_graph_edges')} g
        LEFT JOIN {t('_graph_nodes')} n ON n.node_id = CASE WHEN g.src = ? THEN g.dst ELSE g.src END
        WHERE g.src = ? OR g.dst = ?
        ORDER BY g.amount DESC NULLS LAST LIMIT ?""", [node_id] * 4 + [limit]).fetchall()
    cols = ["src", "dst", "kind", "n_entries", "amount", "entry_ids", "first_date", "last_date", "other_kind", "other_label", "outgoing"]
    return {"node": dict(zip(["node_id", "kind", "label", "attrs_json"], node)) if node else None,
            "edges": [dict(zip(cols, r)) for r in rows]}
