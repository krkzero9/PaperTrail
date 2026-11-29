"""DuckDB rule SQL -> ClickHouse SQL. One source of truth for each rule (its DuckDB SQL); sqlglot transpiles it and
the fixes below cover what sqlglot leaves in DuckDB form.

  {'k': v, ...}                 -> map('k', toString(v), ...)       (struct literal; values only shown to people)
  to_json(x)                    -> toJSONString(x)
  agg(x) FILTER (WHERE c)       -> aggIf(x, c)                      (countIf, sumIf, maxIf, groupArrayIf, ...)
  list(a ORDER BY b [DESC])     -> arrayMap(t -> t.2, arraySort(t -> [-]t.1, groupArray((b, a))))
"""

from __future__ import annotations

import sqlglot
from sqlglot import exp

AGG_NAMES = {exp.Count: "count", exp.Sum: "sum", exp.Max: "max", exp.Min: "min", exp.Avg: "avg",
             exp.ArrayAgg: "groupArray", exp.AnyValue: "any"}


def _fn(name: str, *args: exp.Expression) -> exp.Expression:
    return exp.Anonymous(this=name, expressions=list(args))


def _struct(node: exp.Struct) -> exp.Expression:
    args: list[exp.Expression] = []
    for p in node.expressions:
        key = p.this.name if isinstance(p, exp.PropertyEQ) else p.alias_or_name
        val = p.expression if isinstance(p, exp.PropertyEQ) else p
        args += [exp.Literal.string(key), _fn("toString", val.copy())]
    return _fn("map", *args)


def _ordered_list(agg: exp.Expression, cond: exp.Expression | None) -> exp.Expression | None:
    """list(a ORDER BY b DESC) [FILTER (WHERE c)] -> arrayMap(t -> t.2, arraySort(t -> -t.1, groupArray[If]((b, a)[, c])))."""
    inner = agg.this
    if not isinstance(inner, exp.Order):
        return None
    value, ordered = inner.this, inner.expressions[0]
    pair = exp.Tuple(expressions=[ordered.this.copy(), value.copy()])
    grp = _fn("groupArrayIf", pair, cond.copy()) if cond is not None else _fn("groupArray", pair)
    key = sqlglot.parse_one("-t.1" if ordered.args.get("desc") else "t.1", read="clickhouse")
    sort = _fn("arraySort", exp.Lambda(this=key, expressions=[exp.to_identifier("t")]), grp)
    pick = sqlglot.parse_one("t.2", read="clickhouse")
    return _fn("arrayMap", exp.Lambda(this=pick, expressions=[exp.to_identifier("t")]), sort)


def _filtered(node: exp.Filter) -> exp.Expression:
    agg, cond = node.this, node.expression.this          # Filter(this=agg, expression=Where(this=cond))
    if isinstance(agg, exp.ArrayAgg):
        ordered = _ordered_list(agg, cond)
        if ordered is not None:
            return ordered
    name = next((n for t, n in AGG_NAMES.items() if isinstance(agg, t)), None)
    if name is None:
        return node
    distinct = isinstance(agg.this, exp.Distinct)
    args = [a.copy() for a in (agg.this.expressions if distinct else [agg.this] if agg.this is not None else [])]
    if isinstance(agg, exp.Count) and (not args or isinstance(args[0], exp.Star)):
        return _fn("countIf", cond.copy())
    fname = ("uniqExact" if name == "count" else "groupUniqArray" if name == "groupArray" else name) if distinct else name
    return _fn(fname + "If", *args, cond.copy())


def _expand_stars(tree: exp.Expression, columns: dict[str, list[str]]) -> exp.Expression:
    """alias.* over a JOIN -> alias.col AS col, ...: ClickHouse keeps the qualifier in those column names,
    so a CTE built from e.* would have no plain entry_id. Only real tables (known columns) are expanded."""
    for sel in tree.find_all(exp.Select):
        if not sel.args.get("joins"):
            continue
        sources = {}
        for t in [sel.args.get("from_") or sel.args.get("from")] + list(sel.args["joins"]):
            tab = t.this if t is not None else None
            if isinstance(tab, exp.Table):
                sources[tab.alias_or_name] = tab.name
        new = []
        for e in sel.expressions:
            if isinstance(e, exp.Column) and isinstance(e.this, exp.Star) and e.table in sources \
                    and sources[e.table] in columns:
                new += [exp.alias_(exp.column(c, table=e.table, quoted=True), c, quoted=True) for c in columns[sources[e.table]]]
            else:
                new.append(e)
        sel.set("expressions", new)
    return tree


def _inner_join_filters(tree: exp.Expression) -> exp.Expression:
    """ClickHouse JOIN ON takes only equalities between the two sides; for an INNER join the other conditions
    mean the same in WHERE, so they move there."""
    for sel in tree.find_all(exp.Select):
        moved = []
        for j in sel.args.get("joins") or []:
            on = j.args.get("on")
            if on is None or (j.side or "").upper() in ("LEFT", "RIGHT", "FULL") or (j.kind or "").upper() in ("ANTI", "SEMI"):
                continue
            parts = list(on.flatten()) if isinstance(on, exp.And) else [on]
            keep = [p for p in parts if isinstance(p, exp.EQ) and isinstance(p.this, exp.Column)
                    and isinstance(p.expression, exp.Column)]
            rest = [p for p in parts if p not in keep]
            if rest and keep:
                j.set("on", exp.and_(*[k.copy() for k in keep]))
                moved += [r.copy() for r in rest]
            elif rest:                                   # no equality at all: cross join + filter (same rows)
                j.set("on", None)
                j.set("kind", "CROSS")
                moved += [r.copy() for r in rest]
        if moved:
            where = sel.args.get("where")
            cond = exp.and_(*([where.this.copy()] if where else []), *moved)
            sel.set("where", exp.Where(this=cond))
    return tree


def to_clickhouse(duck_sql: str, columns: dict[str, list[str]] | None = None) -> str:
    tree = sqlglot.parse_one(duck_sql, read="duckdb")
    tree = _expand_stars(tree, columns or {})
    tree = _inner_join_filters(tree)

    def nulls(node: exp.Expression) -> exp.Expression:      # split of a NULL string -> [] (not Nullable(Array))
        if isinstance(node, exp.In) and node.expressions and not node.args.get("query") \
                and any(not isinstance(v, exp.Literal) for v in node.expressions):
            # x IN (col_a, col_b): ClickHouse needs constants there -> x = col_a OR x = col_b
            return exp.Paren(this=exp.or_(*[exp.EQ(this=node.this.copy(), expression=v.copy()) for v in node.expressions]))
        if isinstance(node, exp.Split):
            return exp.Split(this=_fn("ifNull", node.this.copy(), exp.Literal.string("")), expression=node.expression.copy())
        return node
    tree = tree.transform(nulls)

    def structs(node: exp.Expression) -> exp.Expression:
        return _struct(node) if isinstance(node, exp.Struct) else node

    def funcs(node: exp.Expression) -> exp.Expression:
        name = node.name.lower() if isinstance(node, exp.Anonymous) else ""
        if isinstance(node, exp.Format) and isinstance(node.this, exp.Literal) and ".2f" in node.this.this \
                and len(node.expressions) == 1:                                   # money text: 1234.5 -> '1234.5'
            return _fn("toString", _fn("round", _fn("toFloat64", node.expressions[0].copy()), exp.Literal.number(2)))
        if isinstance(node, exp.Dayname):
            return _fn("dateName", exp.Literal.string("weekday"), node.this.copy())
        if name == "list_bool_or":
            ident = exp.to_identifier("x")
            return _fn("arrayExists", exp.Lambda(this=exp.column("x"), expressions=[ident]), node.expressions[0].copy())
        if name == "list_last":
            return _fn("arrayElement", node.expressions[0].copy(), exp.Literal.number(-1))
        if isinstance(node, exp.ArrayToString):
            return _fn("arrayStringConcat", node.this.copy(), node.expression.copy())
        if isinstance(node, exp.PercentileCont) and node.expression is not None:
            return exp.ParameterizedAgg(this="quantileExactInclusive", expressions=[node.expression.copy()],
                                        params=[node.this.copy()])
        return node

    def aggs(node: exp.Expression) -> exp.Expression:
        if isinstance(node, exp.Filter):
            return _filtered(node)
        if isinstance(node, exp.ArrayAgg) and isinstance(node.this, exp.Distinct):
            return _fn("groupUniqArray", *(a.copy() for a in node.this.expressions))
        if isinstance(node, exp.ArrayAgg):
            ordered = _ordered_list(node, None)
            if ordered is not None:
                return ordered
        return node

    def json_(node: exp.Expression) -> exp.Expression:
        if isinstance(node, exp.JSONFormat):
            return _fn("toJSONString", node.this.copy())
        if isinstance(node, exp.Anonymous) and node.name.lower() == "to_json":
            return _fn("toJSONString", *(a.copy() for a in node.expressions))
        return node

    # separate passes: a replaced node's children are not revisited inside one pass
    for step in (structs, funcs, funcs, aggs, json_):     # funcs twice: nested replacements (dayname in array_to_string)
        tree = tree.transform(step)
    return tree.sql(dialect="clickhouse")
