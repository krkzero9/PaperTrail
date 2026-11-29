"""Free ledger x records rules (0 PBC units), company-agnostic. Implements RULES.md section F.

Usage: python analysis/free_screens.py <dataset>
Writes analysis/out/<ds>/request_plan.csv (entry, rule, why) and analysis/out/<ds>/free_rules.md (self-check + leads).

Nothing here depends on one client's wording:
  - columns are found by alias (FIELD_ALIASES), case-insensitive;
  - entry kinds come from the ACCOUNTS an entry touches (payables / wages / cash), not from journal names;
  - counterparties are proper-noun names in the memo, matched to the supplier list when possible;
  - employees are found by matching any number in the memo to the staff directory;
  - thresholds come from the client's policies, authority matrix and peer baselines.
A self-check prints how many entries each kind and rule found; a zero means "adapt", not "clean".
"""
import io
import json
import re
import sys
from pathlib import Path

import pandas as pd

ds = sys.argv[1]
ROOT = Path(__file__).resolve().parents[1]
D = ROOT / "data" / ds
OUT = ROOT / "analysis" / "out" / ds
OUT.mkdir(parents=True, exist_ok=True)

_CFG = json.loads((ROOT / "scripts" / "field_aliases.json").read_text(encoding="utf-8"))["free_screens"]
FIELD_ALIASES = _CFG["ledger_columns"]      # all wording lives in scripts/field_aliases.json
REC_ALIASES = _CFG["record_columns"]
ACCT = _CFG["account_keywords"]
AP_EXCLUDE = _CFG["payables_exclude"]


def pick(df, aliases):
    cols = {c.lower().strip(): c for c in df.columns}
    out = {}
    for k, names in aliases.items():
        out[k] = next((cols[n] for n in names if n in cols), None)
    return out


def table(path):
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    i = next((k for k, l in enumerate(lines) if not l.strip()), -1) + 1
    return pd.read_csv(io.StringIO("\n".join(lines[i:])), dtype=str)


def html_text(p):
    t = re.sub(r"(?s)<(style|script|head).*?</\1>", " ", p.read_text(encoding="utf-8", errors="ignore"))
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", t))


# ---------------- load ----------------
raw = pd.read_csv(D / "ledger.csv", dtype=str)
F = pick(raw, FIELD_ALIASES)
missing = [k for k in ("entry", "date", "memo", "account", "debit", "credit") if not F[k]]
if missing:
    sys.exit(f"SELF-CHECK FAILED: ledger columns not found for {missing}; add the client's header to FIELD_ALIASES")
L = pd.DataFrame({k: raw[c] for k, c in F.items() if c})
for c in ("debit", "credit"):
    L[c] = pd.to_numeric(L[c], errors="coerce").fillna(0)
L["date"] = pd.to_datetime(L["date"], format="mixed", errors="coerce")
for c in ("preparer", "approver", "preparer_id", "approver_id", "doc"):
    if c not in L:
        L[c] = None
acc = L.account.str.lower()
L["is_ap"] = acc.str.contains(ACCT["payable"]) & ~acc.str.contains(AP_EXCLUDE)
L["is_wage"] = acc.str.contains(ACCT["wages"]) & ~acc.str.contains("payable|withhold|tax")
L["is_cash"] = acc.str.contains(ACCT["cash"])

R = D / "records"
staff = table(R / "company" / "staff-directory.csv"); S = pick(staff, REC_ALIASES)
sups = table(R / "company" / "supplier-list.csv"); SP = pick(sups, REC_ALIASES)
am = table(R / "authority_matrix" / "all.csv"); AM = pick(am, REC_ALIASES)
supplier_names = set(sups[SP["supplier"]])
staff_by_empno = staff.set_index(S["empno"])
title_of = staff.set_index(S["pid"])[S["title"]]
lim = am.set_index(am.columns[1])[AM["limit"]].str.replace(",", "").replace({w: "1e18" for w in _CFG["unlimited_words"]})
limit_of_title = pd.to_numeric(lim, errors="coerce")
# everything the company's own records mention (leases, insurance, loans, board papers, tax filings, policies ...)
CLEARING_KINDS = ("board_resolution", "meeting_minutes", "lease_agreement", "rent_schedule", "insurance_policy", "loan_agreement",
                  "loan_statement", "tax_filings", "property_purchase_file", "property_title", "capital_event", "covenant_certificate")
def any_text(p):
    if p.suffix == ".pdf":
        import pymupdf
        return " ".join(pg.get_text() for pg in pymupdf.open(p))
    return html_text(p) if p.suffix == ".html" else p.read_text(encoding="utf-8", errors="ignore")


idx = pd.read_csv(R / "index.csv", dtype=str)  # only records that can explain a payment (RULES.md G3/G4)
record_corpus = " ".join(any_text(R / f) for f, k in zip(idx.path, idx.kind) if k in CLEARING_KINDS and (R / f).exists())
# expense policy: second-approval line (falls back to None if the policy wording differs: reported by the self-check)
pol = " ".join(html_text(p) for p in (R / "policy").glob("*.html")) if (R / "policy").exists() else ""
m = re.search(_CFG["second_approval_pattern"], pol)
second_line = float(m.group(1).replace(",", "")) if m else None

# ---------------- per entry ----------------
E = L.groupby("entry").agg(date=("date", "first"), memo=("memo", "first"), doc=("doc", "first"), prep=("preparer", "first"),
                           appr=("approver", "first"), prep_id=("preparer_id", "first"), appr_id=("approver_id", "first"),
                           ap_cr=("credit", lambda s: s[L.loc[s.index, "is_ap"]].sum()),
                           ap_dr=("debit", lambda s: s[L.loc[s.index, "is_ap"]].sum()),
                           wage=("debit", lambda s: s[L.loc[s.index, "is_wage"]].sum()),
                           cash_out=("credit", lambda s: s[L.loc[s.index, "is_cash"]].sum())).reset_index()
NAME = re.compile(r"\b((?:[A-Z][A-Za-z&'.-]+\s){1,5}[A-Z][A-Za-z&'.-]+)\b")
company = staff_by_empno.index  # employee numbers


def counterparty(memo):
    if not isinstance(memo, str):
        return None
    hits = [h.strip() for h in NAME.findall(memo)]
    known = [h for h in hits if h in supplier_names]
    return known[0] if known else (max(hits, key=len) if hits else None)


E["cp"] = E.memo.map(counterparty)
E["emp"] = E.memo.str.findall(r"\b\d{5,8}\b").map(lambda xs: next((x for x in xs if x in company), None) if isinstance(xs, list) else None)
human = E.prep.notna() & (E.prep.str.upper() != "SYSTEM")
E["kind"] = "other"
E.loc[E.wage > 0, "kind"] = "payroll"
E.loc[(E.ap_cr > 0) & (E.cash_out == 0), "kind"] = "ap_invoice"
E.loc[(E.ap_dr > 0) & (E.cash_out > 0), "kind"] = "ap_payment"
prep_emp = E.prep.map(staff.set_index(S["name"])[S["empno"]].to_dict())
E.loc[(E.kind == "other") & (E.cash_out > 0) & human & (E.emp == prep_emp), "kind"] = "claim"
E.loc[(E.kind == "other") & (E.cash_out > 0) & human & E.cp.notna(), "kind"] = "manual_payment"
E["amt"] = E[["ap_cr", "wage", "cash_out"]].max(axis=1)

plan, notes = [], []
def add(df, rule, why):
    for _, r in df.iterrows():
        plan.append((r["entry"], rule, why(r)))

# F1 payroll pay far above the peer group (same title, >= 5 people)
p = E[E.kind == "payroll"].merge(staff[[S["empno"], S["name"], S["title"]]], left_on="emp", right_on=S["empno"])
g = p.groupby(["emp", S["name"], S["title"]]).agg(gross=("wage", "median"), first=("entry", "min"), n=("entry", "size"),
                                                   varies=("wage", "nunique")).reset_index()
peer = g.groupby(S["title"]).gross.agg(["median", "size"])
g = g.join(peer, on=S["title"])
f1 = g[(g["size"] >= 5) & (g.gross >= 1.3 * g["median"])].rename(columns={"first": "entry"})
add(f1, "F1 pay far above peer group", lambda r: f"{r[S['name']]}: {r.gross:,.0f} vs {r['median']:,.0f} median for {r[S['title']]}"
    f"{' (same pay every month)' if r.varies == 1 else ''}")

# AP invoice <-> payment by invoice reference appearing in the payment memo
inv = E[E.kind == "ap_invoice"].copy()
pay = E[E.kind == "ap_payment"].copy()
refs = {}
for _, r in pay.iterrows():
    for tok in re.findall(r"[A-Z0-9][A-Z0-9-]{3,}", str(r.memo)):
        refs.setdefault((r.cp, tok), r.date)
inv["paid_on"] = [refs.get((c, d)) for c, d in zip(inv.cp, inv.doc.astype(str))]
inv["lag"] = (pd.to_datetime(inv.paid_on) - inv.date).dt.days
inv["adjust"] = inv.memo.str.contains(r"(?i)\bvoid|correction|reversal", na=False)

# F2 same counterparty + same amount invoiced twice under different references, both paid -> later invoice
d = inv[~inv.adjust & (inv.amt > 0)].sort_values("date")
grp = d.groupby(["cp", "amt"])
f2 = grp.filter(lambda x: 2 <= len(x) <= 3 and x.doc.nunique() == len(x) and x.paid_on.notna().sum() >= 2)
rep = f2.groupby("cp").amt.nunique()  # a pattern, not a one-off: the same counterparty billed twice repeatedly
f2 = f2[f2.cp.isin(rep[rep >= 3].index)].groupby("cp").tail(1).drop_duplicates("cp")
add(f2, "F2 same amount invoiced twice, both paid", lambda r: f"{r.cp}: {r.amt:,.2f} billed again under a new reference")

# F3 invoice below the observed auto-approval line that still needed a manual approver AND paid far faster than usual
auto = inv[inv.appr.isna() & ~inv.adjust].amt.max()
inv["med_lag"] = inv.groupby("cp").lag.transform("median")
# "approval where none is needed" only holds where an approver below the auto line is the EXCEPTION for that supplier
# category (e.g. goods under three-way match). Where the client approves (nearly) every invoice of a category, an approver
# is the norm there and F3 does not apply. Rates come from the client's own invoices; no category list -> rule as before.
appr_rate = {}
if SP.get("category"):
    cat_of = sups.drop_duplicates(SP["supplier"]).set_index(SP["supplier"])[SP["category"]]
    inv["cat"] = inv.cp.map(cat_of)
    below = inv[(inv.amt < auto) & ~inv.adjust]
    appr_rate = below.groupby("cat").appr.apply(lambda s: s.notna().mean()).to_dict()
    inv["appr_exception"] = inv.cat.map(appr_rate).fillna(0) < 0.5  # unknown category: keep the lead
else:
    inv["appr_exception"] = True
f3 = inv[inv.appr.notna() & inv.appr_exception & (inv.amt < auto) & ~inv.adjust & (inv.lag <= 0.3 * inv.med_lag) & (inv.med_lag >= 10)]
rep3 = f3.groupby("cp").size()  # repeated early payment of manually approved invoices
f3 = f3[f3.cp.isin(rep3[rep3 >= 2].index)].sort_values("lag").drop_duplicates("cp")
add(f3, "F3 manual approval below auto line + paid early", lambda r: f"{r.cp}: paid in {r.lag:.0f} days vs usual {r.med_lag:.0f}")

# F4 recurring manual payments to a payee the company's records never mention, by one preparer who may not approve them
mp = E[E.kind == "manual_payment"].copy()
mp = mp[~mp.cp.isin(supplier_names) & ~mp.cp.isin(set(staff[S["name"]]))]
mp["known"] = mp.cp.map(lambda c: c in record_corpus)
mp["prep_limit"] = mp.prep_id.map(title_of).map(limit_of_title)
gp = mp.groupby("cp").agg(n=("entry", "size"), preps=("prep", "nunique"), entry=("entry", "min"), prep=("prep", "first"),
                          known=("known", "first"), limit=("prep_limit", "first"), mx=("amt", "max")).reset_index()
f4 = gp[(gp.n >= 2) & (gp.preps == 1) & ~gp.known & (gp.limit.fillna(0) == 0)]  # preparer holds no approval authority at all
f4b = gp[(gp.n >= 2) & (gp.preps == 1) & ~gp.known & (gp.limit.fillna(0) > 0) & (gp.limit < gp.mx)]
pd.DataFrame(f4b).to_csv(OUT / "reserve_F4b.csv", index=False)  # second-priority leads, requested only if budget allows
add(f4, "F4 off-record payee, single preparer with no approval authority", lambda r: f"{r.cp}: {r.n} payments, all by {r.prep} (limit {r.limit:,.0f})")

# F5 receipted claims just under the policy's second-approval line, top claimants vs peers
if second_line:
    c = E[E.kind == "claim"].copy()
    c["near"] = (c.amt >= 0.9 * second_line) & (c.amt < second_line) & (c.amt != c.amt.round(0))
    top = c[c.near].groupby("prep").size().sort_values(ascending=False)
    top = top[top >= max(3, top.median())].head(3)
    f5 = c[c.near & c.prep.isin(top.index)].sort_values("date").groupby("prep").head(1)
    add(f5, "F5 receipted claims just under second approval", lambda r: f"{r.prep}: {int(top[r.prep])} receipted claims within 10% under {second_line:,.0f}")
else:
    notes.append("F5 skipped: second-approval line not found in the policies (adapt the policy regex)")

P = pd.DataFrame(plan, columns=["entry", "rule", "why"]).drop_duplicates("entry")
P.to_csv(OUT / "request_plan.csv", index=False)
kinds = E.kind.value_counts()
check = ["| Self-check | Count |", "| --- | --- |"] + [f"| entries of kind {k} | {v:,} |" for k, v in kinds.items()]
check += [f"| auto-approval line (observed) | {auto:,.2f} |", f"| second-approval line (policy) | {second_line} |"]
check += [f"| F3 approver share below auto line, category {k} | {v:.1%}{' (F3 not applied: approval is the norm)' if v >= 0.5 else ''} |"
          for k, v in sorted(appr_rate.items())] or ["| F3 supplier categories | none found: F3 applied to all suppliers |"]
check += [f"| leads from {r} | {(P.rule == r).sum()} |" for r in sorted(set(P.rule))]
zero = [k for k in ("payroll", "ap_invoice", "ap_payment", "claim", "manual_payment") if kinds.get(k, 0) == 0]
if zero:
    notes.append(f"SELF-CHECK: no entries of kind {zero}: account keywords or memo matching need adapting for this client")
(OUT / "free_rules.md").write_text("\n".join(check + [""] + notes + ["", P.to_markdown(index=False)]), encoding="utf-8")
print("\n".join(check)); print("\n".join(notes)); print(f"{len(P)} entries to request")
