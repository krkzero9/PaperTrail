"""Free assessment (0 PBC units): F-rule leads -> G-rule clearing -> candidate people -> request list. RULES.md sections 2-4.

Usage: python analysis/free_screens.py <ds>  then  python analysis/free_assessment.py <ds>
Writes analysis/out/<ds>/free_assessment.md and request_list.csv. Uses only the ledger and the records.
"""
import io
import re
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from docreader import CFG, record_table  # all wording comes from scripts/field_aliases.json

ds = sys.argv[1]
ROOT = Path(__file__).resolve().parents[1]
D, R = ROOT / "data" / ds, ROOT / "data" / ds / "records"
OUT = ROOT / "analysis" / "out" / ds


def table(p):
    return pd.DataFrame(record_table(p))  # headers renamed to internal names via field_aliases.json


def text(p):
    if p.suffix == ".pdf":
        import pymupdf
        return " ".join(pg.get_text() for pg in pymupdf.open(p))
    t = p.read_text(encoding="utf-8", errors="ignore")
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", re.sub(r"(?s)<(style|script|head).*?</\1>", " ", t)))


plan = pd.read_csv(OUT / "request_plan.csv")
staff = table(R / "company" / "staff-directory.csv")
am = table(R / "authority_matrix" / "all.csv")
ar = table(R / "access_rights" / "all.csv")
dis = table(R / "disclosures" / "all.csv")
dl = table(R / "delegations" / "all.csv")
CLEARING_KINDS = ("board_resolution", "meeting_minutes", "lease_agreement", "rent_schedule", "insurance_policy", "loan_agreement",
                  "loan_statement", "tax_filings", "property_purchase_file", "property_title", "capital_event", "covenant_certificate")
idx = pd.read_csv(R / "index.csv", dtype=str)
corpus = " ".join(text(R / f) for f, k in zip(idx.path, idx.kind) if k in CLEARING_KINDS and (R / f).exists())
L = pd.read_csv(D / "ledger.csv", dtype=str)
low = {c.lower().strip(): c for c in L.columns}
col = {k: next((low[a] for a in v if a in low), None) for k, v in CFG["ledger_columns"].items()}
L = L.rename(columns={v: k for k, v in col.items() if v})
for k in col:
    if k not in L:
        L[k] = None
ent = "entry"
E = L.groupby(ent).agg(memo=("memo", "first"), date=("date", "first"), prep=("preparer", "first"), prep_id=("preparer_id", "first"),
                       appr_id=("approver_id", "first")).reset_index()
E["date"] = pd.to_datetime(E.date, format="mixed")

role_of_title = dict(zip(am.Title, am.Role))
staff["role"] = staff.Title.map(role_of_title)
RIGHTS = {"F1": ["create employee record", "edit payroll bank details"],
          "F2": ["file supplier bank notice", "maintain supplier master"],
          "F3": ["accept goods and services", "request supplier onboarding"],
          "F4": ["post manual journals", "set journal approval outside workflow"],
          "F5": ["submit expense claims"]}


def candidates(rule):
    roles = set(ar[ar.Right.isin(RIGHTS[rule])].Role)
    people = staff[staff.role.isin(roles)]
    return len(people), ", ".join(sorted(people.Title.unique()))


def name_of(r):  # counterparty or person the lead is about, from the rule's own explanation
    return r.why.split(":")[0].strip()


rows = []
for _, r in plan.iterrows():
    rule = r.rule.split()[0]
    who = name_of(r)
    clears = []
    if rule in ("F2", "F3", "F4"):
        hit = dis[(dis.Supplier == who) | dis.Nature.str.contains(re.escape(who), na=False)]
        if len(hit):
            clears.append(f"G1 declared by {hit.Employee.iloc[0]}")
        if who in corpus:
            clears.append("G3/G4 named in company records (board / lease / insurance / loan / tax)")
    if rule == "F4":
        pays = E[E.memo.str.contains(re.escape(who), na=False)]
        dl["to_pid"] = dl.To.str.extract(r"(p-\d+)")[0]
        covered = 0
        for _, p in pays.iterrows():
            w = dl[dl.to_pid == p.prep_id]
            covered += any(pd.Timestamp(a) <= p.date <= pd.Timestamp(b) for a, b in zip(w["Valid from"], w["Valid to"]))
        if covered == len(pays) and len(pays):
            clears.append(f"G2 all {len(pays)} payments inside the preparer's delegation windows")
        else:
            clears.append(f"G2 not cleared: {len(pays) - covered} of {len(pays)} payments outside any delegation window")
    n, titles = candidates(rule)
    ledger_named = ""
    if rule == "F4":
        ledger_named = E.loc[E[ent] == r.entry, "prep"].iloc[0]
    if rule == "F5":
        ledger_named = who
    cleared = any(c.startswith(("G1", "G2 all", "G3")) for c in clears)
    rows.append({"Lead entry": r.entry, "Rule": r.rule, "What the free data shows": r.why,
                 "Free clearing": "; ".join(clears) or "no G-rule applies",
                 "Candidates (who could)": f"{n} people: {titles}", "Named on the ledger": ledger_named or "-",
                 "Recommendation": "cleared for free" if cleared else "request this entry (1 unit)"})

A = pd.DataFrame(rows)
A.to_csv(OUT / "request_list.csv", index=False)
req = A[A.Recommendation.str.startswith("request")]
lines = [f"# Free assessment: {ds}", "", f"Leads from F-rules: {len(A)} · cleared for free: {len(A) - len(req)} · "
         f"to request: **{len(req)} units**", "", A.to_markdown(index=False)]
(OUT / "free_assessment.md").write_text("\n".join(lines), encoding="utf-8")
print(A.Recommendation.value_counts().to_string())
print(f"to request: {len(req)}")
