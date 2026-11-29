"""Additional free rules (0 PBC units), company-agnostic. Adds to RULES.md section 2; the original F-rules are untouched.

Usage: python analysis/free_screens_ext.py <dataset>
Writes analysis/out/<ds>/request_plan_ext.csv (entry, rule, why) and analysis/out/<ds>/free_rules_ext.md (self-check + leads).

New rules (each points at ONE entry to request, never at a person to accuse):
  F1c  Flat pay in a title where flat pay is rare, first paid after the first payroll run: request the first payslip.
       (F1 only catches records paid far above peers; a fictitious record at normal pay is caught here.)
  F6   Paid again after a final-pay / severance entry for the same employee: request the first later payslip.
  F4c  A payee paid mostly through manual payments that one person both prepared and approved
       (>= 3 such payments and >= 50 % of that payee's manual payments): request that person's first such payment.
  F7   Sales rep whose share of invoices billed before shipment is >= 3x the median rep (>= 20 invoices):
       request the rep's earliest invoice billed in one period and shipped in a later one.
All columns, account keywords and memo wording come from scripts/field_aliases.json ("free_screens", "free_screens_ext").
Thresholds are relative to the client's own data (title peers, median rep, base self-approval share).
"""
import io
import json
import re
import sys
from pathlib import Path

import pandas as pd

ds = sys.argv[1]
ROOT = Path(__file__).resolve().parents[1]
D, R = ROOT / "data" / ds, ROOT / "data" / ds / "records"
OUT = ROOT / "analysis" / "out" / ds
OUT.mkdir(parents=True, exist_ok=True)
CFG = json.loads((ROOT / "scripts" / "field_aliases.json").read_text(encoding="utf-8"))
FS, X = CFG["free_screens"], CFG["free_screens_ext"]


def pick(df, aliases):
    cols = {c.lower().strip(): c for c in df.columns}
    return {k: next((cols[n] for n in names if n in cols), None) for k, names in aliases.items()}


def table(path):
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    i = next((k for k, l in enumerate(lines) if not l.strip()), -1) + 1
    return pd.read_csv(io.StringIO("\n".join(lines[i:])), dtype=str)


raw = pd.read_csv(D / "ledger.csv", dtype=str)
F = pick(raw, FS["ledger_columns"])
L = pd.DataFrame({k: raw[c] for k, c in F.items() if c})
for c in ("debit", "credit"):
    L[c] = pd.to_numeric(L[c], errors="coerce").fillna(0)
L["date"] = pd.to_datetime(L["date"], format="mixed", errors="coerce")
for c in ("preparer", "approver", "preparer_id", "approver_id", "doc"):
    if c not in L:
        L[c] = None
acc = L.account.str.lower().fillna("")
A = FS["account_keywords"]
is_ap = acc.str.contains(A["payable"]) & ~acc.str.contains(FS["payables_exclude"])
is_wage = acc.str.contains(A["wages"]) & ~acc.str.contains("payable|withhold|tax")
is_cash = acc.str.contains(A["cash"])
is_rev = acc.str.contains(X["revenue_account"]) & ~acc.str.contains(X["revenue_exclude"])
is_cos = acc.str.contains(X["cost_of_sales_account"])
L["wage_dr"] = L.debit.where(is_wage, 0)
L["cash_cr"] = L.credit.where(is_cash, 0)
L["ap_any"] = (L.debit + L.credit).where(is_ap, 0)
L["rev_cr"] = L.credit.where(is_rev, 0)
L["cos_dr"] = L.debit.where(is_cos, 0)
E = L.groupby("entry").agg(date=("date", "first"), memo=("memo", "first"), doc=("doc", "first"), prep=("preparer", "first"),
                           appr=("approver", "first"), wage=("wage_dr", "sum"), cash_out=("cash_cr", "sum"), ap=("ap_any", "sum"),
                           rev=("rev_cr", "sum"), cos=("cos_dr", "sum")).reset_index()

staff = table(R / "company" / "staff-directory.csv"); S = pick(staff, FS["record_columns"])
sups = table(R / "company" / "supplier-list.csv"); SP = pick(sups, FS["record_columns"])
supplier_names = set(sups[SP["supplier"]])
empnos = set(staff[S["empno"]])
title_of_emp = staff.set_index(S["empno"])[S["title"]]
name_of_emp = staff.set_index(S["empno"])[S["name"]]
emp_of_name = staff.set_index(S["name"])[S["empno"]].to_dict()
E["emp"] = E.memo.str.findall(r"\b\d{5,8}\b").map(lambda xs: next((x for x in xs if x in empnos), None) if isinstance(xs, list) else None)
NAME = re.compile(r"\b((?:[A-Z][A-Za-z&'.-]+\s){1,5}[A-Z][A-Za-z&'.-]+)\b")


def counterparty(memo):
    if not isinstance(memo, str):
        return None
    hits = [h.strip() for h in NAME.findall(memo)]
    known = [h for h in hits if h in supplier_names]
    return known[0] if known else (max(hits, key=len) if hits else None)


plan, check, notes = [], [], []


def add(df, rule, why):
    for _, r in df.iterrows():
        plan.append((r["entry"], rule, why(r)))


# ---------------- payroll: F1c and F6 ----------------
pay = E[E.wage > 0].copy()
leaver = pay.memo.str.contains(X["leaver_pay_pattern"], na=False)
reg = pay[~leaver & pay.emp.notna()]
g = reg.groupby("emp").agg(n=("wage", "size"), u=("wage", lambda s: s.round(2).nunique()), first=("date", "min"),
                           entry=("entry", "min"), gross=("wage", "median")).reset_index()
g["title"] = g.emp.map(title_of_emp)
g["flat"] = (g.u == 1) & (g.n >= 3)
flat_share = g.groupby("title").flat.mean()
g["title_flat_share"] = g.title.map(flat_share)
g["peer"] = g.title.map(g.groupby("title").gross.median())
first_run = reg.date.min()
f1c = g[g.flat & (g.title_flat_share < 0.2) & (g.groupby("title").emp.transform("size") >= 5)
        & (g["first"] > first_run + pd.Timedelta(days=20))].copy()
f1c["name"] = f1c.emp.map(name_of_emp)
add(f1c, "F1c flat pay in a title where pay varies, first paid mid-period",
    lambda r: f"{r['name']}: {r.gross:,.2f} identical in all {r.n} payslips; only {r.title_flat_share:.0%} of {r.title}s have flat pay; first paid {r['first']:%Y-%m-%d}")
check.append(f"| payroll employees | {len(g):,} |")
check.append(f"| titles where flat pay is rare (< 20 %) | {(flat_share < 0.2).sum()} |")

fin = pay[leaver & pay.emp.notna()].groupby("emp").date.min()
later = reg[reg.emp.isin(fin.index)].copy()
later = later[later.date > later.emp.map(fin)]
f6 = later.sort_values("date").groupby("emp").agg(entry=("entry", "first"), n=("entry", "size")).reset_index()
f6["name"] = f6.emp.map(name_of_emp); f6["fin"] = f6.emp.map(fin)
add(f6, "F6 paid again after final pay", lambda r: f"{r['name']}: {r.n} payslips after the final-pay entry of {r.fin:%Y-%m-%d}")
check.append(f"| employees with a final-pay entry | {len(fin):,} |")

# ---------------- manual payments: F4c ----------------
human = E.prep.notna() & (E.prep.str.upper() != "SYSTEM")
mp = E[(E.cash_out > 0) & (E.ap == 0) & (E.wage == 0) & human].copy()
mp = mp[mp.emp.isna() | (mp.emp != mp.prep.map(emp_of_name))]  # not an expense claim (claimant's own number in the memo)
mp["cp"] = mp.memo.map(counterparty)
mp["self"] = mp.prep == mp.appr
base = mp.self.mean() if len(mp) else 0
k = mp.groupby(["cp", "prep"]).agg(n=("self", "size"), selfn=("self", "sum"), entry=("entry", "min")).reset_index()
k["payee_n"] = k.cp.map(mp.groupby("cp").size())
first_self = mp[mp.self].sort_values("date").groupby(["cp", "prep"]).entry.first()
k["entry"] = [first_self.get((c, p), e) for c, p, e in zip(k.cp, k.prep, k.entry)]
f4c = k[(k.selfn >= 3) & (k.selfn / k.payee_n >= 0.5)]
add(f4c, "F4c payee paid mostly by one person's self-approved manual payments",
    lambda r: f"{r.cp}: {r.selfn} of {r.payee_n} manual payments prepared AND approved by {r.prep} (base rate {base:.0%})")
check.append(f"| manual payments | {len(mp):,} (self-approved {base:.1%}) |")

# ---------------- sales: F7 ----------------
inv = E[(E.rev > 0) & E.emp.notna() & ~E.memo.str.contains(X["credit_note_pattern"], na=False)].copy()
ship = E[E.cos > 0].copy()
ref = {}
for d_, m_ in zip(ship.date, ship.memo.astype(str)):
    for t in re.findall(r"[A-Z0-9][A-Z0-9-]{3,}", m_):
        ref.setdefault(t, d_)
inv["ship"] = inv.doc.astype(str).map(ref)
inv["early"] = inv.ship.notna() & (inv.ship > inv.date)
inv["cross"] = inv.early & (inv.ship.dt.to_period("M") > inv.date.dt.to_period("M"))
rep = inv.groupby("emp").agg(n=("entry", "size"), early=("early", "sum"), cross=("cross", "sum")).reset_index()
rep = rep[rep.n >= 20]
rep["rate"] = rep.early / rep.n
med = rep.rate.median() if len(rep) else 0
f7 = rep[(rep.rate >= 3 * med) & (rep.cross >= 1)].copy()
f7["entry"] = f7.emp.map(inv[inv.cross].sort_values("date").groupby("emp").entry.first())
f7["name"] = f7.emp.map(name_of_emp)
add(f7, "F7 rep bills before shipment far more than peers",
    lambda r: f"{r['name']}: {r.early} of {r.n} invoices billed before shipment ({r.rate:.1%} vs median rep {med:.1%}), {r.cross} across a period end")
check.append(f"| sales invoices with a rep | {len(inv):,} (shipment found {inv.ship.notna().mean():.0%}) |")
check.append(f"| sales reps (>= 20 invoices) | {len(rep)} (median billed-before-shipment {med:.1%}) |")

# ---------------- sales: F8 credits right after a period end ----------------
# A rep's customers credited in the first weeks after a quarter end: revenue booked in the quarter (bonus) and reversed
# after it. Credit notes carry no rep, so each customer is mapped to the rep on most of its invoices.
cn = E[(E.memo.str.contains(X["credit_note_pattern"], na=False))].copy()
inv["cust"] = inv.memo.map(counterparty); cn["cust"] = cn.memo.map(counterparty)
rep_of_cust = inv.groupby("cust").emp.agg(lambda s: s.mode().iat[0])
cn["rep"] = cn.cust.map(rep_of_cust)
qe = cn.date.dt.to_period("Q").dt.start_time
cn["after"] = ((cn.date - qe).dt.days <= 20) & (cn.date > inv.date.min() + pd.Timedelta(days=31))
r8 = cn.groupby("rep").agg(n=("entry", "size"), after=("after", "sum")).reset_index()
med8 = r8.after.median() if len(r8) else 0
f8 = r8[(r8.after >= max(3, 3 * med8)) & (r8.after / r8.n >= 0.5)].copy()
last_q_inv = inv[inv.emp.isin(f8.rep)].sort_values("date").groupby("emp").entry.last()
cust8 = cn[cn.after].groupby("rep").cust.agg(lambda s: s.mode().iat[0])
first_after = cn[cn.after].groupby("rep").date.min()


def pick8(r):  # the rep's last invoice to that customer BEFORE the credits started (the booked-then-credited sale)
    c = inv[(inv.emp == r) & (inv.cust == cust8.get(r)) & (inv.date < first_after.get(r, pd.Timestamp.max))]
    return c.sort_values("date").entry.iloc[-1] if len(c) else last_q_inv.get(r)


f8["entry"] = [pick8(r) for r in f8.rep]
f8["name"] = f8.rep.map(name_of_emp)
add(f8, "F8 rep's customers credited right after period ends",
    lambda r: f"{r['name']}: {r.after} of {r.n} credit notes within 20 days after a quarter end (median rep {med8:.0f}), mostly {cust8.get(r.rep)}")
check.append(f"| credit notes mapped to a rep | {cn.rep.notna().sum():,} of {len(cn):,} |")

# ---------------- sales: F9 bonus paid on revenue reversed right after the period ----------------
# A payslip far above the employee's own median (>= 1.25x) is a variable payout. For a rep, compare it with the share of
# the bonus period's bookings that was credited within 45 days after the period ended. RULES 6.6 SA2 decides on documents.
regp = pay[~leaver & pay.emp.notna()].copy()
regp["own"] = regp.groupby("emp").wage.transform("median")
bonus = regp[regp.wage >= 1.25 * regp.own].copy()
bonus["q"] = bonus.date.dt.to_period("Q") - 1  # a payout rewards the period before it is paid
inv["q"] = inv.date.dt.to_period("Q")
cn["pq"] = cn.date.dt.to_period("Q") - 1
cn["after45"] = (cn.date - cn.date.dt.to_period("Q").dt.start_time).dt.days <= 45
booked = inv.groupby(["emp", "q"]).rev.sum()
rev_dr = L[is_rev].groupby("entry").debit.sum()
cn["amt"] = cn.entry.map(rev_dr).fillna(0)
credv = cn[cn.after45].groupby(["rep", "pq"]).amt.sum()
bonus = bonus[bonus.emp.isin(inv.emp)]
bonus["booked"] = [booked.get((e, q), 0) for e, q in zip(bonus.emp, bonus.q)]
bonus["credited"] = [credv.get((e, q), 0) for e, q in zip(bonus.emp, bonus.q)]
# SA2 also removes invoices billed in the period but shipped after it
late_ship = inv[inv.ship.notna() & (inv.ship.dt.to_period("Q") > inv.q)].groupby(["emp", "q"]).rev.sum()
bonus["late_shipped"] = [late_ship.get((e, q), 0) for e, q in zip(bonus.emp, bonus.q)]
bonus["share"] = (bonus.credited + bonus.late_shipped) / bonus.booked.where(bonus.booked > 0)
med9 = bonus.share.median() if len(bonus) else 0
f9 = bonus[(bonus.share >= 0.05) & (bonus.share >= 5 * max(med9, 0.001))].copy()
lastq = inv.sort_values("date").groupby(["emp", "q"]).entry.last()
f9["entry"] = [lastq.get((e, q)) for e, q in zip(f9.emp, f9.q)]
f9["name"] = f9.emp.map(name_of_emp)
f9 = f9[f9.entry.notna()]
add(f9, "F9 bonus paid on revenue credited right after the period",
    lambda r: f"{r['name']}: payout ~{r.wage - r.own:,.0f} for {r.q}; of {r.booked:,.0f} booked, {r.credited:,.0f} credited within 45 days after and {r.late_shipped:,.0f} shipped after the period ({r.share:.1%}; median {med9:.2%})")
check.append(f"| payslips with a variable payout (reps) | {len(bonus)} |")

# ---------------- reconciliation: F10 unscheduled payment to a scheduled counterparty ----------------
# Leases/rent schedules, insurance instalments, loan statements and tax filings name the entries they explain (RULES 6.8).
# A payment to the same landlord / insurer / lender / authority that no schedule lists is a lead.
CLEARING_KINDS = ("lease_agreement", "rent_schedule", "insurance_policy", "loan_agreement", "loan_statement", "tax_filings",
                  "board_resolution", "meeting_minutes", "capital_event", "covenant_certificate", "property_purchase_file", "property_title")
idx = pd.read_csv(R / "index.csv", dtype=str)


def rec_text(p):
    if p.suffix == ".pdf":
        import pymupdf
        return " ".join(pg.get_text() for pg in pymupdf.open(p))
    return re.sub(r"<[^>]+>", " ", p.read_text(encoding="utf-8", errors="ignore"))


sched_txt = " ".join(rec_text(R / f) for f, k in zip(idx.path, idx.kind) if k in CLEARING_KINDS and (R / f).exists())
ENTRY_RE = re.compile(r"\b[A-Z]{2,3}-\d{4}-\d{5,8}\b")
scheduled = set(ENTRY_RE.findall(sched_txt))
cash_pay = E[(E.cash_out > 0) & human].copy()
cash_pay["cp"] = cash_pay.memo.map(counterparty)
sched_cps = set(cash_pay[cash_pay.entry.isin(scheduled)].cp.dropna())
f10 = cash_pay[cash_pay.cp.isin(sched_cps) & ~cash_pay.entry.isin(scheduled)].sort_values("date").drop_duplicates("cp")
add(f10, "F10 payment to a scheduled counterparty that no schedule lists",
    lambda r: f"{r.cp}: {r.cash_out:,.2f} on {r.date:%Y-%m-%d} is not in the lease / insurance / loan / tax schedules")
check.append(f"| entries named in schedules | {len(scheduled)} (counterparties {len(sched_cps)}) |")

# ---------------- expenses: F5b wider screen for receipted claims just under the second-approval line ----------------
# F5 takes the top 3 claimants. F5b takes every claimant with >= 10 such claims whose share of them is >= 4x the
# company's base share (the line itself is read from the policy, as in F5).
pol_dir = R / "policy"
pol = " ".join(re.sub(r"<[^>]+>", " ", p_.read_text(encoding="utf-8", errors="ignore")) for p_ in pol_dir.glob("*.html")) if pol_dir.exists() else ""
mline = re.search(FS["second_approval_pattern"], pol)
second_line = float(mline.group(1).replace(",", "")) if mline else None
claims = E[(E.cash_out > 0) & E.emp.notna() & (E.emp == E.prep.map(emp_of_name))].copy()
if second_line and len(claims):
    claims["near"] = (claims.cash_out >= 0.9 * second_line) & (claims.cash_out < second_line) & (claims.cash_out != claims.cash_out.round(0))
    base5 = claims.near.mean()
    c5 = claims.groupby("emp").agg(n=("near", "size"), near=("near", "sum")).reset_index()
    c5["share"] = c5.near / c5.n
    c5["entry"] = c5.emp.map(claims[claims.near].sort_values("date").groupby("emp").entry.first())
    f5b = c5[(c5.near >= 10) & (c5.share >= 4 * base5)].copy()
    f5b["name"] = f5b.emp.map(name_of_emp)
    add(f5b, "F5b many receipted claims just under the second-approval line",
        lambda r: f"{r['name']}: {r.near} of {r.n} claims within 10% under {second_line:,.0f} ({r.share:.0%} vs company {base5:.1%})")
    check.append(f"| claims (second-approval line {second_line:,.0f}) | {len(claims):,}, near the line {base5:.1%} |")
else:
    notes.append("F5b skipped: no claims or no second-approval line found")

# ---------------- purchases: F2b invoice re-entered under an altered number ----------------
# Same supplier and same amount as an earlier invoice whose number is the base of this one (prefix "A-", suffix "-1",
# "/2", trailing letter). Reversals and keying-error corrections are excluded. One request per supplier: the latest
# re-entered invoice, whose bundle shows where its payment went (DIV1 / DIV2).
apinv = E[(E.ap > 0) & (E.cash_out == 0) & ~E.memo.str.contains(X["reversal_pattern"], na=False)].copy()
apinv["cp"] = apinv.memo.map(counterparty)
apinv["ref"] = apinv.doc.astype(str)
apinv["base"] = apinv.ref.str.replace(X["reissue_ref_pattern"], "", regex=True)
apinv["amt"] = apinv.entry.map(L[is_ap].groupby("entry").credit.sum())
orig = apinv[apinv.ref == apinv.base].set_index(["cp", "base"]).amt
alt = apinv[apinv.ref != apinv.base].copy()
alt["orig_amt"] = [orig.get((c, b)) if (c, b) in orig.index else None for c, b in zip(alt.cp, alt.base)]
alt["orig_amt"] = pd.to_numeric(alt.orig_amt.map(lambda v: v.iloc[0] if isinstance(v, pd.Series) else v), errors="coerce")
dup = alt[(alt.orig_amt - alt.amt).abs() < 0.01]
have = {p_.stem for p_ in (D / "pbc").glob("*.json")} if (D / "pbc").exists() else set()
f2b = dup.sort_values("date").groupby("cp").agg(entry=("entry", "last"), n=("entry", "size"),
                                                 cached=("entry", lambda s: next((e for e in s if e in have), None))).reset_index()
f2b = f2b[f2b.n >= 2]  # a pattern, not a one-off (as F2)
f2b["entry"] = f2b.cached.fillna(f2b.entry)  # reuse a bundle already received for that supplier: 0 units
add(f2b, "F2b invoice re-entered under an altered number, same amount",
    lambda r: f"{r.cp}: {r.n} invoice(s) re-entered under an altered number for the amount of an earlier invoice")
check.append(f"| supplier invoices re-entered under an altered number | {len(dup)} ({f2b.cp.nunique()} suppliers) |")

# ---------------- expenses: F13 same amount to the cent on two claims of one person (team rule E6) ----------------
# A receipted amount (with cents, at or above the policy's receipt line when it is stated) claimed twice by the same person.
# Both claims are requested: the receipts' numbers show whether one receipt was claimed twice (E6 RED) or two genuine bills.
rline = re.search(r"(?i)receipt required from\s*(?:[A-Z]{3})?\s*([\d,]+(?:\.\d+)?)", pol) if 'pol' in dir() else None
rl = float(rline.group(1).replace(",", "")) if rline else 0
if len(claims):
    cc = claims[(claims.cash_out != claims.cash_out.round(0)) & (claims.cash_out >= rl)].copy()
    dupc = cc[cc.duplicated(["emp", "cash_out"], keep=False)].sort_values("date")
    f13 = dupc.groupby(["emp", "cash_out"]).entry.apply(list).reset_index()
    for _, r in f13.iterrows():
        for e in r.entry[:2]:
            plan.append((e, "F13 same receipted amount claimed twice by one person",
                         f"{name_of_emp.get(r.emp, r.emp)}: {r.cash_out:,.2f} claimed on {len(r.entry)} claims ({', '.join(r.entry[:3])})"))
    check.append(f"| receipted claim amounts repeated to the cent by one person | {len(f13)} |")

# ---------------- stock counts: F11 large count gains ----------------
# A count that raises stock (profit up) by >= 5x the median absolute count adjustment. Each count is its own lead: the count
# sheet, change history and correspondence show who supplied which figures (K1 / K3 decide).
is_inv = acc.str.contains(X["inventory_account"])
cnt = L[L.memo.str.contains(X["stock_count_pattern"], na=False) & is_inv].groupby("entry").agg(
    gain=("debit", "sum"), loss=("credit", "sum"), date=("date", "first"), memo=("memo", "first")).reset_index()
if len(cnt):
    cnt["abs"] = (cnt.gain - cnt.loss).abs()
    medc = cnt["abs"].median()
    f11 = cnt[(cnt.gain - cnt.loss) >= 5 * max(medc, 1)]
    add(f11, "F11 stock count gain far above the usual adjustment",
        lambda r: f"{r.memo}: stock raised by {r.gain - r.loss:,.0f} (median adjustment {medc:,.0f})")
    check.append(f"| stock count adjustments | {len(cnt)} (median size {medc:,.0f}) |")

# ---------------- capitalisation: F12 services moved into property and equipment, by approver ----------------
# The capex policy expenses services. Approvers whose services transfers into fixed assets are repeated (>= 3) and large
# (>= 2x the median approver total) get one request: their largest transfer (voucher shows route, capital request, asset
# numbers; their bonus plan shows whether it decided the target: CAP1 / C3).
is_fa = acc.str.contains(X["fixed_asset_account"])
capx = L[is_fa & L.memo.str.lower().str.contains(W_cap := "to property and equipment", na=False)
         & L.memo.str.contains(r"(?i)contractor|professional|maintenance|freight|software", na=False)].copy()
if len(capx):
    capx["amt"] = capx.debit
    ca = capx.groupby("approver").agg(n=("entry", "nunique"), tot=("amt", "sum")).reset_index()
    medca = ca.tot.median()
    big = ca[(ca.n >= 3) & (ca.tot >= 2 * medca)]
    top = capx.sort_values("amt", ascending=False).drop_duplicates("approver").set_index("approver").entry
    f12 = big.assign(entry=big.approver.map(top))
    add(f12, "F12 services moved into property and equipment, repeated by one approver",
        lambda r: f"{r.approver}: approved {r.n} transfers of services into fixed assets, {r.tot:,.0f} (median approver {medca:,.0f})")
    check.append(f"| services transfers into fixed assets | {capx.entry.nunique()} by {len(ca)} approvers |")

P = pd.DataFrame(plan, columns=["entry", "rule", "why"]).drop_duplicates("entry")
P.to_csv(OUT / "request_plan_ext.csv", index=False)
for r_ in ("F1c", "F2b", "F4c", "F5b", "F6", "F7", "F8", "F9", "F10", "F11", "F12", "F13"):
    check.append(f"| leads from {r_} | {(P.rule.str.startswith(r_ + ' ')).sum()} |")
zero = [n for n, v in (("payroll", len(g)), ("manual payments", len(mp)), ("sales invoices with a rep", len(inv))) if v == 0]
if zero:
    notes.append(f"SELF-CHECK: nothing found for {zero}: wording in field_aliases.json 'free_screens_ext' may need the client's terms")
md = ["| Self-check (ext) | Count |", "| --- | --- |"] + check
(OUT / "free_rules_ext.md").write_text("\n".join(md + [""] + notes + ["", P.to_markdown(index=False)]), encoding="utf-8")
print("\n".join(md)); print("\n".join(notes)); print(P.to_string(index=False, max_colwidth=140)); print(f"{len(P)} entries to request")
