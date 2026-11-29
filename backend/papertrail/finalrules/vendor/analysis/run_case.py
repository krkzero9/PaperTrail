"""PaperTrail end to end for ANY dataset: ledger + records in, request plan, document findings, accusation drafts and a
status per transaction out. Company-agnostic: every rule script reads the client's wording from scripts/field_aliases.json.

Usage:
  python analysis/run_case.py <dataset>                       # dry run: free stage + what is already cached (0 units)
  python analysis/run_case.py <dataset> --spend --max-units N # also request round-1 / round-2 entries, at most N units
  python analysis/run_case.py <dataset> --skip-free           # reuse the free-stage outputs already written

Data layout: data/<ds>/ledger.csv and data/<ds>/records/ (with index.csv). Nothing is ever ACCUSED by this script: it writes
drafts to analysis/out/<ds>/accusations/ that a person reviews and files with scripts/accuse.py.

Stages (RULES.md):
  1 free rules    analysis/free_screens.py (F1-F5) -> free_assessment.py (G clearing) -> free_screens_ext.py (F1c, F4c, F6-F8)
  2 round 1       one entry per surviving lead (never an entry already in the PBC cache)
  3 doc rules     scripts/rules.py + scripts/rules_ext.py
  4 round 2       first payslip of each employee whose OWN ACT is documented (created / keyed / requested-received /
                  recorded approval / requested a diverted order) and who has no money-trail finding yet
  5 doc rules again, then accusation-ready = >= 1 money-trail RED (+10) for that person, no GREEN on the same entries
  6 outputs       request plan, findings, accusation drafts, transaction status (fraud / suspect / cleared / no flag)
"""
import json, re, subprocess, sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
ds = sys.argv[1]
SPEND = "--spend" in sys.argv
MAX = int(sys.argv[sys.argv.index("--max-units") + 1]) if "--max-units" in sys.argv else 0
D, OUT = ROOT / "data" / ds, ROOT / "analysis" / "out" / ds
OUT.mkdir(parents=True, exist_ok=True)
PY = [sys.executable, "-P"]
log = []

# rule codes (logic, not client wording): which findings are a money trail, which are a person's own act
MONEY = {"PAY1", "PAY2", "WIR1", "WIR5", "SUP1", "SUP2", "SUP3", "SUP7", "EXP2", "E1", "OWN1", "SA2", "DIV2", "K1", "CAP1", "E6", "E1x"}
REPEAT_ACROSS_ENTRIES = {"EXP2", "E1", "E1x"}  # expense overclaims count only when repeated across >= 2 claims (RULES E1)
ACT = {"PAY3", "AP2", "AP3", "WIR2", "DIV1", "SUP7", "SA1", "K1a", "CAP1a"}
GREEN_LINK = {"PAY5", "OWN1g", "SA2g", "WIR3", "W3", "S4", "S5", "A2", "E4", "E5", "K3", "C3"}


def run(args, name):
    r = subprocess.run(PY + args, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")
    (OUT / f"{name}.log").write_text(r.stdout + r.stderr, encoding="utf-8")
    log.append(f"{name}: exit {r.returncode}")
    return r


def cached():
    return {p.stem for p in (D / "pbc").glob("*.json")} if (D / "pbc").exists() else set()


def request(entries, label):
    todo = [e for e in dict.fromkeys(entries) if e not in cached()]
    global MAX
    if not todo:
        log.append(f"{label}: nothing new to request"); return []
    if not SPEND:
        log.append(f"{label}: {len(todo)} entries would cost {len(todo)} units (dry run, not requested)"); return todo
    take = todo[:MAX]
    if take:
        sys.path.insert(0, str(ROOT / "scripts"))
        import pbc
        pbc.fetch(ds, take)
        MAX -= len(take)
    log.append(f"{label}: requested {len(take)} of {len(todo)} (budget left {MAX})")
    return todo[len(take):]


def parse_rules(text):
    """rules.py layout: '=== Name [Title]  RED..' then '  LEVEL CODE rule | key | detail | docs a,b'."""
    out, who = [], None
    for l in text.splitlines():
        if l.startswith("=== "):
            who = re.sub(r"\s*\[.*$", "", l[4:]).strip(); continue
        m = re.match(r"\s+(RED|AMBER|GREEN)\s+(\S+)\s+(.*)", l)
        if m and who:
            parts = [p.strip() for p in m.group(3).split("|")]
            out.append({"person": who, "level": m.group(1), "code": m.group(2), "rule": parts[0],
                        "entries": re.findall(r"[A-Z]{2}-\d{4}-\d{7}", m.group(3)), "detail": " | ".join(parts[1:-1]),
                        "docs": re.findall(r"doc-[0-9a-f]+", m.group(3))})
    return out


def doc_stage(tag):
    r1 = run(["scripts/rules.py", ds], f"rules_{tag}")
    r2 = run(["scripts/rules_ext.py", ds], f"rules_ext_{tag}")
    f = parse_rules(r1.stdout)
    ext = OUT / "doc_findings_ext.json"
    f += json.loads(ext.read_text(encoding="utf-8")) if ext.exists() else []
    if "SELF-CHECK FAILED" in r1.stdout:
        log.append("rules.py SELF-CHECK FAILED: add the client's wording to field_aliases.json before trusting silence")
    return pd.DataFrame(f)


# ---------------- 1 free stage ----------------
if "--skip-free" not in sys.argv:
    run(["analysis/free_screens.py", ds], "free_screens")
    run(["analysis/free_assessment.py", ds], "free_assessment")
    run(["analysis/free_screens_ext.py", ds], "free_screens_ext")
leads = []
if (OUT / "request_list.csv").exists():
    A = pd.read_csv(OUT / "request_list.csv")
    leads += [(e, r, "cleared free" if not str(k).startswith("request") else "lead") for e, r, k in zip(A["Lead entry"], A.Rule, A.Recommendation)]
if (OUT / "request_plan_ext.csv").exists():
    X = pd.read_csv(OUT / "request_plan_ext.csv")
    leads += [(e, r, "lead") for e, r in zip(X.entry, X.rule)]
L = pd.DataFrame(leads, columns=["entry", "rule", "free_status"]).drop_duplicates("entry")
L.to_csv(OUT / "case_leads.csv", index=False)

# ---------------- 2 round 1 ----------------
left1 = request(L[L.free_status == "lead"].entry.tolist(), "round 1")

# ---------------- 3 + 4 doc rules, round 2 ----------------
F = doc_stage("r1")
ledger = pd.read_csv(D / "ledger.csv", dtype=str)
cols = {c.lower(): c for c in ledger.columns}
ent_c, memo_c, acc_c = cols.get("entry number", ledger.columns[0]), cols.get("memo"), cols.get("account")
wages = ledger[ledger[acc_c].str.contains(json.loads((ROOT / "scripts/field_aliases.json").read_text(encoding="utf-8"))
                                          ["free_screens"]["account_keywords"]["wages"], case=False, na=False)]
staff_txt = (D / "records/company/staff-directory.csv").read_text(encoding="utf-8-sig").split("\n\n", 1)[1]
import io
staff = pd.read_csv(io.StringIO(staff_txt), dtype=str)
empno = dict(zip(staff.iloc[:, staff.columns.str.lower().get_loc("name")], staff.iloc[:, staff.columns.str.lower().get_loc("employee no")]))


def first_payslip(name):
    e = empno.get(name)
    if not e:
        return None
    m = wages[wages[memo_c].str.contains(rf"\b{e}\b", na=False)]
    return m[ent_c].min() if len(m) else None


def round2_targets(F):
    if F.empty:
        return []
    money = set(F[(F.level == "RED") & F.code.isin(MONEY - REPEAT_ACROSS_ENTRIES)].person)
    # a sales rep's money trail is the incentive statement (SA2), already in the round-1 bundle: no payslip needed
    actors = set(F[F.code.isin(ACT - {"SA1", "K1a", "CAP1a"}) & F.person.isin(empno)].person) - money
    return [(p, first_payslip(p)) for p in sorted(actors) if first_payslip(p)]


def next_claim(name, seen):
    """Round 2 for a single-claim overclaim: the claimant's next claim within 10 % under the policy's second-approval line."""
    e = empno.get(name)
    fs = json.loads((ROOT / "scripts/field_aliases.json").read_text(encoding="utf-8"))["free_screens"]
    pol = " ".join(re.sub(r"<[^>]+>", " ", p.read_text(encoding="utf-8", errors="ignore")) for p in (D / "records" / "policy").glob("*.html"))
    m = re.search(fs["second_approval_pattern"], pol)
    if not e or not m:
        return None
    line = float(m.group(1).replace(",", ""))
    cash = ledger[ledger[acc_c].str.contains(fs["account_keywords"]["cash"], case=False, na=False) & ledger[memo_c].str.contains(rf"\b{e}\b", na=False)]
    amt = pd.to_numeric(cash[cols["credit"]], errors="coerce")
    near = cash[(amt >= 0.9 * line) & (amt < line)][ent_c].sort_values()
    return next((x for x in near if x not in seen), None)


def single_claim_overclaimers(F):
    if F.empty:
        return []
    x = F[(F.level == "RED") & F.code.isin(REPEAT_ACROSS_ENTRIES)]
    return [p for p, g in x.groupby("person") if len(set(sum(g.entries.tolist(), []))) < 2]


t2 = round2_targets(F)
t2 += [(p, next_claim(p, set(sum(F[F.person == p].entries.tolist(), [])))) for p in single_claim_overclaimers(F)]
t2 = [(p, e) for p, e in t2 if e]
left2 = request([e for _, e in t2], "round 2")
if SPEND and t2:
    F = doc_stage("r2")

# ---------------- 5 accusation-ready ----------------
F.to_json(OUT / "case_findings.json", orient="records", indent=1)
filed = set()
acc_log = D / "accusations.jsonl"
if acc_log.exists():
    for l in acc_log.read_text(encoding="utf-8").splitlines():
        try:
            filed.add(json.loads(l)["request"]["name"])
        except Exception:
            pass
ready = []
if not F.empty:
    for who, g in F.groupby("person"):
        red = g[(g.level == "RED") & g.code.isin(MONEY)]
        rep = red[red.code.isin(REPEAT_ACROSS_ENTRIES)]
        if len(rep) and len(set(sum(rep.entries.tolist(), []))) < 2:  # one claim only: not yet repeated
            red = red[~red.code.isin(REPEAT_ACROSS_ENTRIES)]
        if red.empty or who not in empno:
            continue
        red_entries = set(sum(red.entries.tolist(), []))
        clash = g[(g.level == "GREEN") & g.code.isin(GREEN_LINK) & g.entries.map(lambda es: bool(set(es) & red_entries))]
        ready.append({"person": who, "employee_id": empno[who], "money_rules": sorted(set(red.code)), "red": len(red),
                      "acts": sorted(set(g[g.code.isin(ACT)].code)), "green_on_same_entries": len(clash), "filed": who in filed,
                      "red_rows": red, "act_rows": g[g.code.isin(ACT)]})

# ---------------- 6 outputs: drafts + transaction status ----------------
ADIR = OUT / "accusations"; ADIR.mkdir(exist_ok=True)
fraud_entries = set()
for r in ready:
    red = r["red_rows"]
    ents = set(sum(red.entries.tolist(), []))
    if not ents:  # money finding keyed by party, not entry (e.g. a supplier): cite the entries of the person's own acts
        ents = set(sum(r["act_rows"].entries.tolist(), []))
    for d in red.detail:  # payroll records: cite every posting of the record, not only the first payslip
        m = re.search(r"(?:^|\|\s*)([^|]+?) \(record created by", d)
        if m and m.group(1) in empno:
            ents |= set(wages[wages[memo_c].str.contains(rf"\b{empno[m.group(1)]}\b", na=False)][ent_c])
    docs = list(dict.fromkeys(sum(red.docs.tolist(), [])))[:20]
    fraud_entries |= ents
    reasoning = (f"{r['person']} meets the accusation standard: money-trail rules {', '.join(r['money_rules'])} on the same entries as "
                 f"their own act. Findings: " + " ; ".join(f"{c}: {d}" for c, d in zip(red.code, red.detail)))[:3990]
    draft = {"name": r["person"], "employee_id": r["employee_id"], "transaction_ids": sorted(ents)[:100], "document_ids": docs,
             "reasoning": reasoning if len(reasoning) >= 50 else reasoning + " (see findings)"}
    (ADIR / f"draft_{re.sub(r'[^a-z]+', '_', r['person'].lower()).strip('_')}.json").write_text(json.dumps(draft, indent=1), encoding="utf-8")

status = pd.DataFrame({"entry": ledger[ent_c].unique()})
lead_set = set(L[L.free_status == "lead"].entry); cleared_free = set(L[L.free_status == "cleared free"].entry)
green_entries = set(sum(F[F.level == "GREEN"].entries.tolist(), [])) if not F.empty else set()
amber_entries = set(sum(F[F.level.isin(["AMBER", "RED"])].entries.tolist(), [])) if not F.empty else set()
status["status"] = "no flag"
status.loc[status.entry.isin(cleared_free | green_entries), "status"] = "cleared"
status.loc[status.entry.isin(lead_set | amber_entries) & ~status.entry.isin(green_entries), "status"] = "suspect"
status.loc[status.entry.isin(fraud_entries), "status"] = "fraud"
status.to_csv(OUT / "transaction_status.csv", index=False)

R = pd.DataFrame([{k: v for k, v in r.items() if k not in ("red_rows", "act_rows")} for r in ready])
md = [f"# Case run: {ds}", "", "## Pipeline log", ""] + [f"- {l}" for l in log]
md += ["", f"## Leads: {len(L)} ({(L.free_status=='lead').sum()} to request, {(L.free_status=='cleared free').sum()} cleared free)",
       "", L.rule.str.split().str[0].value_counts().to_frame("leads").to_markdown(),
       "", f"## Round 2 targets (own act documented, money link not yet): {len(t2)}", ""]
md += [f"- {p}: round-2 entry {e}{' (cached)' if e in cached() else ''}" for p, e in t2]
md += ["", f"## Accusation-ready: {len(R)}", "", R.to_markdown(index=False) if len(R) else "none",
       "", "## Transaction status", "", status.status.value_counts().to_frame("entries").to_markdown(),
       "", f"Not yet requested: round 1 {len(left1)}, round 2 {len(left2)}"]
(OUT / "case_summary.md").write_text("\n".join(md), encoding="utf-8")
print("\n".join(md))
