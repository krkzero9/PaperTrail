"""Find links between employees and outside parties in the cached PBC documents.

Usage: python scripts/links.py <practice|final>

Sources: personnel files (home address, household contacts, accounts), registry extracts (owners, officers,
registered address), payee setup records, bank-details-on-file records, vendor master records.
Prints every overlap: an outside party whose owner/officer/address/account matches an employee or a member of
an employee's household.
"""
import os, csv, io, json, re, sys
from collections import defaultdict
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / os.environ.get("PT_DATA", "data")  # PT_DATA=data_demo keeps exploration apart from the scored cache
ds = sys.argv[1]
TXT = DATA / ds / "docs_text"
NAME = re.compile(r"\b([A-Z][a-z]+ [A-Z]\. [A-Z][a-z]+)\b")
ADDR = re.compile(r"\b(\d{2,5} [A-Z][a-z]+ (?:Road|Lane|Avenue|Street|Plaza|Way|Drive|Court|Square|Place)(?:; ?[A-Z][a-z]+(?: [A-Z][a-z]+)*)?)")
norm = lambda a: re.sub(r"\s+", " ", a.replace(";", "; ")).strip().lower()

docs = {}  # document_id -> filename
for p in (DATA / ds / "pbc").glob("*.json"):
    for d in json.loads(p.read_text())["documents"]:
        docs[d["document_id"]] = d["filename"]


def field(t, label):
    m = re.search(rf"(?:^|\n){re.escape(label)}(?: \|)?\s*\n?([^\n|]+)", t)
    return m.group(1).strip() if m else ""


_lines = (DATA / ds / "records" / "company" / "staff-directory.csv").read_text(encoding="utf-8-sig").splitlines()
_start = next(i for i, l in enumerate(_lines) if not l.strip()) + 1
staff = {r["Name"]: {"person_id": r["Person ID"], "title": r["Title"], "emp_no": r["Employee no"]}
         for r in csv.DictReader(_lines[_start:])}

people = {}        # employee name -> {pid, home, household[(name, rel, addr)], accounts}
entities = {}      # entity name -> {people, address, file}
payees = {}        # account -> {name, address, entered_by, file}
holders = {}       # account -> {holder, address}
for did, fn in docs.items():
    f = TXT / f"{did}.txt"
    if not f.exists():
        continue
    t = f.read_text(encoding="utf-8")
    kind = fn.split("-")[0]
    if kind == "personnel_file":
        m = re.search(r"\nEmployee \| ([^\n]+)", t) or re.search(r"\nEmployee\n([^\n]+)", t)
        name = m.group(1).strip() if m else field(t, "Employee")
        hh = []
        sec = t.split("Emergency contacts and household", 1)[1].split("HR actions", 1)[0] if "Emergency contacts" in t else ""
        for line in sec.splitlines():
            parts = [x.strip() for x in line.split("|")]
            if len(parts) == 3 and NAME.fullmatch(parts[0]):
                hh.append(tuple(parts))
        people[name] = {"pid": field(t, "Person ID"), "home": field(t, "Home address"), "household": hh,
                        "accounts": set(re.findall(r"ACCT-\d+", t)), "file": fn}
    elif kind == "registry_extract":
        m = re.search(r"(?i)\bentity(?: \|)?\s*\n?\s*([^\n|]+)", t)
        ent = m.group(1).strip() if m else ""
        after = re.split(r"(?i)registered address", t, maxsplit=1)
        addr = ADDR.findall(after[1] if len(after) > 1 else t)
        entities[ent] = {"people": sorted(set(NAME.findall(t))), "address": addr[0] if addr else "", "file": fn}
    elif kind == "payee_setup":
        acct = field(t, "Account")
        payees[acct] = {"name": field(t, "Payee name as keyed"), "address": field(t, "Address as keyed"),
                        "entered_by": field(t, "Account entered on that payment by"), "setup": field(t, "Set up from"), "file": fn}
    elif kind == "account_holder":
        holders[field(t, "Account")] = {"holder": field(t, "Account holder"), "address": field(t, "Holder address")}

emp_names = set(staff)
addr_owner = defaultdict(list)  # address -> [(who, how)]
for n, p in people.items():
    if p["home"]:
        addr_owner[norm(p["home"])].append((n, "home"))
    for hn, rel, ha in p["household"]:
        addr_owner[norm(ha)].append((n, f"household {rel} {hn}"))
hh_names = {hn: (n, rel) for n, p in people.items() for hn, rel, _ in p["household"]}

print(f"personnel files {len(people)}, registry extracts {len(entities)}, payee setups {len(payees)}, account holders {len(holders)}\n")
print("== Outside entities linked to an employee ==")
for ent, e in sorted(entities.items()):
    hits = []
    for pn in e["people"]:
        if pn in emp_names:
            hits.append(f"owner/officer {pn} IS EMPLOYEE ({staff[pn]['person_id']}, {staff[pn]['title']})")
        if pn in hh_names:
            hits.append(f"owner/officer {pn} is {hh_names[pn][1]} of employee {hh_names[pn][0]}")
    if e["address"] and norm(e["address"]) in addr_owner:
        hits.append(f"registered address {e['address']} = {addr_owner[norm(e['address'])]}")
    if hits:
        print(f"- {ent} [{e['file']}]: " + "; ".join(hits))
print("\n== Payee accounts linked to an employee ==")
for acct, p in sorted(payees.items()):
    hits = []
    h = holders.get(acct, {})
    if h.get("holder") in emp_names and p["name"] not in emp_names:  # an employee's own account keyed under another name
        hits.append(f"account held by employee {h['holder']}")
    if p["address"] and norm(p["address"]) in addr_owner and p["name"] not in emp_names:
        hits.append(f"address as keyed {p['address']} = {addr_owner[norm(p['address'])]}")
    if h.get("holder") and p["name"] and h["holder"] != p["name"]:
        hits.append(f"keyed as '{p['name']}' but held by '{h['holder']}'")
    if hits:
        print(f"- {acct} ({p['name']}, entered by {p['entered_by']}): " + "; ".join(hits))
print("\n== Payees whose keyed address differs from their registered address (who keyed it) ==")
for acct, p in sorted(payees.items(), key=lambda x: x[1]["name"]):
    e = entities.get(p["name"])
    if e and e["address"] and p["address"] and norm(e["address"]) != norm(p["address"]):
        print(f"- {p['name']} ({acct}): keyed '{p['address']}' vs registry '{e['address']}', entered by {p['entered_by']}"
              + (f"  << {addr_owner[norm(p['address'])]}" if norm(p['address']) in addr_owner else ""))
missing = sorted({p["name"] for p in payees.values() if p["name"] not in entities and p["name"] not in emp_names})
print(f"\n== Payees with no registry extract on file ({len(missing)}) ==\n" + ", ".join(missing))

print("\n== Employees sharing an address or an account ==")
acct_people = defaultdict(set)
for n, p in people.items():
    for a in p["accounts"]:
        acct_people[a].add(n)
for a, ns in acct_people.items():
    if len(ns) > 1:
        print(f"- account {a}: {sorted(ns)}")
for a, ws in addr_owner.items():
    who = {w for w, _ in ws}
    if len(who) > 1:
        print(f"- address {a}: {ws}")
