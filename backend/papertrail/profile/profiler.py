"""SchemaProfile: map ledger columns to roles (entry_id, preparer_id, amount, ...) from column names AND
value patterns, so an unknown ledger (the Sunday `final` dataset) is understood without hard-coding.

Each role gets the best-scoring column; a column serves at most one role. Overrides from config win.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from enum import Enum


class Role(str, Enum):
    ENTRY_ID = "entry_id"
    LINE_ID = "line_id"
    LINE_NO = "line_no"
    DATE = "date"
    DEBIT = "debit"
    CREDIT = "credit"
    AMOUNT = "amount"
    ACCOUNT = "account"
    COUNTERPARTY = "counterparty"
    DESCRIPTION = "description"
    DOCUMENT_REF = "document_ref"
    SOURCE = "source"
    PREPARER_ID = "preparer_id"
    PREPARER_NAME = "preparer_name"
    APPROVER_ID = "approver_id"
    APPROVER_NAME = "approver_name"
    STATUS = "status"
    COMPANY = "company"


REQUIRED = [Role.ENTRY_ID, Role.DATE, Role.ACCOUNT, Role.PREPARER_ID]
MIN_SCORE = 3.0


@dataclass
class ColumnStats:
    name: str
    sql_type: str
    non_null_ratio: float
    distinct_ratio: float          # distinct / non-null in the sample
    avg_len: float
    person_id_share: float         # values like p-00159, E1234, U_77
    entry_code_share: float        # values like GJ-2025-0000123 (letters + digits with separators)
    person_name_share: float       # values like "Aisha V. Blackwick" or SYSTEM
    numeric: bool
    is_date: bool

    @property
    def text(self) -> bool:
        return self.sql_type == "VARCHAR"


@dataclass
class RoleMatch:
    role: str
    column: str | None
    score: float
    confidence: str                # high / medium / low / override / derived / none
    reasons: list[str] = field(default_factory=list)
    alternatives: list[dict] = field(default_factory=list)


@dataclass
class SchemaProfile:
    dataset: str
    table: str
    row_count: int
    roles: dict[str, RoleMatch]
    missing_required: list[str]
    warnings: list[str]
    columns: list[dict]

    def column(self, role: Role) -> str | None:
        m = self.roles.get(role.value)
        return m.column if m else None

    def to_dict(self) -> dict:
        d = asdict(self)
        return d


def _tokens(name: str) -> set[str]:
    # split camelCase, separators; "PreparerID" -> preparer, id
    s = re.sub(r"([a-z])([A-Z])", r"\1 \2", name)
    return {t for t in re.split(r"[^a-z0-9#]+", s.lower()) if t}


def _has(tokens: set[str], *words: str) -> bool:
    return any(any(t == w or t.startswith(w) for t in tokens) for w in words)


_ID_WORDS = ("id", "no", "nr", "number", "num", "code", "key", "#")
_PREP_WORDS = ("prepar", "creat", "enter", "input", "maker", "author", "poster", "booked", "user", "keyed")
_APPR_WORDS = ("approv", "authori", "review", "releas", "checker", "validat", "signoff")


# common exact column names per role (normalised: lower case, single spaces); worth a bonus, not required
_EXACT = {
    Role.ENTRY_ID: {"entry number", "entry no", "entry id", "journal number", "journal id", "je number", "je id",
                    "transaction id", "transaction number", "document id", "voucher number"},
    Role.LINE_ID: {"line id", "journal line id", "line key"},
    Role.LINE_NO: {"line", "line number", "line no"},
    Role.DATE: {"posting date", "date", "booking date", "gl date", "effective date", "transaction date"},
    Role.DEBIT: {"debit", "debit amount", "dr"},
    Role.CREDIT: {"credit", "credit amount", "cr"},
    Role.AMOUNT: {"amount", "net amount", "signed amount", "value"},
    Role.ACCOUNT: {"account", "gl account", "account code", "account number", "account name"},
    Role.COUNTERPARTY: {"vendor", "supplier", "customer", "counterparty", "payee", "party", "vendor name",
                        "supplier name", "customer name"},
    Role.DESCRIPTION: {"memo", "description", "narrative", "text", "line description"},
    Role.DOCUMENT_REF: {"document number", "document no", "doc no", "reference", "invoice number", "source document"},
    Role.SOURCE: {"source", "module", "journal source", "journal type", "source system"},
    Role.PREPARER_ID: {"preparer id", "created by id", "entered by id", "user id", "maker id"},
    Role.PREPARER_NAME: {"preparer", "created by", "entered by", "prepared by", "user", "maker"},
    Role.APPROVER_ID: {"approver id", "approved by id", "reviewer id"},
    Role.APPROVER_NAME: {"approver", "approved by", "reviewer", "authorised by", "authorized by"},
    Role.STATUS: {"status", "posting status", "state"},
    Role.COMPANY: {"company", "company code", "entity", "legal entity", "company name"},
}


def _norm(name: str) -> str:
    s = re.sub(r"([a-z])([A-Z])", r"\1 \2", name)
    return " ".join(re.split(r"[^a-z0-9#]+", s.lower())).strip()


def _score(role: Role, c: ColumnStats) -> tuple[float, list[str]]:
    t = _tokens(c.name)
    s, why = 0.0, []

    def add(points: float, reason: str) -> None:
        nonlocal s
        s += points
        why.append(f"{'+' if points >= 0 else ''}{points:g} {reason}")

    if _norm(c.name) in _EXACT.get(role, set()):
        add(2, "common column name for this role")

    is_id_named = _has(t, *_ID_WORDS)
    if role is Role.ENTRY_ID:
        if _has(t, "entry", "journal", "transaction", "txn", "voucher", "je", "gj", "booking"):
            add(4, "name says entry/journal/transaction")
        if is_id_named:
            add(1, "name says id/number")
        if _has(t, "line", "parent", "document", "doc", "invoice", "reference", "ref"):
            add(-4, "name points at a line or source document")
        if c.text and 0.02 <= c.distinct_ratio <= 0.95:
            add(2, f"repeats across lines (distinct ratio {c.distinct_ratio:.2f})")
        if c.entry_code_share > 0.9:
            add(1, "values look like entry codes")
    elif role is Role.LINE_ID:
        if _has(t, "line") and is_id_named and not _has(t, "parent"):
            add(4, "name says line id")
        if _has(t, "parent"):
            add(-3, "parent reference, not the line itself")
        if c.distinct_ratio > 0.99:
            add(1, "unique per row")
    elif role is Role.LINE_NO:
        if t <= {"line", "no", "nr", "number", "num", "#"} and _has(t, "line"):
            add(4, "name says line number")
        if c.sql_type == "BIGINT":
            add(1, "integer")
    elif role is Role.DATE:
        if c.is_date:
            add(3, "date values")
        if _has(t, "date", "dt", "day"):
            add(1, "name says date")
        if _has(t, "posting", "posted", "booking", "gl", "effective", "accounting", "transaction"):
            add(1, "posting/effective date")
        if _has(t, "due", "created", "entered", "modified", "approval", "approved"):
            add(-1, "secondary date")
    elif role in (Role.DEBIT, Role.CREDIT):
        words = ("debit", "dr", "soll") if role is Role.DEBIT else ("credit", "cr", "haben")
        if _has(t, *words):
            add(4, f"name says {role.value}")
        if c.numeric:
            add(1, "numeric")
        elif s > 0:
            add(-4, "not numeric")
    elif role is Role.AMOUNT:
        if _has(t, "amount", "amt", "value", "betrag", "net", "total", "sum"):
            add(4, "name says amount")
        if _has(t, "debit", "credit", "dr", "cr", "qty", "quantity", "rate", "price"):
            add(-3, "debit/credit/quantity, not a signed amount")
        if c.numeric:
            add(1, "numeric")
        elif s > 0:
            add(-4, "not numeric")
    elif role is Role.ACCOUNT:
        if _has(t, "account", "acct", "gl", "konto", "ledger"):
            add(4, "name says account")
        if _has(t, "bank", "vendor", "customer", "supplier", "parent", "type"):
            add(-1, "related but not the GL account")
        if c.text and c.distinct_ratio < 0.2:
            add(1, "limited set of values")
    elif role is Role.COUNTERPARTY:
        if _has(t, "vendor", "supplier", "customer", "counterparty", "payee", "party", "client", "creditor",
                "debtor", "partner"):
            add(4, "name says counterparty")
    elif role is Role.DESCRIPTION:
        if _has(t, "memo", "description", "desc", "narrative", "text", "details", "explanation", "comment",
                "remark", "narration", "purpose"):
            add(4, "name says description")
        if c.text and c.avg_len > 20:
            add(1, f"long text (avg {c.avg_len:.0f} chars)")
    elif role is Role.DOCUMENT_REF:
        if _has(t, "document", "doc", "reference", "ref", "invoice", "receipt", "voucher"):
            add(3, "name says document/reference")
        if is_id_named:
            add(1, "name says id/number")
        if _has(t, "entry", "journal", "line"):
            add(-3, "entry or line key, not a source document")
    elif role is Role.SOURCE:
        if _has(t, "source", "module", "origin", "subledger", "journal type", "category", "type", "system"):
            add(3, "name says source/module")
        if c.text and c.distinct_ratio < 0.01:
            add(1, "few distinct values")
    elif role in (Role.PREPARER_ID, Role.PREPARER_NAME, Role.APPROVER_ID, Role.APPROVER_NAME):
        words = _PREP_WORDS if role in (Role.PREPARER_ID, Role.PREPARER_NAME) else _APPR_WORDS
        wants_id = role in (Role.PREPARER_ID, Role.APPROVER_ID)
        if _has(t, *words):
            add(4, "name says " + ("preparer/creator" if words is _PREP_WORDS else "approver/reviewer"))
        other = _APPR_WORDS if words is _PREP_WORDS else _PREP_WORDS
        if _has(t, *other):
            add(-4, "belongs to the other role")
        if _has(t, "date", "time", "at", "on"):
            add(-4, "a timestamp, not a person")
        if wants_id:
            if is_id_named:
                add(2, "name says id")
            if c.person_id_share > 0.8:
                add(1, "values look like person ids")
            if c.person_name_share > 0.5:
                add(-2, "values look like names")
        else:
            if is_id_named:
                add(-2, "name says id")
            if c.person_name_share > 0.5:
                add(1, "values look like names")
    elif role is Role.STATUS:
        if _has(t, "status", "state", "posted"):
            add(4, "name says status")
    elif role is Role.COMPANY:
        if _has(t, "company", "entity", "bukrs", "legal"):
            add(4, "name says company")
    return s, why


def build_profile(dataset: str, table: str, row_count: int, stats: list[ColumnStats],
                  overrides: dict[str, str] | None = None) -> SchemaProfile:
    overrides = overrides or {}
    warnings: list[str] = []
    names = {c.name for c in stats}
    roles: dict[str, RoleMatch] = {}
    taken: set[str] = set()

    for role_name, col in overrides.items():
        if role_name not in {r.value for r in Role}:
            warnings.append(f"override for unknown role {role_name!r} ignored")
        elif col not in names:
            warnings.append(f"override {role_name} -> {col!r}: no such column")
        else:
            roles[role_name] = RoleMatch(role_name, col, 99, "override", ["set in config"])
            taken.add(col)

    candidates: list[tuple[float, Role, ColumnStats, list[str]]] = []
    scored: dict[Role, list[tuple[float, str]]] = {r: [] for r in Role}
    for r in Role:
        if r.value in roles:
            continue
        for c in stats:
            sc, why = _score(r, c)
            if sc > 0:
                scored[r].append((sc, c.name))
            if sc >= MIN_SCORE:
                candidates.append((sc, r, c, why))

    for sc, r, c, why in sorted(candidates, key=lambda x: -x[0]):
        if r.value in roles or c.name in taken:
            continue
        conf = "high" if sc >= 6 else "medium" if sc >= 4.5 else "low"
        alts = [{"column": n, "score": s} for s, n in sorted(scored[r], reverse=True) if n != c.name][:3]
        roles[r.value] = RoleMatch(r.value, c.name, sc, conf, why, alts)
        taken.add(c.name)

    if Role.AMOUNT.value not in roles and Role.DEBIT.value in roles and Role.CREDIT.value in roles:
        roles[Role.AMOUNT.value] = RoleMatch(
            Role.AMOUNT.value, None, 0, "derived",
            [f"no amount column: use coalesce({roles['debit'].column},0) - coalesce({roles['credit'].column},0)"])
    for r in Role:
        roles.setdefault(r.value, RoleMatch(r.value, None, 0, "none", ["no column scored high enough"],
                                            [{"column": n, "score": s} for s, n in sorted(scored[r], reverse=True)][:3]))

    missing = [r.value for r in REQUIRED if roles[r.value].column is None]
    if roles[Role.AMOUNT.value].column is None and roles[Role.AMOUNT.value].confidence != "derived":
        missing.append(Role.AMOUNT.value)
    if roles[Role.COUNTERPARTY.value].column is None and roles[Role.DESCRIPTION.value].column:
        warnings.append("no counterparty column: counterparties must be parsed from the description "
                        f"({roles[Role.DESCRIPTION.value].column})")
    for r, m in roles.items():
        if m.confidence == "low":
            warnings.append(f"{r} -> {m.column} has low confidence; check or override it")

    return SchemaProfile(dataset=dataset, table=table, row_count=row_count,
                         roles={r.value: roles[r.value] for r in Role}, missing_required=missing,
                         warnings=warnings, columns=[asdict(c) for c in stats])
