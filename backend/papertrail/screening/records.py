"""Find the master-data tables among the loaded record files, by column names and values, not file names.

Each detected table becomes a normalised view in the dataset schema so rules can be written once:
  _staff(person_id, name, name_norm, title, title_norm, department, manager_id, employee_no)
  _suppliers(party_id, name, name_norm)            _customers(party_id, name, name_norm)
  _limits(title_norm, role_code, approval_limit)   (approval_limit NULL = unlimited)
  _delegations(from_id, to_id, valid_from, valid_to, scope)
  _disclosures(filed_on, person_id, supplier_id, supplier_name_norm, nature)
  _rights(title_norm, role_code, right_text)
A view that cannot be found is simply missing; rules that need it report "skipped" with the reason.
Column choices can be forced per dataset in config.yaml (screening.records).
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field

import duckdb

from papertrail.db import ident, qualified

UNLIMITED_RE = r"(?i)^\s*(unlimited|no limit|none|n/?a|∞)\s*$"


def norm_sql(expr: str) -> str:
    """SQL expression: lower case, punctuation removed, single spaces. Used for all name joins."""
    return f"trim(regexp_replace(regexp_replace(lower(CAST({expr} AS VARCHAR)), '[^a-z0-9 ]', ' ', 'g'), ' +', ' ', 'g'))"


@dataclass
class FoundTable:
    kind: str
    table: str
    columns: dict[str, str]
    reason: str


@dataclass
class RecordCatalog:
    found: dict[str, FoundTable] = field(default_factory=dict)
    missing: dict[str, str] = field(default_factory=dict)

    def has(self, *kinds: str) -> bool:
        return all(k in self.found for k in kinds)

    def to_dict(self) -> dict:
        return {"found": {k: asdict(v) for k, v in self.found.items()}, "missing": self.missing}


def _tables(con: duckdb.DuckDBPyConnection, dataset: str) -> dict[str, list[str]]:
    rows = con.execute("SELECT table_name, columns_json FROM app.ingest_tables WHERE dataset = ? AND kind <> 'ledger' "
                       "ORDER BY row_count DESC, table_name", [dataset]).fetchall()
    return {t: [c["name"] for c in json.loads(cols)] for t, cols in rows}


def _pick(cols: list[str], pattern: str, exclude: tuple[str, ...] = ()) -> str | None:
    rx = re.compile(pattern, re.I)
    for c in cols:
        if c not in exclude and rx.search(c):
            return c
    return None


def _overlap(con, schema: str, table: str, col: str, ref_sql: str) -> float:
    """Share of the column's distinct non-null values found in ref_sql (a one-column query)."""
    q = f"""SELECT count(*) FILTER (WHERE v IN ({ref_sql}))::DOUBLE / nullif(count(*), 0)
            FROM (SELECT DISTINCT CAST({ident(col)} AS VARCHAR) v FROM {qualified(schema, table)}
                  WHERE {ident(col)} IS NOT NULL)"""
    return con.execute(q).fetchone()[0] or 0.0


def _id_column_score(con, schema: str, table: str, col: str, ref_sql: str) -> float:
    """How well `col` works as the key for the people in ref_sql: share of those people it contains,
    and 0 unless the column is (almost) unique, so a Manager column never wins over the Person ID column."""
    q = f"""WITH c AS (SELECT CAST({ident(col)} AS VARCHAR) v FROM {qualified(schema, table)} WHERE {ident(col)} IS NOT NULL),
                 r AS (SELECT DISTINCT CAST(x AS VARCHAR) v FROM ({ref_sql}) t(x) WHERE x IS NOT NULL)
            SELECT (SELECT count(*) FROM r WHERE v IN (SELECT v FROM c))::DOUBLE / nullif((SELECT count(*) FROM r), 0),
                   (SELECT count(DISTINCT v)::DOUBLE / nullif(count(*), 0) FROM c)"""
    coverage, uniqueness = con.execute(q).fetchone()
    return (coverage or 0.0) if (uniqueness or 0.0) >= 0.98 else 0.0


def _person_ref_sql(value_expr: str, schema: str) -> str:
    """Resolve a free-text person reference ("Jo Bloggs (p-001)", "p-001", "Jo Bloggs") to a staff person_id."""
    return f"""(SELECT s.person_id FROM {qualified(schema, '_staff')} s
                WHERE s.person_id IS NOT NULL AND (CAST({value_expr} AS VARCHAR) = s.person_id
                   OR position(s.person_id IN CAST({value_expr} AS VARCHAR)) > 0
                   OR {norm_sql(value_expr)} = s.name_norm)
                ORDER BY length(s.person_id) DESC LIMIT 1)"""


def build_catalog(con: duckdb.DuckDBPyConnection, dataset: str, ledger_people_sql: str,
                  overrides: dict[str, dict[str, str]] | None = None) -> RecordCatalog:
    """ledger_people_sql: query returning the distinct preparer/approver IDs of the ledger."""
    overrides = overrides or {}
    s = dataset
    tables = _tables(con, dataset)
    cat = RecordCatalog()
    for v in ("_staff", "_suppliers", "_customers", "_limits", "_delegations", "_disclosures", "_rights"):
        con.execute(f"DROP VIEW IF EXISTS {qualified(s, v)}")

    def forced(kind: str) -> FoundTable | None:
        o = overrides.get(kind)
        if o and o.get("table") in tables:
            return FoundTable(kind, o["table"], {k: v for k, v in o.items() if k != "table"}, "config override")
        return None

    # ---- staff: the table whose ID column covers the ledger's preparers/approvers best
    staff = forced("staff")
    if not staff:
        best = (0.0, None, None)
        for t, cols in tables.items():
            for c in cols:
                ov = _id_column_score(con, s, t, c, ledger_people_sql)
                if ov > best[0]:
                    best = (ov, t, c)
        if best[0] >= 0.5:
            t, idc = best[1], best[2]
            cols = tables[t]
            m = {"person_id": idc,
                 "name": _pick(cols, r"name", (idc,)),
                 "title": _pick(cols, r"title|position|job|role|grade", (idc,)),
                 "department": _pick(cols, r"depart|dept|function|team|division", (idc,)),
                 "employee_no": _pick(cols, r"employee.?(no|num|nr|#)|staff.?(no|num)|payroll.?(no|num|nr|id)|personnel", (idc,))}
            for c in cols:   # manager: another column whose values are mostly person IDs of the same table
                if c not in m.values() and _overlap(con, s, t, c, f"SELECT CAST({ident(idc)} AS VARCHAR) FROM {qualified(s, t)}") >= 0.5:
                    m["manager_id"] = c
                    break
            staff = FoundTable("staff", t, {k: v for k, v in m.items() if v},
                               f"unique column {idc!r} contains {best[0]:.0%} of ledger preparer/approver IDs")
    if staff:
        c = staff.columns
        col = lambda k: f"CAST({ident(c[k])} AS VARCHAR)" if k in c else "NULL::VARCHAR"
        con.execute(f"""CREATE VIEW {qualified(s, '_staff')} AS SELECT
            {col('person_id')} AS person_id, {col('name')} AS name, {norm_sql(col('name'))} AS name_norm,
            {col('title')} AS title, {norm_sql(col('title'))} AS title_norm, {col('department')} AS department,
            {col('manager_id')} AS manager_id, {col('employee_no')} AS employee_no
            FROM {qualified(s, staff.table)}""")
        cat.found["staff"] = staff
    else:
        cat.missing["staff"] = "no record table has an ID column matching the ledger's preparer/approver IDs"

    # ---- suppliers / customers: an "<party> ID" column plus a name column
    for kind, view, pat in (("suppliers", "_suppliers", r"supplier|vendor|creditor|payee"),
                            ("customers", "_customers", r"customer|client|debtor|buyer")):
        ft = forced(kind)
        if not ft:
            for t, cols in tables.items():
                idc = _pick(cols, rf"({pat}).*(id|no|num|code)$|^(id|code)$")
                namec = _pick(cols, r"^name$|(" + pat + r").*name|^name", (idc or "",))
                if idc and namec and re.search(pat, idc, re.I) and not _pick(cols, r"employee|filed|nature"):
                    ft = FoundTable(kind, t, {"party_id": idc, "name": namec}, f"columns {idc!r} + {namec!r}")
                    break
        if ft:
            con.execute(f"""CREATE VIEW {qualified(s, view)} AS SELECT CAST({ident(ft.columns['party_id'])} AS VARCHAR) AS party_id,
                CAST({ident(ft.columns['name'])} AS VARCHAR) AS name, {norm_sql(ident(ft.columns['name']))} AS name_norm
                FROM {qualified(s, ft.table)}""")
            cat.found[kind] = ft
        else:
            cat.missing[kind] = f"no table with a {kind[:-1]} ID and name column"

    # ---- approval limits: a limit column next to a title/role column
    ft = forced("limits")
    if not ft:
        for t, cols in tables.items():
            limc = _pick(cols, r"limit|threshold|authori[sz]")
            titc = _pick(cols, r"title|position|job", (limc or "",))
            if limc and titc:
                ft = FoundTable("limits", t, {"title": titc, "limit": limc, "role": _pick(cols, r"^role|role.?code", (titc, limc)) or ""},
                                f"columns {titc!r} + {limc!r}")
                break
    if ft:
        lim = f"CAST({ident(ft.columns['limit'])} AS VARCHAR)"
        role = f"CAST({ident(ft.columns['role'])} AS VARCHAR)" if ft.columns.get("role") else "NULL::VARCHAR"
        con.execute(f"""CREATE VIEW {qualified(s, '_limits')} AS SELECT {norm_sql(ident(ft.columns['title']))} AS title_norm,
            {role} AS role_code,
            CASE WHEN regexp_matches({lim}, '{UNLIMITED_RE}') THEN NULL
                 ELSE TRY_CAST(regexp_replace({lim}, '[^0-9.\\-]', '', 'g') AS DOUBLE) END AS approval_limit
            FROM {qualified(s, ft.table)}""")
        cat.found["limits"] = ft
    else:
        cat.missing["limits"] = "no table with an approval-limit column and a title column"

    # ---- delegations: from / to / valid from / valid to
    ft = forced("delegations")
    if not ft:
        for t, cols in tables.items():
            fr = _pick(cols, r"^from$|delegat(or|ed by)|^from.?(person|employee)")
            to = _pick(cols, r"^to$|delegate(e)?$|^to.?(person|employee)|acting", (fr or "",))
            vf = _pick(cols, r"valid.?from|start|from.?date|begin")
            vt = _pick(cols, r"valid.?(to|until)|end|to.?date|expir", (vf or "",))
            if fr and to and vf and vt:
                ft = FoundTable("delegations", t, {"from": fr, "to": to, "valid_from": vf, "valid_to": vt,
                                                   "scope": _pick(cols, r"scope|type|purpose") or ""},
                                "from/to/validity columns")
                break
    if ft and "staff" in cat.found:
        c = ft.columns
        scope = f"CAST(d.{ident(c['scope'])} AS VARCHAR)" if c.get("scope") else "NULL::VARCHAR"
        src = qualified(s, ft.table)
        con.execute(f"""CREATE VIEW {qualified(s, '_delegations')} AS SELECT
            {_person_ref_sql('d.' + ident(c['from']), s)} AS from_id, {_person_ref_sql('d.' + ident(c['to']), s)} AS to_id,
            TRY_CAST(d.{ident(c['valid_from'])} AS DATE) AS valid_from, TRY_CAST(d.{ident(c['valid_to'])} AS DATE) AS valid_to,
            {scope} AS scope
            FROM {src} d""")
        cat.found["delegations"] = ft
    else:
        cat.missing["delegations"] = "no delegation register (from/to/validity columns)" if not ft else "staff table missing"

    # ---- disclosures of interest: an employee column and a supplier/party column
    ft = forced("disclosures")
    if not ft:
        for t, cols in tables.items():
            emp = _pick(cols, r"employee|staff|person|declarant|filed.?by")
            sup = _pick(cols, r"supplier|vendor|party|company|entity|counterparty", (emp or "",))
            if emp and sup and _pick(cols, r"nature|interest|relation|type|filed|date"):
                sup_id = _pick(cols, r"(supplier|vendor|party).*(id|no|code)$", (emp,))
                ft = FoundTable("disclosures", t, {"employee": emp, "supplier": sup if sup != sup_id else "",
                                                   "supplier_id": sup_id or "",
                                                   "filed_on": _pick(cols, r"filed|date|declared|signed") or "",
                                                   "nature": _pick(cols, r"nature|interest|relation|type|description") or ""},
                                f"columns {emp!r} + {sup!r}")
                break
    if ft and "staff" in cat.found:
        c = ft.columns
        g = lambda k: f"CAST(d.{ident(c[k])} AS VARCHAR)" if c.get(k) else "NULL::VARCHAR"
        name_col = c.get("supplier") or ""
        con.execute(f"""CREATE VIEW {qualified(s, '_disclosures')} AS SELECT
            TRY_CAST({g('filed_on')} AS DATE) AS filed_on, {_person_ref_sql('d.' + ident(c['employee']), s)} AS person_id,
            nullif(nullif({g('supplier_id')}, '-'), '') AS supplier_id,
            nullif({norm_sql(g('supplier') if name_col else 'NULL')}, '') AS supplier_name_norm, {g('nature')} AS nature
            FROM {qualified(s, ft.table)} d""")
        cat.found["disclosures"] = ft
    else:
        cat.missing["disclosures"] = "no disclosure register (employee + supplier columns)" if not ft else "staff table missing"

    # ---- access rights: title/role + right
    ft = forced("rights")
    if not ft:
        for t, cols in tables.items():
            r = _pick(cols, r"^right|permission|privilege|access|capabilit")
            titc = _pick(cols, r"title|position|job", (r or "",))
            if r and titc:
                ft = FoundTable("rights", t, {"title": titc, "right": r, "role": _pick(cols, r"^role", (titc, r)) or ""},
                                f"columns {titc!r} + {r!r}")
                break
    if ft:
        c = ft.columns
        role = f"CAST({ident(c['role'])} AS VARCHAR)" if c.get("role") else "NULL::VARCHAR"
        con.execute(f"""CREATE VIEW {qualified(s, '_rights')} AS SELECT {norm_sql(ident(c['title']))} AS title_norm,
            {role} AS role_code, CAST({ident(c['right'])} AS VARCHAR) AS right_text FROM {qualified(s, ft.table)}""")
        cat.found["rights"] = ft
    else:
        cat.missing["rights"] = "no access-rights table (title + right columns)"
    return cat
