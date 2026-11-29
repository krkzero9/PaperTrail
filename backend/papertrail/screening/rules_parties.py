"""Billing, payroll, expenses, related parties and revenue (ACFE fraud tree: asset misappropriation,
corruption, financial statement fraud)."""

from __future__ import annotations

from papertrail.db import ident
from papertrail.screening.base import Rule, RuleContext, Skip, ids, money, one, people, who
from papertrail.screening.records import norm_sql


def _is_payment(ctx: RuleContext, alias: str = "e") -> str:
    """Money left the company: a cash/bank account was credited."""
    return f"list_bool_or(list_transform(coalesce({alias}.credit_accounts, []), lambda a: regexp_matches(a, {ctx.lit(ctx.cfg.cash_account_pattern)})))"


def _master_names(ctx: RuleContext) -> str:
    parts = [f"SELECT name_norm FROM {ctx.t(v)}" for k, v in
             (("suppliers", "_suppliers"), ("customers", "_customers"), ("staff", "_staff")) if ctx.catalog.has(k)]
    return " UNION ".join(parts) if parts else "SELECT NULL::VARCHAR WHERE false"


class DuplicateInvoiceRekeyed(Rule):
    id = "DUP_INVOICE_REKEYED"
    title = "Invoice re-entered with a suffix (R, /2, -A) for the same party and amount"
    severity = "H"
    standard = "ACFE billing schemes (duplicate payments); duplicate-check override policies"
    targets = "the preparer who entered the re-keyed copy; whoever can override the duplicate check"
    innocent = "genuine re-issue after a credit note; a correction that was voided"

    def sql(self, ctx: RuleContext) -> str:
        sfx = ctx.lit(ctx.cfg.rekey_suffix)
        return f"""
        WITH r AS (SELECT e.*, regexp_replace(e.invoice_no, {sfx}, '') AS base_no FROM {ctx.E} e
                   WHERE e.invoice_no IS NOT NULL AND regexp_matches(e.invoice_no, {sfx}) AND e.cp_norm <> ''
                     AND NOT {_is_payment(ctx)}),   -- the invoice posting; its payments are evidence below
             pair AS (SELECT r.entry_id AS copy_id, b.entry_id AS orig_id, r.invoice_no, r.base_no, r.cp_norm,
                             r.counterparty, r.amount, r.preparer_id, r.preparer_name, r.approver_id, b.preparer_id AS orig_preparer
                      FROM r JOIN {ctx.E} b ON b.cp_norm = r.cp_norm AND b.invoice_no = r.base_no AND b.source = r.source
                           AND abs(b.amount - r.amount) <= 0.01 AND b.entry_id <> r.entry_id
                      QUALIFY row_number() OVER (PARTITION BY r.entry_id ORDER BY b.entry_date, b.entry_id) = 1),
             rel AS (SELECT p.copy_id, list_sort(list(DISTINCT x.entry_id)) AS all_ids,
                            bool_or(x.is_void) AS voided, count(DISTINCT x.entry_id) FILTER (WHERE {_is_payment(ctx, 'x')}) AS payments
                     FROM pair p JOIN {ctx.E} x ON x.cp_norm = p.cp_norm AND x.invoice_no IN (p.invoice_no, p.base_no)
                     GROUP BY p.copy_id)
        SELECT p.copy_id AS hit_key,
               list_concat({one('p.preparer_id', 'preparer')}, {one('p.approver_id', 'approver')}) AS persons,
               rel.all_ids AS entry_ids, p.amount,
               {who('p.preparer_id', 'p.preparer_name')} || ' entered invoice ' || p.invoice_no || ' from ' || p.counterparty ||
                 ' for ' || {money('p.amount')} || ', a copy of invoice ' || p.base_no || ' (same party, same amount); ' ||
                 rel.payments || ' payment(s) found' || CASE WHEN rel.voided THEN ', later voided' ELSE '' END AS explanation,
               to_json({{'copy_entry': p.copy_id, 'original_entry': p.orig_id, 'original_preparer': p.orig_preparer,
                         'payments': rel.payments, 'voided': rel.voided}}) AS details
        FROM pair p JOIN rel USING (copy_id)"""


class DuplicateInvoiceExact(Rule):
    id = "DUP_INVOICE_EXACT"
    title = "Same invoice number for the same party posted more than once"
    severity = "M"
    standard = "ACFE billing schemes (duplicate payments)"
    targets = "the preparers"
    innocent = "recurring fixed fees with reused numbers; a duplicate that was voided"

    def sql(self, ctx: RuleContext) -> str:
        return f"""
        SELECT e.source || '|' || e.cp_norm || '|' || e.invoice_no AS hit_key,
               list_concat({people('list(DISTINCT e.preparer_id)', 'preparer')}, {people('list(DISTINCT e.approver_id)', 'approver')}) AS persons,
               {ids()} AS entry_ids, sum(e.amount) AS amount,
               'Invoice ' || e.invoice_no || ' from ' || any_value(e.counterparty) || ' posted ' || count(DISTINCT e.entry_id) ||
                 ' times in ' || e.source || ' (' || {money('sum(e.amount)')} || ')' AS explanation,
               to_json({{'postings': count(DISTINCT e.entry_id), 'amounts': list(DISTINCT e.amount)}}) AS details
        FROM {ctx.E} e
        WHERE e.invoice_no IS NOT NULL AND e.cp_norm <> '' AND NOT e.is_void
        GROUP BY e.source, e.cp_norm, e.invoice_no
        HAVING count(DISTINCT e.entry_id) > 1"""


class JustBelowThreshold(Rule):
    id = "JUST_BELOW_THRESHOLD"
    title = "Unusual share of a person's entries just under an approval or round threshold"
    severity = "M"
    standard = "ACFE expense and billing schemes (splitting to stay under limits)"
    targets = "the preparer / claimant"
    innocent = "fixed per-diems or price lists that sit just under a limit"

    def sql(self, ctx: RuleContext) -> str:
        th = sorted({float(t) for t in ctx.cfg.thresholds if t > 0})
        values = ", ".join(f"{t}::DOUBLE" for t in th)      # unnest of a list: portable to ClickHouse (arrayJoin)
        lim = (f" UNION SELECT DISTINCT approval_limit FROM {ctx.t('_limits')} WHERE approval_limit > 0"
               if ctx.catalog.has("limits") else "")
        band, k = ctx.cfg.below_threshold_band, ctx.cfg.min_hits_per_person
        return f"""
        WITH t AS (SELECT unnest([{values}]) AS thr{lim}),
             m AS (SELECT * FROM {ctx.E} WHERE manual AND amount > 0),
             b AS (SELECT m.entry_id, m.preparer_id, m.preparer_name, m.source, m.amount, t.thr,
                          m.amount >= t.thr * (1 - {band}) AND m.amount < t.thr AS below
                   FROM m CROSS JOIN t),
             pop AS (SELECT source, thr, avg(below::INT) AS pop_share FROM b GROUP BY 1, 2),
             per AS (SELECT preparer_id, source, thr, count(*) n, count(*) FILTER (WHERE below) nb,
                            list(entry_id ORDER BY amount DESC) FILTER (WHERE below) eids,
                            sum(amount) FILTER (WHERE below) amt, any_value(preparer_name) pname
                     FROM b GROUP BY 1, 2, 3),
             hit AS (SELECT per.*, pop.pop_share,
                            row_number() OVER (PARTITION BY per.preparer_id, per.source ORDER BY per.nb::DOUBLE / per.n DESC) rk
                     FROM per JOIN pop USING (source, thr)
                     WHERE per.nb >= {k} AND per.nb::DOUBLE / per.n >= greatest(3 * pop.pop_share, 0.2))
        SELECT preparer_id || '|' || source AS hit_key, {one('preparer_id', 'preparer')} AS persons,
               eids AS entry_ids, amt AS amount,
               {who('preparer_id', 'pname')} || ': ' || nb || ' of ' || n || ' ' || source || ' entries fall just under ' ||
                 {money('thr')} || ' (' || round(100.0 * nb / n) || '% vs ' || round(100.0 * pop_share, 1) || '% for everyone)'
                 AS explanation,
               to_json({{'threshold': thr, 'below': nb, 'entries': n, 'population_share': pop_share}}) AS details
        FROM hit WHERE rk = 1"""


class PayAfterLeaving(Rule):
    id = "PAY_AFTER_LEAVING"
    title = "Payroll paid to an employee after their final pay"
    severity = "H"
    standard = "ACFE payroll schemes (ghost employee)"
    targets = "whoever controls payroll status and bank details, NOT automatically the leaver"
    innocent = "final pay split over two runs; severance or holiday pay; rehire"

    def sql(self, ctx: RuleContext) -> str:
        if not ctx.cfg.markers.get("leaving"):
            raise Skip("no 'leaving' marker configured (screening.markers.leaving)")
        staff_join = (f"LEFT JOIN {ctx.t('_staff')} s ON s.employee_no = l.employee_no" if ctx.catalog.has("staff")
                      else "LEFT JOIN (SELECT NULL::VARCHAR employee_no, NULL::VARCHAR person_id, NULL::VARCHAR name) s ON false")
        return f"""
        WITH l AS (SELECT employee_no, min(period) AS last_period, list(entry_id) AS final_ids
                   FROM {ctx.E} WHERE employee_no IS NOT NULL AND is_leaving GROUP BY 1),
             later AS (SELECT e.employee_no, e.entry_id, e.amount, e.period, e.preparer_id, e.approver_id
                       FROM {ctx.E} e JOIN l USING (employee_no)
                       WHERE e.period > l.last_period AND NOT e.is_severance AND NOT e.is_leaving)
        SELECT l.employee_no AS hit_key,
               list_concat({one('s.person_id', 'paid_after_leaving')},
                           {people('list(DISTINCT later.preparer_id)', 'preparer')},
                           {people('list(DISTINCT later.approver_id)', 'approver')}) AS persons,
               list_sort(list_concat(any_value(l.final_ids), list(DISTINCT later.entry_id))) AS entry_ids,
               sum(later.amount) AS amount,
               'Employee ' || l.employee_no || coalesce(' (' || any_value(s.name) || ')', '') || ' had final pay in ' ||
                 strftime(any_value(l.last_period), '%Y-%m') || ' but was paid in ' || count(DISTINCT later.period) ||
                 ' later month(s), ' || {money('sum(later.amount)')} || ' in ' || count(DISTINCT later.entry_id) || ' entries'
                 AS explanation,
               to_json({{'final_pay_period': any_value(l.last_period), 'later_months': count(DISTINCT later.period),
                         'last_paid': max(later.period)}}) AS details
        FROM l JOIN later USING (employee_no) {staff_join}
        GROUP BY l.employee_no, s.person_id"""


class PayeeIsEmployee(Rule):
    id = "PAYEE_IS_EMPLOYEE"
    title = "Payment outside payroll/expenses to a payee whose name is an employee's"
    severity = "M"
    standard = "ACFE conflicts of interest; billing schemes (personal purchases / self-payment)"
    targets = "the employee paid, and the preparer/approver of the payment"
    innocent = "relocation or allowance paid by wire under policy"
    requires = ("staff",)

    def sql(self, ctx: RuleContext) -> str:
        return f"""
        SELECT s.person_id || '|' || e.source AS hit_key,
               list_concat({one('s.person_id', 'payee')}, {people('list(DISTINCT e.preparer_id)', 'preparer')},
                           {people('list(DISTINCT e.approver_id)', 'approver')}) AS persons,
               {ids()} AS entry_ids, sum(e.amount) AS amount,
               count(DISTINCT e.entry_id) || ' ' || e.source || ' payment(s) to ' || any_value(s.name) || ' (' || s.person_id ||
                 ', ' || coalesce(any_value(s.title), '?') || ') totalling ' || {money('sum(e.amount)')} AS explanation,
               to_json({{'entries': count(DISTINCT e.entry_id)}}) AS details
        FROM {ctx.E} e JOIN {ctx.t('_staff')} s ON s.name_norm = e.cp_norm
        WHERE e.employee_no IS NULL AND e.cp_norm <> ''
        GROUP BY s.person_id, e.source"""


class SurnameMatch(Rule):
    id = "SURNAME_MATCH"
    title = "Payee name contains the preparer's or approver's surname"
    severity = "L"
    standard = "ACFE conflicts of interest (undisclosed relatives)"
    targets = "the preparer or approver sharing the surname"
    innocent = "common surnames; the firm is named after a place"
    requires = ("staff",)

    def sql(self, ctx: RuleContext) -> str:
        S = ctx.t("_staff")
        return f"""
        WITH p AS (SELECT * FROM (
                     SELECT e.entry_id, e.amount, e.counterparty, e.cp_norm, e.preparer_id AS pid, 'preparer' AS role FROM {ctx.E} e
                     UNION ALL
                     SELECT e.entry_id, e.amount, e.counterparty, e.cp_norm, e.approver_id AS pid, 'approver' AS role FROM {ctx.E} e) u
                   WHERE u.cp_norm <> '' AND u.pid IS NOT NULL),
             sn AS (SELECT person_id, name, name_norm, list_last(string_split(name_norm, ' ')) AS surname FROM {S})
        SELECT p.pid || '|' || p.cp_norm AS hit_key, {one('p.pid', 'shares_surname')} AS persons,
               {ids('p.entry_id')} AS entry_ids, sum(p.amount) AS amount,
               any_value(sn.name) || ' (' || p.pid || ') was ' || string_agg(DISTINCT p.role, '/') || ' on ' ||
                 count(DISTINCT p.entry_id) || ' entries with ' || any_value(p.counterparty) || ', which shares the surname ' ||
                 any_value(sn.surname) AS explanation,
               to_json({{'entries': count(DISTINCT p.entry_id)}}) AS details
        FROM p JOIN sn ON sn.person_id = p.pid
        WHERE length(sn.surname) >= 4 AND p.cp_norm <> sn.name_norm
          AND list_contains(string_split(p.cp_norm, ' '), sn.surname)
        GROUP BY p.pid, p.cp_norm"""


class PayeeNotInMaster(Rule):
    id = "PAYEE_NOT_IN_MASTER"
    title = "Manual payment to a payee that is not in the supplier, customer or staff lists"
    severity = "M"
    standard = "ACFE billing schemes (shell company); procurement policy"
    targets = "the preparer and approver of the payment"
    innocent = "landlords, tax authorities, banks and advisors paid outside the supplier master"

    def sql(self, ctx: RuleContext) -> str:
        if not (ctx.catalog.has("suppliers") or ctx.catalog.has("customers")):
            raise Skip("no supplier or customer master found")
        return f"""
        SELECT e.cp_norm AS hit_key,
               list_concat({people('list(DISTINCT e.preparer_id)', 'preparer')}, {people('list(DISTINCT e.approver_id)', 'approver')}) AS persons,
               {ids()} AS entry_ids, sum(e.amount) AS amount,
               count(DISTINCT e.entry_id) || ' manual payment(s) to ' || any_value(e.counterparty) ||
                 ', not in master data, totalling ' || {money('sum(e.amount)')} AS explanation,
               to_json({{'entries': count(DISTINCT e.entry_id), 'self_approved': count(*) FILTER (WHERE e.preparer_id = e.approver_id)}}) AS details
        FROM {ctx.E} e
        WHERE e.manual AND e.cp_norm <> '' AND {_is_payment(ctx)} AND e.cp_norm NOT IN ({_master_names(ctx)})
        GROUP BY e.cp_norm"""


class NewPartyQuickPay(Rule):
    id = "NEW_PARTY_QUICK_PAY"
    title = "New payee first booked and paid within days, both by the same person"
    severity = "M"
    standard = "ACFE billing schemes (shell company)"
    targets = "the person who booked and paid the new payee"
    innocent = "genuine new supplier with urgent terms"

    def sql(self, ctx: RuleContext) -> str:
        days = ctx.cfg.new_party_days
        return f"""
        WITH first AS (SELECT cp_norm, min(entry_date) AS first_seen,
                              arg_min(preparer_id, entry_date) AS first_preparer, arg_min(entry_id, entry_date) AS first_entry
                       FROM {ctx.E} WHERE cp_norm <> '' GROUP BY 1),
             start AS (SELECT min(entry_date) + INTERVAL 30 DAY AS d FROM {ctx.E}),
             pay AS (SELECT e.cp_norm, min(e.entry_date) AS paid_on, arg_min(e.preparer_id, e.entry_date) AS payer,
                            arg_min(e.entry_id, e.entry_date) AS pay_entry, arg_min(e.amount, e.entry_date) AS amount,
                            any_value(e.counterparty) AS cp
                     FROM {ctx.E} e WHERE e.cp_norm <> '' AND {_is_payment(ctx)} GROUP BY 1)
        SELECT f.cp_norm AS hit_key, {one('f.first_preparer', 'booked_and_paid')} AS persons,
               list_distinct([f.first_entry, p.pay_entry]) AS entry_ids, p.amount,
               p.cp || ' first appeared on ' || f.first_seen || ' and was paid ' || date_diff('day', f.first_seen, p.paid_on) ||
                 ' day(s) later; both entries by ' || f.first_preparer AS explanation,
               to_json({{'first_seen': f.first_seen, 'paid_on': p.paid_on}}) AS details
        FROM first f JOIN pay p USING (cp_norm), start
        WHERE f.first_seen > start.d AND date_diff('day', f.first_seen, p.paid_on) BETWEEN 0 AND {days}
          AND f.first_preparer = p.payer AND f.first_preparer IS NOT NULL
          AND f.first_entry <> p.pay_entry"""


def _disclosed_party_sql(ctx: RuleContext) -> str:
    """Disclosures joined to a normalised party name (via supplier ID or the disclosed name)."""
    sup = (f"LEFT JOIN {ctx.t('_suppliers')} su ON su.party_id = d.supplier_id" if ctx.catalog.has("suppliers")
           else "LEFT JOIN (SELECT NULL::VARCHAR party_id, NULL::VARCHAR name_norm) su ON false")
    return f"""SELECT d.*, coalesce(su.name_norm, d.supplier_name_norm) AS party_norm
               FROM {ctx.t('_disclosures')} d {sup}
               WHERE coalesce(su.name_norm, d.supplier_name_norm) IS NOT NULL"""


class RelatedPartyPayment(Rule):
    id = "RELATED_PARTY_PAYMENT"
    title = "Business with a party an employee declared an interest in"
    severity = "H"
    standard = "ACFE corruption (conflicts of interest); related-party policies"
    targets = "the declaring employee if they prepared/approved the entries; otherwise context"
    innocent = "declared, approved and at arm's length; the employee had no role in the transactions"
    requires = ("disclosures",)
    hit_severity = True   # H only when the declarant handled the entries, else M

    def sql(self, ctx: RuleContext) -> str:
        return f"""
        WITH d AS ({_disclosed_party_sql(ctx)})
        SELECT d.person_id || '|' || d.party_norm AS hit_key,
               list_concat([{{'id': d.person_id, 'role': CASE WHEN count(*) FILTER (WHERE d.person_id IN (e.preparer_id, e.approver_id)) > 0
                                                         THEN 'declared_interest' ELSE 'declared_interest_uninvolved' END}}],
                           {people('list(DISTINCT e.preparer_id)', 'preparer')},
                           {people('list(DISTINCT e.approver_id)', 'approver')}) AS persons,
               {ids()} AS entry_ids, sum(e.amount) AS amount,
               count(DISTINCT e.entry_id) || ' entries (' || {money('sum(e.amount)')} || ') with ' || any_value(e.counterparty) ||
                 ', where ' || d.person_id || ' declared: ' || coalesce(any_value(d.nature), 'an interest') ||
                 CASE WHEN count(*) FILTER (WHERE d.person_id IN (e.preparer_id, e.approver_id)) > 0
                      THEN '; the declarant prepared/approved ' ||
                           count(DISTINCT e.entry_id) FILTER (WHERE d.person_id IN (e.preparer_id, e.approver_id)) || ' of them'
                      ELSE '; the declarant did not prepare or approve any' END AS explanation,
               CASE WHEN count(*) FILTER (WHERE d.person_id IN (e.preparer_id, e.approver_id)) > 0 THEN 'H' ELSE 'M' END AS severity,
               to_json({{'declared_on': any_value(d.filed_on), 'nature': any_value(d.nature),
                         'declarant_involved': count(DISTINCT e.entry_id) FILTER (WHERE d.person_id IN (e.preparer_id, e.approver_id))}}) AS details
        FROM d JOIN {ctx.E} e ON e.cp_norm = d.party_norm
        GROUP BY d.person_id, d.party_norm"""


class LateDisclosure(Rule):
    id = "LATE_DISCLOSURE"
    title = "Interest declared only after business with the party had started"
    severity = "M"
    standard = "Conflict-of-interest policies (declare before); ACFE corruption"
    targets = "the declaring employee"
    innocent = "the relationship began after the supplier was onboarded"
    requires = ("disclosures",)

    def sql(self, ctx: RuleContext) -> str:
        return f"""
        WITH d AS ({_disclosed_party_sql(ctx)}),
             f AS (SELECT cp_norm, min(entry_date) first_date, arg_min(entry_id, entry_date) first_entry,
                          any_value(counterparty) cp FROM {ctx.E} WHERE cp_norm <> '' GROUP BY 1)
        SELECT d.person_id || '|' || d.party_norm AS hit_key, {one('d.person_id', 'declared_late')} AS persons,
               [f.first_entry] AS entry_ids, NULL::DOUBLE AS amount,
               d.person_id || ' declared an interest in ' || f.cp || ' on ' || d.filed_on || ', ' ||
                 date_diff('day', f.first_date, d.filed_on) || ' days after the first entry with it (' || f.first_entry || ')'
                 AS explanation,
               to_json({{'declared_on': d.filed_on, 'first_entry_date': f.first_date}}) AS details
        FROM d JOIN f ON f.cp_norm = d.party_norm
        WHERE d.filed_on > f.first_date"""


class SharedContactDetails(Rule):
    id = "SHARED_CONTACT_DETAILS"
    title = "Supplier and employee share a bank account, address, phone or email"
    severity = "H"
    standard = "ACFE billing schemes (shell company), payroll schemes"
    targets = "the employee whose details match"
    innocent = "shared office building address; data-entry error"
    requires = ("staff", "suppliers")

    FIELDS = {"bank": r"iban|bank|account.?(no|num)|sort.?code|routing|swift|bic",
              "address": r"address|street|postcode|zip", "phone": r"phone|mobile|tel", "email": r"e.?mail"}

    def sql(self, ctx: RuleContext) -> str:
        import re
        st = ctx.tables.get(ctx.catalog.found["staff"].table, [])
        su = ctx.tables.get(ctx.catalog.found["suppliers"].table, [])
        unions = []
        for kind, pat in self.FIELDS.items():
            a = next((c for c in st if re.search(pat, c, re.I)), None)
            b = next((c for c in su if re.search(pat, c, re.I)), None)
            if a and b:
                # column names come from downloaded CSV headers (untrusted): only through ident() (quotes escaped);
                # `kind` is one of the fixed FIELDS keys, passed as a SQL literal
                sc, uc = ctx.catalog.found["staff"].columns, ctx.catalog.found["suppliers"].columns
                sa, ub = f"s.{ident(a)}", f"u.{ident(b)}"
                unions.append(f"""
                SELECT {ctx.lit(kind)} AS field, CAST(s.{ident(sc['person_id'])} AS VARCHAR) AS person_id,
                       CAST(u.{ident(uc['party_id'])} AS VARCHAR) AS party_id, CAST(u.{ident(uc['name'])} AS VARCHAR) AS party_name,
                       CAST({sa} AS VARCHAR) AS value
                FROM {ctx.t(ctx.catalog.found['staff'].table)} s JOIN {ctx.t(ctx.catalog.found['suppliers'].table)} u
                  ON {norm_sql(sa)} = {norm_sql(ub)} AND {norm_sql(sa)} <> ''""")
        if not unions:
            raise Skip("records have no bank/address/phone/email fields for both staff and suppliers; "
                       "this test runs on PBC documents instead")
        return f"""
        WITH m AS ({' UNION ALL '.join(unions)})
        SELECT m.person_id || '|' || m.party_id || '|' || m.field AS hit_key, {one('m.person_id', 'matches_supplier')} AS persons,
               {ids()} AS entry_ids, sum(e.amount) AS amount,
               'Employee ' || m.person_id || ' and supplier ' || m.party_name || ' share the same ' || m.field AS explanation,
               to_json({{'field': m.field}}) AS details
        FROM m LEFT JOIN {ctx.E} e ON e.cp_norm = {norm_sql('m.party_name')}
        GROUP BY m.person_id, m.party_id, m.party_name, m.field"""


class LargeCreditNote(Rule):
    id = "CREDIT_NOTE_LARGE"
    title = "Credit note far larger than usual"
    severity = "M"
    standard = "ACFE fictitious refunds / revenue manipulation; ISA 240 revenue presumption"
    targets = "the preparer and approver of the credit note"
    innocent = "genuine return or pricing dispute on a large order"

    def sql(self, ctx: RuleContext) -> str:
        return f"""
        WITH c AS (SELECT * FROM {ctx.E} WHERE credit_note_no IS NOT NULL),
             st AS (SELECT quantile_cont(amount, 0.95) p95, median(amount) med, count(*) n FROM c)
        SELECT c.entry_id AS hit_key,
               list_concat({one('c.preparer_id', 'preparer')}, {one('c.approver_id', 'approver')}) AS persons,
               [c.entry_id] AS entry_ids, c.amount,
               'Credit note ' || c.credit_note_no || ' to ' || coalesce(c.counterparty, '?') || ' for ' || {money('c.amount')} ||
                 ' (' || round(c.amount / st.med, 1) || 'x the median credit note), prepared by ' ||
                 {who('c.preparer_id', 'c.preparer_name')} || ', approved by ' || {who('c.approver_id', 'c.approver_name')}
                 AS explanation,
               to_json({{'median': st.med, 'p95': st.p95, 'credit_notes': st.n}}) AS details
        FROM c, st
        WHERE st.n >= 20 AND c.amount >= st.p95 AND c.amount >= 3 * st.med"""


class ManualInvoiceNoFollowup(Rule):
    id = "MANUAL_INVOICE_NO_FOLLOWUP"
    title = "Manually keyed invoice in an automated process, never referenced by any other process"
    severity = "M"
    standard = "ISA 240 revenue presumption; revenue-on-shipment policies"
    targets = "the preparer (and whoever released a billing hold)"
    innocent = "services billed without shipment; follow-up recorded outside this ledger"

    def sql(self, ctx: RuleContext) -> str:
        return f"""
        WITH auto AS (SELECT source FROM {ctx.E} GROUP BY 1 HAVING count(*) >= 100 AND avg(manual::INT) <= 0.2),
             m AS (SELECT e.* FROM {ctx.E} e JOIN auto USING (source) WHERE e.manual AND e.invoice_no IS NOT NULL),
             fu AS (SELECT m.entry_id FROM m JOIN {ctx.E} o ON o.source <> m.source AND o.entry_id <> m.entry_id
                         AND (o.doc_ref = m.invoice_no OR contains(o.memo, m.invoice_no)))
        SELECT m.preparer_id || '|' || m.source AS hit_key,
               list_concat({one('m.preparer_id', 'preparer')}, {people('list(DISTINCT m.approver_id)', 'approver')}) AS persons,
               {ids('m.entry_id')} AS entry_ids, sum(m.amount) AS amount,
               {who('m.preparer_id', 'any_value(m.preparer_name)')} || ' keyed ' || count(*) || ' manual ' || m.source ||
                 ' invoice(s) that no other process (e.g. shipment) references, total ' || {money('sum(m.amount)')} ||
                 CASE WHEN count(m.approver_id) < count(*) THEN '; ' || (count(*) - count(m.approver_id)) || ' without approver' ELSE '' END
                 AS explanation,
               to_json({{'entries': count(*), 'without_approver': count(*) - count(m.approver_id)}}) AS details
        FROM m WHERE m.entry_id NOT IN (SELECT entry_id FROM fu)
        GROUP BY m.preparer_id, m.source"""


class DocumentStageRule(Rule):
    """Tests from the brief that need fields only PBC documents contain. Listed so the gap is visible."""
    def __init__(self, rid: str, title: str, standard: str, targets: str, needs: str):
        self.id, self.title, self.standard, self.targets, self.severity = rid, title, standard, targets, "H"
        self.innocent, self.needs = "genuine change with signed request", needs

    def sql(self, ctx: RuleContext) -> str:
        raise Skip(f"needs {self.needs} (document stage, Prompt 4)")


RULES = [DuplicateInvoiceRekeyed(), DuplicateInvoiceExact(), JustBelowThreshold(), PayAfterLeaving(), PayeeIsEmployee(),
         SurnameMatch(), PayeeNotInMaster(), NewPartyQuickPay(), RelatedPartyPayment(), LateDisclosure(),
         SharedContactDetails(), LargeCreditNote(), ManualInvoiceNoFollowup(),
         DocumentStageRule("PAYROLL_BANK_CHANGE", "Payroll bank details changed shortly before suspicious payments",
                           "ACFE payroll schemes", "whoever edited the bank details", "payroll change forms from PBC"),
         DocumentStageRule("SUPPLIER_BANK_CHANGE", "Supplier bank details changed without a written notice",
                           "ACFE billing schemes", "whoever entered the change", "supplier bank-change notices from PBC")]
