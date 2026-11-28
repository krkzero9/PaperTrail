"""Generic column type inference, done in SQL over an all-VARCHAR staging table so it scales to ~1M rows.

A type is chosen only if EVERY non-empty value fits it; otherwise the column stays VARCHAR. Values with
leading zeros ("007") stay text because they are identifiers, not numbers.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

import duckdb

from papertrail.db import ident

_INT = r"^-?(0|[1-9][0-9]{0,17})$"
_DEC = r"^-?(0|[1-9][0-9]{0,14})\.[0-9]+$"
_DEC_THOUSANDS = r"^-?[1-9][0-9]{0,2}(,[0-9]{3})+(\.[0-9]+)?$"
_DEC_COMMA = r"^-?(0|[1-9][0-9]{0,14}),[0-9]+$"
_DEC_COMMA_THOUSANDS = r"^-?[1-9][0-9]{0,2}(\.[0-9]{3})+(,[0-9]+)?$"
_ISO_DATE = r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$"
_ISO_DATETIME = r"^[0-9]{4}-[0-9]{2}-[0-9]{2}[ T][0-9]{2}:[0-9]{2}(:[0-9]{2}(\.[0-9]+)?)?$"
_SLASH_DATE = r"^[0-9]{1,2}/[0-9]{1,2}/[0-9]{4}$"
_DOT_DATE = r"^[0-9]{1,2}\.[0-9]{1,2}\.[0-9]{4}$"


@dataclass
class ColumnType:
    name: str
    sql_type: str               # BIGINT, DECIMAL(38,2), DOUBLE, DATE, TIMESTAMP, VARCHAR
    non_null: int
    date_format: str | None = None   # strptime format when parsed from text
    decimal_comma: bool = False      # 1.234,56 style numbers
    note: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def _aggregates(col: str) -> list[str]:
    v = f"trim({ident(col)})"
    nn = f"{v} <> ''"
    return [
        f"count(*) FILTER (WHERE {nn})",
        f"count(*) FILTER (WHERE regexp_matches({v}, '{_INT}'))",
        f"count(*) FILTER (WHERE regexp_matches({v}, '{_DEC}'))",
        f"count(*) FILTER (WHERE regexp_matches({v}, '{_DEC_THOUSANDS}'))",
        f"max(length(split_part({v}, '.', 2))) FILTER (WHERE regexp_matches({v}, '{_DEC}') OR regexp_matches({v}, '{_DEC_THOUSANDS}'))",
        f"count(*) FILTER (WHERE regexp_matches({v}, '{_ISO_DATE}') AND try_strptime({v}, '%Y-%m-%d') IS NOT NULL)",
        f"count(*) FILTER (WHERE regexp_matches({v}, '{_ISO_DATETIME}') AND try_cast({v} AS TIMESTAMP) IS NOT NULL)",
        f"count(*) FILTER (WHERE regexp_matches({v}, '{_SLASH_DATE}'))",
        f"max(try_cast(split_part({v}, '/', 1) AS INTEGER)) FILTER (WHERE regexp_matches({v}, '{_SLASH_DATE}'))",
        f"max(try_cast(split_part({v}, '/', 2) AS INTEGER)) FILTER (WHERE regexp_matches({v}, '{_SLASH_DATE}'))",
        f"count(*) FILTER (WHERE regexp_matches({v}, '{_DOT_DATE}') AND try_strptime({v}, '%d.%m.%Y') IS NOT NULL)",
        f"count(*) FILTER (WHERE regexp_matches({v}, '{_DEC_COMMA}') OR regexp_matches({v}, '{_DEC_COMMA_THOUSANDS}'))",
        f"max(length(split_part({v}, ',', 2))) FILTER (WHERE regexp_matches({v}, '{_DEC_COMMA}') OR regexp_matches({v}, '{_DEC_COMMA_THOUSANDS}'))",
    ]


def infer_types(con: duckdb.DuckDBPyConnection, staging: str, columns: list[str],
                ambiguous_slash_order: str = "MDY") -> list[ColumnType]:
    exprs: list[str] = []
    for c in columns:
        exprs.extend(_aggregates(c))
    row = con.execute(f"SELECT {', '.join(exprs)} FROM {staging}").fetchone()
    per = len(_aggregates("x"))
    out: list[ColumnType] = []
    for i, c in enumerate(columns):
        (nn, n_int, n_dec, n_dec_th, scale, n_iso, n_isodt, n_slash, max_p1, max_p2, n_dot,
         n_comma, comma_scale) = row[i * per:(i + 1) * per]
        if nn and n_int < nn and n_int + n_dec + n_dec_th < nn and n_int + n_comma == nn:
            s = max(comma_scale or 0, 2)
            out.append(ColumnType(c, f"DECIMAL(38,{s})" if s <= 6 else "DOUBLE", nn, decimal_comma=True,
                                  note="decimal comma (European format)"))
            continue
        out.append(_choose(c, nn, n_int, n_dec, n_dec_th, scale or 0, n_iso, n_isodt, n_slash,
                           max_p1 or 0, max_p2 or 0, n_dot, ambiguous_slash_order, con, staging))
    return out


def _choose(c, nn, n_int, n_dec, n_dec_th, scale, n_iso, n_isodt, n_slash, max_p1, max_p2, n_dot,
            ambiguous, con, staging) -> ColumnType:
    if nn == 0:
        return ColumnType(c, "VARCHAR", 0, note="empty column")
    if n_int == nn:
        return ColumnType(c, "BIGINT", nn)
    if n_int + n_dec + n_dec_th == nn:
        if scale <= 6:
            return ColumnType(c, f"DECIMAL(38,{max(scale, 2)})", nn)
        return ColumnType(c, "DOUBLE", nn)
    if n_iso == nn:
        return ColumnType(c, "DATE", nn, date_format="%Y-%m-%d")
    if n_isodt == nn:
        return ColumnType(c, "TIMESTAMP", nn)
    if n_dot == nn:
        return ColumnType(c, "DATE", nn, date_format="%d.%m.%Y")
    if n_slash == nn:
        if max_p1 > 12 and max_p2 > 12:
            return ColumnType(c, "VARCHAR", nn, note="slash values fit neither D/M/Y nor M/D/Y")
        if max_p1 > 12:
            fmt, note = "%d/%m/%Y", "day first (a first part > 12 was seen)"
        elif max_p2 > 12:
            fmt, note = "%m/%d/%Y", "month first (a second part > 12 was seen)"
        else:
            fmt = "%m/%d/%Y" if ambiguous.upper() == "MDY" else "%d/%m/%Y"
            note = f"AMBIGUOUS slash date, assumed {ambiguous.upper()} from config"
        bad = con.execute(
            f"SELECT count(*) FROM {staging} WHERE trim({ident(c)}) <> '' AND try_strptime(trim({ident(c)}), '{fmt}') IS NULL"
        ).fetchone()[0]
        if bad == 0:
            return ColumnType(c, "DATE", nn, date_format=fmt, note=note)
        return ColumnType(c, "VARCHAR", nn, note=f"{bad} values are not valid dates as {fmt}")
    return ColumnType(c, "VARCHAR", nn)


def cast_expr(t: ColumnType) -> str:
    v = f"nullif(trim({ident(t.name)}), '')"
    if t.sql_type == "VARCHAR":
        return f"nullif({ident(t.name)}, '') AS {ident(t.name)}"
    if t.sql_type == "BIGINT":
        return f"CAST({v} AS BIGINT) AS {ident(t.name)}"
    if (t.sql_type.startswith("DECIMAL") or t.sql_type == "DOUBLE") and t.decimal_comma:
        return f"CAST(replace(replace({v}, '.', ''), ',', '.') AS {t.sql_type}) AS {ident(t.name)}"
    if t.sql_type.startswith("DECIMAL") or t.sql_type == "DOUBLE":
        return f"CAST(replace({v}, ',', '') AS {t.sql_type}) AS {ident(t.name)}"
    if t.sql_type == "DATE":
        return f"CAST(strptime({v}, '{t.date_format}') AS DATE) AS {ident(t.name)}"
    if t.sql_type == "TIMESTAMP":
        return f"CAST({v} AS TIMESTAMP) AS {ident(t.name)}"
    raise ValueError(t.sql_type)
