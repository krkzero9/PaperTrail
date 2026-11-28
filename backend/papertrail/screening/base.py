"""Rule interface. A rule is one class with metadata (what fraud, why, innocent explanations) and a SQL query.

The query reads the normalised views (`_entries`, `_staff`, `_limits`, ...) and returns one row per hit with:
  hit_key     VARCHAR    stable key within the rule (person, pair of invoices, ...)
  persons     STRUCT(id VARCHAR, role VARCHAR)[]   everyone the hit points at, with how (preparer, approver, payee...)
  entry_ids   VARCHAR[]  ledger entry numbers that evidence the hit (= PBC transaction IDs)
  amount      DOUBLE     money involved
  explanation VARCHAR    one sentence an auditor can read
  details     JSON       numbers behind the explanation
Rules never call a model and never hard-code a dataset's names, accounts or columns.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from papertrail.config import ScreeningConfig
from papertrail.db import qualified
from papertrail.screening.records import RecordCatalog


@dataclass
class RuleContext:
    dataset: str
    cfg: ScreeningConfig
    catalog: RecordCatalog
    tables: dict[str, list[str]] = field(default_factory=dict)   # record table -> columns (for rules that look for fields)

    def t(self, name: str) -> str:
        return qualified(self.dataset, name)

    @property
    def E(self) -> str:
        return self.t("_entries")

    def lit(self, s: str) -> str:
        return "'" + s.replace("'", "''") + "'"


class Skip(Exception):
    """Raised by Rule.sql when the data needed for the rule is not there (reason is shown in the UI)."""


class Rule:
    id: str = ""
    title: str = ""
    severity: str = "M"          # H = can be an accusation signal, M = supporting, L = context
    standard: str = ""
    targets: str = ""            # who the rule points at
    innocent: str = ""           # common innocent explanations
    requires: tuple[str, ...] = ()   # record catalog kinds needed (staff, limits, ...)
    hit_severity: bool = False       # True: the query returns a `severity` column per hit

    def sql(self, ctx: RuleContext) -> str:
        raise NotImplementedError

    def meta(self) -> dict:
        return {"rule_id": self.id, "title": self.title, "severity": self.severity, "standard": self.standard,
                "targets": self.targets, "innocent": self.innocent, "requires": list(self.requires)}


# --- small SQL helpers shared by rules -------------------------------------------------------------

def people(expr_list: str, role: str) -> str:
    """list of IDs -> list of {id, role} structs."""
    return f"list_transform({expr_list}, lambda x: {{'id': x, 'role': '{role}'}})"


def one(expr: str, role: str) -> str:
    return f"[{{'id': {expr}, 'role': '{role}'}}]"


def money(expr: str) -> str:
    return f"format('{{:,.2f}}', ({expr})::DOUBLE)"


def ids(expr: str = "e.entry_id") -> str:
    return f"list_sort(list(DISTINCT {expr}))"


def who(id_expr: str, name_expr: str) -> str:
    return f"coalesce({name_expr} || ' (' || {id_expr} || ')', {id_expr}, '?')"
