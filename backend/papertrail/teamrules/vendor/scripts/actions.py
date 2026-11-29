"""Census of every action in cached change logs, checked against access rights and delegations.

Usage: python scripts/actions.py <practice|final> [--all]
Prints, per (record type, field), who did it and how often; then every action done by someone whose role has
no access right covering it, and supplier onboardings / approvals recorded on someone else's behalf.
"""
import os, csv, json, re, sys
from collections import Counter, defaultdict
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / os.environ.get("PT_DATA", "data")  # PT_DATA=data_demo keeps exploration apart from the scored cache
ds = sys.argv[1]
RECS = DATA / ds / "records"


def table(path):
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    start = next((i for i, l in enumerate(lines) if not l.strip()), -1) + 1
    return list(csv.DictReader(lines[start:]))


staff = {r["Person ID"]: r for r in table(RECS / "company" / "staff-directory.csv")}
role_of_title = {r["Title"]: r["Role"] for r in table(RECS / "authority_matrix" / "all.csv")}
rights = defaultdict(set)
for r in table(RECS / "access_rights" / "all.csv"):
    rights[r["Role"]].add(r["Right"])

# which access right legitimately covers each (record type, field) action
NEEDS = {
    ("purchases", "dup_check"): {"override duplicate check"},
    ("sales", "release_hold"): {"release billing hold"},
    ("people", "payroll_bank_ref"): {"edit payroll bank details"},
    ("people", "payroll_status"): {"change payroll status"},
    ("people", "leave_date"): {"set leave date"},
    ("people", "record"): {"create employee record"},
    ("manual_journals", "approval"): {"set journal approval outside workflow"},
    ("suppliers", "remittance_account"): {"maintain supplier master", "file supplier bank notice"},
    ("suppliers", "bank_notice"): {"file supplier bank notice", "maintain supplier master"},
    ("vendors", "bank_notice"): {"file supplier bank notice", "maintain supplier master"},
    ("vendors", "record"): {"maintain supplier master"},
    ("payments", "bank_ref"): {"edit payment bank details"},
    ("people", "expense_bank_ref"): {"register own expense account"},
}

docs = {}
for p in (DATA / ds / "pbc").glob("*.json"):
    for d in json.loads(p.read_text())["documents"]:
        docs[d["document_id"]] = d["filename"]

actions, onboard = [], []
for did, fn in docs.items():
    f = DATA / ds / "docs_text" / f"{did}.txt"
    if not f.exists():
        continue
    t = f.read_text(encoding="utf-8")
    if fn.startswith("entry_change_history"):
        m = re.search(r"Supplier onboarded by,(.+?) \((p-\d+)\)", t)
        if m:
            onboard.append((m.group(2), m.group(1), re.search(r"Records,\"?([^\n\"]+)", t).group(1).split(", ")[-1]))
        body = t.split("Changed at,Changed by,Record,Record type,Field,Old value,New value", 1)[-1]
        for row in csv.reader(body.split("HR actions")[0].strip().splitlines()):
            if len(row) == 7 and row[0] != "None recorded":
                pid = (re.search(r"\((p-\d+)\)", row[1]) or [None, ""])[1]
                actions.append({"at": row[0], "who": row[1], "pid": pid, "record": row[2], "type": row[3], "field": row[4], "old": row[5], "new": row[6], "doc": fn})

seen = set()
uniq = []
for a in actions:
    k = (a["at"], a["pid"], a["record"], a["field"], a["new"])
    if k not in seen:
        seen.add(k); uniq.append(a)

print(f"{len(uniq)} distinct actions in {sum(1 for f in docs.values() if f.startswith('entry_change_history'))} change logs\n")
c = Counter((a["type"], a["field"], staff.get(a["pid"], {}).get("Title", "?")) for a in uniq)
print("== action census (record type, field, actor title) ==")
for (ty, fi, ti), n in sorted(c.items()):
    print(f"{ty:16} {fi:20} {ti:32} {n}")

print("\n== actions by someone whose role lacks the access right ==")
for a in uniq:
    need = NEEDS.get((a["type"], a["field"]))
    title = staff.get(a["pid"], {}).get("Title", "?")
    role = role_of_title.get(title, "?")
    if need and not (need & rights[role]):
        print(f"{a['at']} {a['who']} [{title}] {a['type']}.{a['field']} {a['old']} -> {a['new']} on {a['record']}")
    if a["type"] == "manual_journals" and a["field"] == "approval" and "approved as" in a["new"] and a["pid"] not in a["new"]:
        print(f"{a['at']} {a['who']} [{title}] RECORDED APPROVAL IN SOMEONE ELSE'S NAME: {a['new']} on {a['record']}")

print("\n== supplier onboarded by (role check: policy says supplier maintenance sets up, business requests) ==")
oc = Counter((pid, name) for pid, name, _ in onboard)
for (pid, name), n in sorted(oc.items(), key=lambda x: -x[1]):
    title = staff.get(pid, {}).get("Title", "?")
    role = role_of_title.get(title, "?")
    ok = bool({"request supplier onboarding", "maintain supplier master"} & rights[role])
    print(f"{name:24} {title:32} {'OK ' if ok else 'NO RIGHT'}  ({n} change logs)")
