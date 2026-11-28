"""Journals and approvals: segregation of duties, authority limits, timing, reversals, unusual accounts.
ISA 240 journal-entry testing, COSO control activities, management override."""

from __future__ import annotations

from papertrail.screening.base import Rule, RuleContext, ids, money, one, people, who


class SelfApproval(Rule):
    id = "SELF_APPROVAL"
    title = "Preparer approved their own entry"
    severity = "M"
    standard = "COSO segregation of duties; ISA 240 management override"
    targets = "the person who both prepared and approved"
    innocent = "a policy or delegation lets a small team approve its own routine journals; executives with exceptions"

    def sql(self, ctx: RuleContext) -> str:
        return f"""
        SELECT e.preparer_id || '|' || coalesce(e.source, '') AS hit_key,
               {one('e.preparer_id', 'preparer_and_approver')} AS persons,
               {ids()} AS entry_ids, sum(e.amount) AS amount,
               {who('e.preparer_id', 'any_value(e.preparer_name)')} || ' prepared and approved ' || count(*) ||
                 ' own ' || coalesce(e.source, '') || ' entries totalling ' || {money('sum(e.amount)')} AS explanation,
               to_json({{'entries': count(*), 'source': any_value(e.source), 'max_amount': max(e.amount)}}) AS details
        FROM {ctx.E} e
        WHERE e.manual AND e.approver_id = e.preparer_id
        GROUP BY e.preparer_id, e.source"""


def _approval_base(ctx: RuleContext) -> str:
    """Every approved entry with the approver's own limit and the best limit delegated to them on that date."""
    deleg = ""
    if ctx.catalog.has("delegations"):
        deleg = f"""
        , dl AS (
            SELECT e.entry_id, max(coalesce(lf.approval_limit, 1e18)) AS deleg_limit, list(DISTINCT d.from_id) AS delegators
            FROM {ctx.E} e
            JOIN {ctx.t('_delegations')} d ON d.to_id = e.approver_id
                 AND e.entry_date BETWEEN coalesce(d.valid_from, DATE '0001-01-01') AND coalesce(d.valid_to, DATE '9999-12-31')
            JOIN {ctx.t('_staff')} sf ON sf.person_id = d.from_id
            LEFT JOIN {ctx.t('_limits')} lf ON lf.title_norm = sf.title_norm
            GROUP BY e.entry_id)"""
    join = "LEFT JOIN dl ON dl.entry_id = e.entry_id" if deleg else ""
    dcols = "dl.deleg_limit, dl.delegators" if deleg else "NULL::DOUBLE AS deleg_limit, NULL::VARCHAR[] AS delegators"
    return f"""
        WITH x AS (SELECT 1){deleg}
        , ap AS (
            SELECT e.*, s.title AS approver_title, l.title_norm IS NOT NULL AS has_limit_row,
                   coalesce(l.approval_limit, 1e18) AS own_limit, {dcols}
            FROM {ctx.E} e
            JOIN {ctx.t('_staff')} s ON s.person_id = e.approver_id
            LEFT JOIN {ctx.t('_limits')} l ON l.title_norm = s.title_norm
            {join}
            WHERE e.approver_id IS NOT NULL)"""


class ApprovalOverLimit(Rule):
    id = "APPROVAL_OVER_LIMIT"
    title = "Entry amount above the approver's authority limit"
    severity = "H"
    standard = "COSO authorisation; ISA 240 override of controls; authority matrix"
    targets = "the approver (and the preparer if they chose that approver)"
    innocent = "the limit applies to a different document (invoice vs payment run); a delegation missing from the register"
    requires = ("staff", "limits")

    def sql(self, ctx: RuleContext) -> str:
        return _approval_base(ctx) + f"""
        SELECT ap.approver_id || '|' || coalesce(ap.source, '') AS hit_key,
               list_concat({one('ap.approver_id', 'approver')}, {people('list(DISTINCT ap.preparer_id)', 'preparer')}) AS persons,
               list_sort(list(DISTINCT ap.entry_id)) AS entry_ids, sum(ap.amount) AS amount,
               {who('ap.approver_id', 'any_value(ap.approver_name)')} || ' (' || any_value(ap.approver_title) || ', limit ' ||
                 {money('any_value(ap.own_limit)')} || ') approved ' || count(*) || ' ' || coalesce(ap.source, '') ||
                 ' entries above the limit, largest ' || {money('max(ap.amount)')} ||
                 CASE WHEN count(*) FILTER (WHERE ap.approver_id = ap.preparer_id) > 0
                      THEN '; ' || count(*) FILTER (WHERE ap.approver_id = ap.preparer_id) || ' of them self-prepared' ELSE '' END
                 AS explanation,
               to_json({{'entries': count(*), 'limit': any_value(ap.own_limit), 'max_amount': max(ap.amount),
                         'self_prepared': count(*) FILTER (WHERE ap.approver_id = ap.preparer_id)}}) AS details
        FROM ap
        -- a delegation raises the limit, but never covers approving your own entry
        WHERE ap.has_limit_row AND ap.own_limit > 0 AND ap.amount > ap.own_limit
          AND (ap.amount > coalesce(ap.deleg_limit, 0) OR ap.approver_id = ap.preparer_id)
        GROUP BY ap.approver_id, ap.source"""


class ApprovalWithoutAuthority(Rule):
    id = "APPROVAL_WITHOUT_AUTHORITY"
    title = "Approved by a role with no approval authority, outside any delegation"
    severity = "M"
    standard = "Delegation of authority; COSO authorisation; ISA 240"
    targets = "the approver; the preparer who routed the entry to them"
    innocent = "delegation register incomplete; a workflow that records the clerk instead of the approver"
    requires = ("staff", "limits")

    def sql(self, ctx: RuleContext) -> str:
        return _approval_base(ctx) + f"""
        SELECT ap.approver_id || '|' || coalesce(ap.source, '') AS hit_key,
               list_concat({one('ap.approver_id', 'approver')}, {people('list(DISTINCT ap.preparer_id)', 'preparer')}) AS persons,
               list_sort(list(DISTINCT ap.entry_id)) AS entry_ids, sum(ap.amount) AS amount,
               {who('ap.approver_id', 'any_value(ap.approver_name)')} || ' (' || any_value(ap.approver_title) ||
                 ', no approval authority) approved ' || count(*) || ' ' || coalesce(ap.source, '') ||
                 ' entries with no delegation covering the date, total ' || {money('sum(ap.amount)')} AS explanation,
               to_json({{'entries': count(*), 'self_prepared': count(*) FILTER (WHERE ap.approver_id = ap.preparer_id)}}) AS details
        FROM ap
        WHERE ap.has_limit_row AND ap.own_limit = 0 AND ap.amount > 0
          AND (ap.deleg_limit IS NULL OR ap.amount > ap.deleg_limit)
        GROUP BY ap.approver_id, ap.source"""


class ApproverNotManager(Rule):
    id = "APPROVER_NOT_MANAGER"
    title = "Approved by someone other than the preparer's manager, where the manager normally approves"
    severity = "L"
    standard = "COSO authorisation (approval shopping, collusion)"
    targets = "the preparer and the approver"
    innocent = "acting manager, holiday cover, matrix organisation"
    requires = ("staff",)

    def sql(self, ctx: RuleContext) -> str:
        S = ctx.t("_staff")
        return f"""
        WITH m AS (SELECT e.*, s.manager_id FROM {ctx.E} e JOIN {S} s ON s.person_id = e.preparer_id
                   WHERE e.manual AND e.approver_id IS NOT NULL),
             src AS (SELECT source FROM m GROUP BY source
                     HAVING count(*) >= 50 AND avg(CASE WHEN approver_id = manager_id THEN 1 ELSE 0 END) >= 0.5)
        SELECT m.preparer_id || '|' || m.approver_id || '|' || m.source AS hit_key,
               list_concat({one('m.preparer_id', 'preparer')}, {one('m.approver_id', 'approver')}) AS persons,
               {ids('m.entry_id')} AS entry_ids, sum(m.amount) AS amount,
               {who('m.preparer_id', 'any_value(m.preparer_name)')} || ' had ' || count(*) || ' ' || m.source ||
                 ' entries approved by ' || {who('m.approver_id', 'any_value(m.approver_name)')} ||
                 ' instead of their manager' AS explanation,
               to_json({{'entries': count(*), 'manager_id': any_value(m.manager_id)}}) AS details
        FROM m JOIN src USING (source)
        WHERE m.approver_id <> coalesce(m.manager_id, '') AND m.approver_id <> m.preparer_id
        GROUP BY m.preparer_id, m.approver_id, m.source"""


class OffCycleEntry(Rule):
    id = "OFF_CYCLE_ENTRY"
    title = "Entry on a weekday its process almost never uses, or on a weekend"
    severity = "L"
    standard = "ISA 240 journal-entry characteristics (unusual timing); payment-run policies"
    targets = "the preparer"
    innocent = "urgent payment with approval; a public holiday moved the run; system catch-up"

    def sql(self, ctx: RuleContext) -> str:
        share = ctx.cfg.rare_weekday_share
        return f"""
        WITH d AS (SELECT source, weekday, count(*) n, sum(count(*)) OVER (PARTITION BY source) total
                   FROM {ctx.E} GROUP BY source, weekday),
             rare AS (SELECT source, weekday FROM d WHERE total >= 50 AND (n::DOUBLE / total < {share} OR weekday >= 6))
        SELECT coalesce(e.preparer_id, 'system') || '|' || e.source AS hit_key,
               {one('e.preparer_id', 'preparer')} AS persons, {ids()} AS entry_ids, sum(e.amount) AS amount,
               count(*) || ' ' || e.source || ' entries on rarely used days (' ||
                 array_to_string(list_sort(list(DISTINCT dayname(e.entry_date))), ', ') || ') prepared by ' ||
                 {who('e.preparer_id', 'any_value(e.preparer_name)')} AS explanation,
               to_json({{'entries': count(*), 'weekdays': list(DISTINCT e.weekday)}}) AS details
        FROM {ctx.E} e JOIN rare USING (source, weekday)
        GROUP BY e.preparer_id, e.source"""


class ReversalPattern(Rule):
    id = "REVERSAL_PATTERN"
    title = "Reversal whose original is missing or has a different amount"
    severity = "M"
    standard = "ISA 240 (concealment through reversals)"
    targets = "the preparer of the reversal"
    innocent = "original posted in a prior year not in this ledger; partial reversal by design"

    def sql(self, ctx: RuleContext) -> str:
        return f"""
        SELECT r.entry_id AS hit_key,
               list_concat({one('r.preparer_id', 'preparer')}, {one('r.approver_id', 'approver')}) AS persons,
               list_filter([r.entry_id, o.entry_id], lambda x: x IS NOT NULL) AS entry_ids, r.amount,
               'Entry ' || r.entry_id || ' reverses ' || r.reversal_of ||
                 CASE WHEN o.entry_id IS NULL THEN ', which is not in the ledger'
                      ELSE ' but for ' || {money('r.amount')} || ' instead of ' || {money('o.amount')} END ||
                 '; prepared by ' || {who('r.preparer_id', 'r.preparer_name')} AS explanation,
               to_json({{'original_found': o.entry_id IS NOT NULL, 'original_amount': o.amount,
                         'days_after': date_diff('day', o.entry_date, r.entry_date)}}) AS details
        FROM {ctx.E} r LEFT JOIN {ctx.E} o ON o.entry_id = r.reversal_of
        WHERE r.reversal_of IS NOT NULL AND (o.entry_id IS NULL OR abs(o.amount - r.amount) > 0.01)"""


def _share_rule_sql(ctx: RuleContext, flag: str, label: str, ratio: float) -> str:
    """Preparers whose share of manual entries with `flag` is `ratio` times the population's (per source)."""
    k = ctx.cfg.min_hits_per_person
    return f"""
        WITH m AS (SELECT e.*, ({flag}) AS f FROM {ctx.E} e WHERE e.manual),
             pop AS (SELECT source, avg(f::INT) AS pop_share FROM m GROUP BY source),
             per AS (SELECT m.preparer_id, m.source, count(*) n, count(*) FILTER (WHERE f) nf,
                            list(m.entry_id ORDER BY m.amount DESC) FILTER (WHERE f) AS eids,
                            sum(m.amount) FILTER (WHERE f) AS amt, any_value(m.preparer_name) AS pname
                     FROM m GROUP BY 1, 2)
        SELECT per.preparer_id || '|' || per.source AS hit_key, {one('per.preparer_id', 'preparer')} AS persons,
               per.eids AS entry_ids, per.amt AS amount,
               {who('per.preparer_id', 'per.pname')} || ': ' || per.nf || ' of ' || per.n || ' manual ' || per.source ||
                 ' entries {label} (' || round(100.0 * per.nf / per.n) || '% vs ' || round(100.0 * pop.pop_share) ||
                 '% for everyone)' AS explanation,
               to_json({{'flagged': per.nf, 'entries': per.n, 'share': per.nf::DOUBLE / per.n, 'population_share': pop.pop_share}}) AS details
        FROM per JOIN pop USING (source)
        WHERE per.nf >= {k} AND per.nf::DOUBLE / per.n >= greatest({ratio} * pop.pop_share, 0.05)"""


class PeriodEndManual(Rule):
    id = "PERIOD_END_MANUAL"
    title = "Unusual share of manual entries in the last days of a month"
    severity = "L"
    standard = "ISA 240 journal-entry characteristics (period-end adjustments)"
    targets = "the preparer"
    innocent = "normal month-end close work"

    def sql(self, ctx: RuleContext) -> str:
        days = ctx.cfg.period_end_days
        return _share_rule_sql(ctx, f"date_diff('day', e.entry_date, last_day(e.entry_date)) < {days}",
                               f"in the last {days} days of a month", 2.0)


class RoundAmount(Rule):
    id = "ROUND_AMOUNT"
    title = "Unusual share of round amounts on manual entries"
    severity = "L"
    standard = "ISA 240 journal-entry characteristics; Benford-style digit tests"
    targets = "the preparer"
    innocent = "rent, fees, dividends and loan instalments are often round"

    def sql(self, ctx: RuleContext) -> str:
        unit = ctx.cfg.round_unit
        return _share_rule_sql(ctx, f"e.amount >= {unit} AND e.amount % {unit} = 0", f"in round multiples of {unit:g}", 3.0)


class UnusualAccount(Rule):
    id = "UNUSUAL_ACCOUNT"
    title = "Entry posted to an account its kind of entry almost never uses"
    severity = "M"
    standard = "ISA 240 (unusual account combinations); ACFE fictitious refunds / concealment"
    targets = "the preparer (and approver)"
    innocent = "one-off reclassification; new account introduced mid-year"

    def sql(self, ctx: RuleContext) -> str:
        return f"""
        WITH a AS (SELECT e.entry_id, e.kind, unnest(e.accounts) AS account FROM {ctx.E} e),
             k AS (SELECT kind, count(DISTINCT entry_id) n FROM a GROUP BY kind HAVING count(DISTINCT entry_id) >= 50),
             ka AS (SELECT kind, account, count(DISTINCT entry_id) n FROM a GROUP BY 1, 2),
             rare AS (SELECT ka.kind, ka.account, ka.n, k.n AS kind_n FROM ka JOIN k USING (kind)
                      WHERE ka.n::DOUBLE / k.n < 0.01 AND ka.n <= 5)
        SELECT r.kind || '|' || r.account AS hit_key,
               list_concat({people('list(DISTINCT e.preparer_id)', 'preparer')}, {people('list(DISTINCT e.approver_id)', 'approver')}) AS persons,
               {ids()} AS entry_ids, sum(e.amount) AS amount,
               count(DISTINCT e.entry_id) || ' "' || r.kind || '" entries use account ' || r.account ||
                 ', used by only ' || r.n || ' of ' || r.kind_n || ' entries of that kind' AS explanation,
               to_json({{'kind': r.kind, 'account': r.account, 'kind_entries': r.kind_n}}) AS details
        FROM rare r JOIN a USING (kind, account) JOIN {ctx.E} e ON e.entry_id = a.entry_id
        GROUP BY r.kind, r.account, r.n, r.kind_n"""


RULES = [SelfApproval(), ApprovalOverLimit(), ApprovalWithoutAuthority(), ApproverNotManager(), OffCycleEntry(),
         ReversalPattern(), PeriodEndManual(), RoundAmount(), UnusualAccount()]
