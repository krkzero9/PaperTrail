"""Deterministic rule engine over the cached PBC documents (no API calls).

Usage: python scripts/rules.py <practice|final> [--person "Name"]
Parses every cached document into structured records, applies the rules in RULES.md, prints findings grouped by
implicated person (RED = accusation-grade fact, AMBER = lead, GREEN = known look-alike that clears).
"""
import os, csv, json, re, sys
from collections import defaultdict
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / os.environ.get("PT_DATA", "data")  # PT_DATA=data_demo keeps exploration apart from the scored cache
ds = sys.argv[1]
ONLY_PERSON = sys.argv[sys.argv.index("--person") + 1] if "--person" in sys.argv else None
D = DATA / ds
NAME = re.compile(r"\b([A-Z][a-z]+ [A-Z]\. [A-Z][a-z]+)\b")
ADDR = re.compile(r"\b(\d{2,5} [A-Z][a-z]+ (?:Road|Lane|Avenue|Street|Plaza|Way|Drive|Court|Square|Place)(?:; ?[A-Z][a-z]+(?: [A-Z][a-z]+)*)?)")
norm = lambda a: re.sub(r"\s+", " ", (a or "").replace(";", "; ")).strip().lower()


def table(path):
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    start = next((i for i, l in enumerate(lines) if not l.strip()), -1) + 1
    return list(csv.DictReader(lines[start:]))


def fld(t, label):
    m = re.search(rf"(?:^|\n){re.escape(label)} \| ([^\n]+)", t) or re.search(rf"(?:^|\n){re.escape(label)}\n([^\n|]+)", t)
    return m.group(1).strip() if m else ""


def csv_rows(t, header_start):
    i = t.find(header_start)
    if i < 0:
        return []
    return [r for r in csv.DictReader(t[i:].split("\n\n")[0].splitlines()) if any(r.values())]


# ---------- load records (free) ----------
R = D / "records"
staff = {r["Person ID"]: r for r in table(R / "company" / "staff-directory.csv")}
by_name = {r["Name"]: r for r in staff.values()}
by_empno = {r["Employee no"]: r for r in staff.values()}
role_of_title = {r["Title"]: r["Role"] for r in table(R / "authority_matrix" / "all.csv")}
rights = defaultdict(set)
for r in table(R / "access_rights" / "all.csv"):
    rights[r["Role"]].add(r["Right"])
declared = defaultdict(list)  # person name -> [(supplier id, supplier, nature, filed on)]
for r in table(R / "disclosures" / "all.csv"):
    declared[re.sub(r" \(p-\d+\)", "", r["Employee"])].append((r["Supplier ID"], r["Supplier"], r["Nature"], r["Filed on"]))


def is_declared(person, entity):
    """An interest counts as declared if the register names the entity (supplier column or free text)."""
    return [x for x in declared.get(person, []) if entity and (x[1] == entity or entity.lower() in x[2].lower())]
suppliers = {r["Name"]: r for r in table(R / "company" / "supplier-list.csv")}

# ---------- load cached documents ----------
docs, entry_docs = {}, defaultdict(dict)
for p in (D / "pbc").glob("*.json"):
    j = json.loads(p.read_text())
    for d in j["documents"]:
        f = D / "ocr" / f"{d['document_id']}.txt"  # OCR/vision text (e.g. Gemini) of a scanned receipt wins over the placeholder
        f = f if f.exists() else D / "docs_text" / f"{d['document_id']}.txt"
        if f.exists():
            docs[d["document_id"]] = (d["filename"], f.read_text(encoding="utf-8"))
            entry_docs[j["entry"]][d["filename"]] = d["document_id"]
kind = lambda fn: fn.split("-")[0]
by_kind = defaultdict(list)
for did, (fn, t) in docs.items():
    by_kind[kind(fn)].append((did, fn, t))

people = {}       # name -> personnel record
for did, fn, t in by_kind["personnel_file"]:
    name = (re.search(r"\nEmployee \| ([^\n]+)", t) or re.search(r"\nEmployee\n([^\n]+)", t) or [0, ""])[1].strip()
    sec = t.split("Emergency contacts and household", 1)[1].split("HR actions", 1)[0] if "Emergency contacts" in t else ""
    hh = [tuple(x.strip() for x in l.split("|")) for l in sec.splitlines() if l.count("|") == 2 and NAME.match(l.strip())]
    hr = re.findall(r"\n([a-z_]+) \| (\d{4}-\d\d-\d\d) \| ([\d,.]+) \| (HR-\d+)", t)
    people[name] = {"pid": fld(t, "Person ID"), "home": fld(t, "Home address"), "household": hh, "payroll_acct": fld(t, "Payroll account"),
                    "expense_acct": fld(t, "Expense reimbursement account"), "hire": fld(t, "Hire date"), "leave": fld(t, "Leave date"),
                    "hr": hr, "doc": did, "title": fld(t, "Title")}
addr_owner = defaultdict(set)
for n, p in people.items():
    if p["home"]:
        addr_owner[norm(p["home"])].add((n, "home of"))
    for hn, rel, ha in p["household"]:
        addr_owner[norm(ha)].add((n, f"address of {rel} {hn} of"))
hh_of = defaultdict(set)
for n, p in people.items():
    for hn, rel, _ in p["household"]:
        hh_of[hn].add((n, rel))

holders = {}
for did, fn, t in by_kind["account_holder"]:
    holders[fld(t, "Account")] = {"holder": fld(t, "Account holder"), "address": fld(t, "Holder address"), "doc": did}
payees = {}
for did, fn, t in by_kind["payee_setup"]:
    payees[fld(t, "Account")] = {"name": fld(t, "Payee name as keyed"), "address": fld(t, "Address as keyed"), "setup": fld(t, "Set up from"),
                                 "first": fld(t, "First payment"), "entered_by": fld(t, "Account entered on that payment by"), "doc": did}
old_payroll_accts = {}  # account -> (employee, changed on)  accounts an employee moved AWAY from
for did, fn, t in by_kind["bank_change_history"]:
    who = (re.search(r"\nName,([^\n]+)", t) or [0, ""])[1]
    for r in csv_rows(t, "Changed on,Old account,New account,Request"):
        if r.get("Old account", "").startswith("ACCT-"):
            old_payroll_accts[r["Old account"]] = (who, r["Changed on"], did)
registry = {}
for did, fn, t in by_kind["registry_extract"]:
    ent = (re.search(r"(?i)\bentity(?: \|)?\s*\n?\s*([^\n|]+)", t) or [0, ""])[1].strip()
    after = re.split(r"(?i)registered address", t, maxsplit=1)
    a = ADDR.findall(after[1] if len(after) > 1 else t)
    registry[ent] = {"people": sorted(set(NAME.findall(t))), "address": a[0] if a else "", "doc": did}
vendors = {}
for did, fn, t in by_kind["vendor_master"]:
    for r in csv_rows(t, "Supplier ID,Name"):
        vendors[r["Name"]] = dict(r, doc=did)
bank_notices = []
for did, fn, t in by_kind["vendor_change_history"]:
    sup = (re.search(r"\nSupplier,([^\n]+)", t) or [0, ""])[1]
    for r in csv_rows(t, "Effective on,New remittance account,Reason given"):
        if r["Effective on"] != "None recorded":
            bank_notices.append((sup, r["Effective on"], r["New remittance account"], r["Reason given"], did))
change_rows = []  # every change-log action
seen = set()
for did, fn, t in by_kind["entry_change_history"]:
    body = t.split("Changed at,Changed by,Record,Record type,Field,Old value,New value", 1)[-1].split("HR actions")[0]
    for row in csv.reader(body.strip().splitlines()):
        if len(row) == 7 and row[0] != "None recorded" and tuple(row) not in seen:
            seen.add(tuple(row)); change_rows.append(row + [did])
    m = re.search(r"Supplier onboarded by,(.+?) \((p-\d+)\)", t)
    if m:
        ent = (re.search(r"Records,\"?([^\n\"]+)", t) or [0, ""])[1].split(", ")[-1]
        change_rows.append(["", f"{m.group(1)} ({m.group(2)})", ent, "suppliers", "onboarded", "", "", did])
stmt_lines = []  # (entry, counterparty, account, paid out, paid in, doc)
for did, fn, t in by_kind["bank_statement"]:
    for r in csv_rows(t, "Date,Journal entry,Description"):
        stmt_lines.append((r["Journal entry"], r.get("Counterparty", ""), r.get("Account", ""), r.get("Paid out", ""), r.get("Paid in", ""), did))

findings = []  # (person, level, rule, entry or record, text, [doc ids])
F = lambda *a: findings.append(a)
def pid_name(s):
    m = re.search(r"^(.+?) \((p-\d+)\)", s or "")
    return (m.group(1), m.group(2)) if m else (s or "", "")

# ---------- PAYROLL ----------
# employees whose record was created in-system without any HR hire action (ghost candidates), and by whom
created_by = {}
for at, who, rec, typ, field, old, new, did in [r for r in []]:
    pass
_created = {}
for did, fn, t in by_kind["entry_change_history"]:
    for m in re.finditer(r"\n[\d\- :]+,(.+?) \((p-\d+)\),(p-\d+),people,record,-,created", t):
        _created[m.group(3)] = m.group(1)
suspect_emp = set()
for n, p in people.items():
    if p["pid"] in _created and not any(a[0] in ("hire", "rehire") for a in p["hr"]):
        suspect_emp.add(n); created_by[n] = _created[p["pid"]]
own_accts = defaultdict(set)  # employee -> accounts that are legitimately theirs (payroll / expense / former)
for n, p in people.items():
    own_accts[n] |= {p["payroll_acct"], p["expense_acct"]}
for a, (who, _, _) in old_payroll_accts.items():
    own_accts[who].add(a)
for did, fn, t in by_kind["payslip"]:
    empno = fld(t, "Employee number") or (re.search(r"(?i)employee number\s*\|?\s*\n?(\d+)", t) or [0, ""])[1]
    emp = by_empno.get(empno, {}).get("Name") or fld(t, "Employee")
    acct = fld(t, "Paid to account") or (re.search(r"(?i)paid to account\s*\|?\s*\n?(ACCT-\d+)", t) or [0, ""])[1]
    entry = next((e for e, m in entry_docs.items() if did in m.values()), "")
    h = holders.get(acct, {}).get("holder", "")
    co_resident = lambda a, b: a in people and b in people and people[a]["home"] and norm(people[a]["home"]) == norm(people[b]["home"])
    if acct in old_payroll_accts and old_payroll_accts[acct][0] != emp:
        prev, when, bdoc = old_payroll_accts[acct]
        if emp in suspect_emp:
            F(prev, "RED", "PAY2 a record created without HR hire is paid into this person's former payroll account", entry,
              f"{emp} (record created by {created_by.get(emp)}, no HR hire) paid to {acct}, which {prev} moved away from on {when}", [did, bdoc])
        elif co_resident(emp, prev):
            F(prev, "GREEN", "PAY2g co-resident employees sharing an account", entry, f"{emp} and {prev} share a home address", [did])
        else:
            F(prev, "AMBER", "PAY2a pay goes into another employee's former account", entry, f"{emp} -> {acct} (left by {prev} on {when})", [did, bdoc])
    if h and h != emp and h != "name as keyed on the payment":
        links = {(n, rel) for n, rel in hh_of.get(h, set()) if n != emp}
        links |= {(n, "same address") for n, _ in addr_owner.get(norm(holders[acct]["address"]), set()) if n != emp}
        for n, rel in links:
            if emp in suspect_emp:
                F(n, "RED", "PAY1 a record created without HR hire is paid into an account held by this person's household", entry,
                  f"{emp} (record created by {created_by.get(emp)}, no HR hire) paid to {acct} held by {h} ({rel} of {n})",
                  [did, holders[acct]["doc"]] + ([people[n]["doc"]] if n in people else []))
            elif co_resident(emp, n) or co_resident(emp, h):
                F(n, "GREEN", "PAY1g co-resident employees sharing an account", entry, f"{emp} paid to {acct} held by {h}", [did])
            else:
                F(n, "AMBER", "PAY1a pay goes to an account held by another person's household", entry, f"{emp} -> {acct} held by {h} ({rel} of {n})", [did])
        if not links:
            F(emp, "AMBER", "PAY1b pay goes to an account held by someone else", entry, f"{acct} held by {h}", [did])
for row in change_rows:
    at, who, rec, typ, field, old, new, did = row
    if typ == "people" and field == "record" and new == "created":
        p = next((n for n, v in people.items() if v["pid"] == rec), None)
        if p and not any(a[0] in ("hire", "rehire") for a in people[p]["hr"]):
            F(pid_name(who)[0], "AMBER", "PAY3 employee record created with no HR hire action", rec, f"created {p} on {at}", [did, people[p]["doc"]])
for n, p in people.items():
    acts = {a[0] for a in p["hr"]}
    if p["leave"] not in ("", "None recorded") and acts & {"accrued_leave_payout", "rehire", "resignation_withdrawn"}:
        F(n, "GREEN", "PAY5 pay after leaving is explained by an HR action", p["pid"], f"HR actions {sorted(acts)}", [p["doc"]])

# ---------- WIRES / PAYEES ----------
# --- role of each employee in each outside party's transactions (from every cached entry of that party) ---
party_role = defaultdict(lambda: defaultdict(set))  # party -> employee name -> {roles}
party_entries = defaultdict(set)
for e, m in entry_docs.items():
    texts = {f.split("-")[0]: docs[d][1] for f, d in m.items() if d in docs}
    party = ""
    po = texts.get("purchase_order", "")
    if po:
        party = (re.search(r"\nSupplier\n([^\n]+)", po) or re.search(r"(?i)\nSUPPLIER\n([^\n]+)", po) or [0, ""])[1].strip()
        req = " ".join((re.search(r"Requested by(?: \|)?\s*\n?([A-Z][a-z]+ [A-Z]\.\s*[A-Z][a-z]+)", po) or [0, ""])[1].split())
        if req:
            party_role[party][req].add("requested the order")
    gr = texts.get("goods_receipt", "")
    if gr and party:
        rec = pid_name(fld(gr, "Accepted by") or fld(gr, "Received by") or (re.search(r"\n(?:goods|services)\n([^\n]+)", gr) or [0, ""])[1])[0]
        nolog = "Stores log entry | Logged by | Bay | Carrier | Site\nNone recorded" in gr and "\ngoods\n" in gr
        if rec:
            party_role[party][rec].add("signed the receipt" + (" (no stores log)" if nolog else ""))
    ap = texts.get("approval_record", "")
    if ap and party:
        a = pid_name((re.search(r"Approved by\n([^\n]+)", ap) or [0, ""])[1])[0]
        if a:
            party_role[party][a].add("approved the invoice")
    jv = texts.get("journal_voucher", "")
    if jv:
        party = party or (re.search(r"Wire payment - (.+?) (?:settlement|membership|per agreement|rent|service fee|monthly retainer|relocation)", jv) or [0, ""])[1]
        for lab in ("Prepared by", "Approved by"):
            who = pid_name((re.search(rf"{lab},([^\n]+)", jv) or [0, ""])[1])[0]
            if who and party:
                party_role[party][who].add(lab.lower().replace("by", "the wire"))
    ch = texts.get("entry_change_history", "")
    ob = re.search(r"Supplier onboarded by,(.+?) \(p-\d+\)", ch)
    if ob and party:
        party_role[party][ob.group(1)].add("brought the supplier in")
    if party:
        party_entries[party].add(e)


def linked_case(n, party, link, ds_):
    """An employee linked to an outside party: RED only with a role in its transactions and no declaration."""
    dec = is_declared(n, party)
    roles = set(party_role.get(party, {}).get(n, set()))
    for hn, rel, _ in people.get(n, {}).get("household", []):
        roles |= {f"{r} (via {rel} {hn})" for r in party_role.get(party, {}).get(hn, set())}
    txn_roles = {r for r in roles if not r.startswith("brought the supplier in")}
    if dec:
        F(n, "GREEN", "SUP7 linked to an outside party but DECLARED", party, f"{link}; declared {dec[0][3]}", ds_)
    elif roles and not txn_roles:  # only onboarded it (often years ago): identical shape seen in 2 look-alikes
        F(n, "AMBER", "SUP7a undeclared link; brought the supplier in but no role in its transactions", party, f"{link}; roles: {sorted(roles)}", ds_)
    elif roles:
        F(n, "RED", "SUP7 undeclared link to an outside party AND a role in its transactions", party,
          f"{link}; roles: {sorted(roles)}; entries seen {len(party_entries.get(party, ()))}", ds_)
    else:
        F(n, "AMBER", "SUP8 undeclared link to an outside party but no role seen in its transactions", party, link, ds_)


for acct, p in payees.items():
    if p["name"] in by_name:
        continue
    for n, how in addr_owner.get(norm(p["address"]), set()):
        if acct in own_accts[n]:  # the employee's own reimbursement / payroll account in a household member's name
            F(n, "GREEN", "WIR1g own reimbursement/payroll account held in a household member's name", p["first"], f"{acct} held by {p['name']}", [p["doc"]])
            continue
        entered = pid_name(p["entered_by"])[0]
        if entered == n:  # keyed the account of a payee at their own address themselves
            F(n, "RED", "WIR1 keyed a payee's bank account at their own home/household address", p["first"],
              f"payee {p['name']} ({acct}) keyed at {p['address']} = {how} {n}", [p["doc"], people[n]["doc"]])
        else:
            linked_case(n, p["name"], f"payee {p['name']} ({acct}) at {p['address']} = {how} {n}", [p["doc"], people[n]["doc"]])
    reg = registry.get(p["name"])
    if reg and reg["address"] and p["address"] and norm(reg["address"]) != norm(p["address"]):
        F(pid_name(p["entered_by"])[0] or p["name"], "AMBER", "WIR3 keyed payee address differs from its registered address", p["first"],
          f"{p['name']}: keyed {p['address']} vs registry {reg['address']}, entered by {p['entered_by']}", [p["doc"], reg["doc"]])
for row in change_rows:
    at, who, rec, typ, field, old, new, did = row
    if typ == "manual_journals" and field == "approval" and "approved as" in new:
        actor_pid = pid_name(who)[1]
        if actor_pid and actor_pid not in new:
            F(pid_name(who)[0], "RED", "WIR2 recorded a journal approval in someone else's name", rec, f"{who}: {old} -> {new}", [did])
# WIR6: one person prepared AND approved a wire to a payee outside the supplier list (no second person) -> round-2 lead
doc_entry = {d: e for e, m in entry_docs.items() for d in m.values()}
for did, fn, t in by_kind["wire_instruction"]:
    prep, appr, ben = pid_name(fld(t, "Prepared by"))[0], pid_name(fld(t, "Approved by"))[0], fld(t, "Beneficiary name")
    if prep and prep == appr and ben and ben not in suppliers:
        F(prep, "AMBER", "WIR6 prepared and approved a wire to an outside payee alone (no second person)", doc_entry.get(did, ""),
          f"{ben}: prepared and approved by {prep}", [did])

# ---------- SUPPLIERS ----------
acct_suppliers = defaultdict(set)
for sup, when, acct, reason, did in bank_notices:
    acct_suppliers[acct].add(sup)
for sup, when, acct, reason, did in bank_notices:
    h = holders.get(acct, {}).get("holder", "")
    filer = next((pid_name(r[1])[0] for r in change_rows if r[3] == "vendors" and r[4] == "bank_notice" and r[6] == acct), "")
    if h and h != sup:
        hold_addr = norm(holders.get(acct, {}).get("address", ""))
        linked = [(n, how) for n, how in addr_owner.get(hold_addr, set())] + [(n, rel) for n, rel in hh_of.get(h, set())]
        if linked:
            F(filer or sup, "RED", "SUP1 supplier bank details changed to an account held by an employee's household", sup,
              f"{sup} remittance -> {acct} held by {h} {linked} on {when} (filed by {filer or '?'}; reason '{reason}')", [did, holders[acct]["doc"]])
        elif re.search(r"(?i)factor|assign", reason + " " + h):
            F(filer or sup, "GREEN", "SUP1g supplier receivables assigned to a factor (documented)", sup, f"{sup} -> {h} ({reason})", [did])
        else:
            F(filer or sup, "AMBER", "SUP1a supplier bank details changed to an account held by someone else", sup,
              f"{sup} remittance -> {acct} held by {h} on {when} (filed by {filer or '?'}; reason '{reason}')", [did, holders[acct]["doc"]])
    if len(acct_suppliers[acct]) > 1:
        F(filer or sup, "RED", "SUP2 two suppliers redirected to the same bank account", sup, f"{acct}: {sorted(acct_suppliers[acct])}", [did])
for e, cp, acct, out, inn, did in stmt_lines:
    v = vendors.get(cp)
    if v and out not in ("", "-") and acct and acct != v.get("Remittance account"):
        h = holders.get(acct, {}).get("holder", "?")
        F(h, "AMBER", "SUP3 supplier payment left to an account that is not the vendor master account", e,
          f"paid {out} to {acct} (holder {h}) for {cp}; master account {v.get('Remittance account')}", [did])
for ent, reg in registry.items():
    for pn in reg["people"]:
        if pn in by_name and pn in people:  # same name only: needs a second identifier (address) to count
            if not (reg["address"] and norm(reg["address"]) == norm(people[pn]["home"])):
                F(pn, "AMBER", "SUP4n owner/officer has the same name as an employee (name match only)", ent, f"{ent}", [reg["doc"]])
                continue
            linked_case(pn, ent, f"{ent}: owner/officer is the employee", [reg["doc"], people[pn]["doc"]])
        for n, rel in hh_of.get(pn, set()):
            linked_case(n, ent, f"{ent}: owner/officer {pn} is {rel} of {n}", [reg["doc"]] + ([people[n]["doc"]] if n in people else []))
    if reg["address"]:
        for n, how in addr_owner.get(norm(reg["address"]), set()):
            linked_case(n, ent, f"{ent} registered at {reg['address']} = {how} {n}", [reg["doc"], people[n]["doc"]])
for row in change_rows:
    at, who, rec, typ, field, old, new, did = row
    if typ == "suppliers" and field == "onboarded":
        name, pid = pid_name(who)
        role = role_of_title.get(staff.get(pid, {}).get("Title", ""), "?")
        if not ({"request supplier onboarding", "maintain supplier master"} & rights[role]):
            F(name, "AMBER", "SUP6 brought in a supplier without the access right to request onboarding", rec, f"{who} [{role}]", [did])

# ---------- AP ----------
for e, m in entry_docs.items():
    v = next((docs[d][1] for f, d in m.items() if f.startswith("ap_voucher")), None)
    if not v:
        continue
    if fld(v, "Duplicate check result") == "overridden" or "Duplicate check result\noverridden" in v:
        by = (re.search(r"overridden by\n([^\n]+)", v) or [0, ""])[1]
        corr = next((docs[d][1] for f, d in m.items() if f.startswith("entry_correspondence")), "")
        explained = bool(re.search(r"(?i)stage|instal|partial|split billing|each stage|second delivery", corr))
        F(pid_name(by)[0], "GREEN" if explained else "AMBER", "AP1 duplicate check overridden" + (" WITH documented reason" if explained else " with no documented reason"),
          e, f"overridden by {by}", [m[next(f for f in m if f.startswith('ap_voucher'))]])
    gr = next((docs[d][1] for f, d in m.items() if f.startswith("goods_receipt")), "")
    po = next((docs[d][1] for f, d in m.items() if f.startswith("purchase_order")), "")
    if gr and po and "Stores log entry | Logged by | Bay | Carrier | Site\nNone recorded" in gr and "\ngoods\n" in gr:
        req = " ".join(fld(po, "Requested by").split())
        rec = fld(gr, "Accepted by") or fld(gr, "Received by") or (re.search(r"\ngoods\n([^\n]+)", gr) or re.search(r"\nservices\n([^\n]+)", gr) or [0, ""])[1]
        if req and pid_name(rec)[0] == pid_name(req)[0]:
            F(pid_name(req)[0], "AMBER", "AP2 requester also signed for the goods and stores logged nothing", e, f"requested and received by {req}",
              [m[next(f for f in m if f.startswith('goods_receipt'))]])
    pi = next((docs[d][1] for f, d in m.items() if f.startswith("payment_instruction")), "")
    if pi:
        keyed = fld(pi, "Beneficiary account keyed manually by") or (re.search(r"keyed manually by\n([^\n]+)", pi) or [0, ""])[1]
        if keyed and keyed != "None recorded":
            F(pid_name(keyed)[0], "AMBER", "AP3 payment beneficiary account keyed manually", e, f"keyed by {keyed}", [])

# ---------- EXPENSES ----------
receipts_seen = defaultdict(set)  # (claimant, receipt no.) -> {(entry, claim doc, receipt doc)}
for did, fn, t in by_kind["claim_form"]:
    who = fld(t, "Claimant")
    acct = fld(t, "Reimbursed to account")
    h = holders.get(acct, {}).get("holder", "")
    e = next((x for x, m in entry_docs.items() if did in m.values()), "")
    if h and h != who:
        own = acct in own_accts.get(who, set()) or any(hn == h for hn, _, _ in people.get(who, {}).get("household", []))
        F(who, "GREEN" if own else "AMBER", "EXP1 reimbursement paid to an account held by someone else" + (" (own household account)" if own else ""),
          e, f"{acct} held by {h}", [did])
    lines = re.findall(r"\n(\d+) \| ([^|]+) \| ([^|]+) \| (\d{4}-\d\d-\d\d) \| ([\d,.]+) \| ([^\n]*)", t)
    for f2, d2 in entry_docs.get(e, {}).items():
        mm = re.match(r"expense_receipt-\d+\.(\d+)\.", f2)
        if not mm or d2 not in docs or docs[d2][1].startswith("[."):
            continue
        tot = re.search(r"Total \|? ?\n?USD ([\d,.]+)", docs[d2][1])
        line = next((l for l in lines if l[0] == mm.group(1)), None)
        if tot and line and float(line[4].replace(",", "")) - float(tot.group(1).replace(",", "")) > 0.01:
            F(who, "RED", "EXP2 claimed more than the receipt shows", e, f"line {line[0]} {line[2].strip()}: claimed {line[4]} vs receipt {tot.group(1)}", [did, d2])
        rno = (re.search(r"Receipt No\.?\s*\|?\s*\n?\s*([A-Z]{0,3}-?\d{4,})", docs[d2][1]) or [0, ""])[1]
        if rno:
            receipts_seen[(who, rno)].add((e, did, d2))

# E6: the same receipt number attached to two different claims of the same person
for (who, rno), uses in receipts_seen.items():
    if len({u[0] for u in uses}) >= 2:
        for e, did, d2 in sorted(uses):
            F(who, "RED", "EXP6 the same receipt claimed on two different claims", e, f"receipt {rno} is attached to {len({u[0] for u in uses})} claims",
              [did, d2])

# ---------- WIR5: an outside payee is paid into an account that is, or was, an employee's own payroll account ----------
is_none = lambda s: not s or s.strip().lower() in ("none recorded", "-")
for acct, p in payees.items():
    owner = old_payroll_accts.get(acct, (None,))[0] or next((n for n, v in people.items() if v["payroll_acct"] == acct), None)
    if not owner or p["name"] in by_name or p["name"] == owner or is_none(p["name"]):
        continue
    roles = party_role.get(p["name"], {}).get(owner, set())
    ev = [p["doc"]] + ([old_payroll_accts[acct][2]] if acct in old_payroll_accts else []) + ([people[owner]["doc"]] if owner in people else [])
    if is_declared(owner, p["name"]):
        F(owner, "GREEN", "WIR5g payee paid into own former payroll account, interest DECLARED", p["name"], acct, ev)
    elif roles & {"prepared the wire", "approved the wire", "requested the order", "signed the receipt (no stores log)"}:
        F(owner, "RED", "WIR5 payee paid into this person's own (former) payroll account, and they handled the payments", p["name"],
          f"{p['name']} paid into {acct} (payroll account of {owner}); roles: {sorted(roles)}; entries {sorted(party_entries.get(p['name'], ()))}", ev)
    else:
        F(owner, "AMBER", "WIR5a payee paid into this person's (former) payroll account, no role seen", p["name"], acct, ev)

# ---------- SALES: SA2 the bonus depends on revenue in the wrong period ----------
# early = the rep's last-quarter goods shipped after year end (free, from screens.py -> cutoff.json)
# shortcut: assumes a quarterly incentive period matching the last fiscal quarter; widen if a statement's period differs
cutoff = json.loads((D / "cutoff.json").read_text(encoding="utf-8")) if (D / "cutoff.json").exists() else {}
NO_SHIP = r"(?i)not picked|no stock is allocated|has not arrived|build is not finished|not been through final test|nothing can ship|dispatch will be next year|earliest dispatch is in"
told_no_ship = {to.strip() for _, _, x in by_kind["entry_correspondence"]  # people told in writing that the goods could not ship
                for to, body in re.findall(r"\nTo: \| ([^\n(]+)[^\n]*\nSubject: \| [^\n]+\n([^\n]+)", x) if re.search(NO_SHIP, body)}
inv_entry = {}  # customer invoice number -> its sales entry (from received dispatch records)
for e, m in entry_docs.items():
    for f, d in m.items():
        if f.startswith("dispatch_record") and d in docs:
            n = (re.search(r"\nCustomer invoice,([^\n]+)", docs[d][1]) or [0, ""])[1].strip()
            if n:
                inv_entry[n] = e
for did, fn, t in by_kind["incentive_statement"]:
    rep = (re.search(r"\nEmployee,([^\n]+)", t) or [0, ""])[1].strip()
    rows = csv_rows(t, "Period,Prior year booked")
    if not rep or not rows:
        continue
    num = lambda k: float(re.sub(r"[^\d.]", "", rows[0].get(k) or "") or 0)  # "-" / blank = 0
    target, booked, payout, credited = num("Target"), num("Booked"), num("Payout"), num("Credited after the period")
    if target <= 0:  # no target, no plan to game
        continue
    early = cutoff.get(rep, {})
    adj = booked - credited - early.get("amount", 0)
    cred = csv_rows(t, "Period,Invoice,Net amount,Credit note journal")  # the statement lists the invoices credited after the period
    cite = early.get("entries", []) + [inv_entry[r["Invoice"]] for r in cred if r.get("Invoice") in inv_entry] \
        + [r["Credit note journal"] for r in cred if (r.get("Credit note journal") or "").startswith("GJ-")]
    # credited after the period = the sale was reversed; billed-then-shipped is a logged release POL-REV permits,
    # so timing alone is accusation-grade only when the rep had been told the goods could not ship
    reversed, knew = credited > 0 and booked - credited < target, rep in told_no_ship
    if payout > 0 and adj < target and (reversed or (early.get("amount", 0) and knew)):
        for e in list(dict.fromkeys(cite))[:40] or [""]:
            F(rep, "RED", "SA2 bonus paid although booked revenue minus early-billed and later-credited sales is below target", e,
              f"booked {booked:,.0f} - credited {credited:,.0f} - shipped after year end {early.get('amount', 0):,.0f} = {adj:,.0f} < target {target:,.0f}; payout {payout:,.0f}", [did])
    elif payout > 0 and adj < target:
        F(rep, "AMBER", "SA2a bonus depends on goods billed before shipment under a logged release (policy permits; no sign they knew)",
          early["entries"][0] if early.get("entries") else "", f"{early.get('amount', 0):,.0f} shipped after year end; booked {booked:,.0f} vs target {target:,.0f}", [did])
    elif early.get("amount", 0):
        F(rep, "AMBER", "SA1 billed before year end, shipped after (not bonus-critical)", early["entries"][0] if early.get("entries") else "",
          f"{early['amount']:,.0f} shipped after year end; booked {booked:,.0f} vs target {target:,.0f}", [did])

# ---------- SUP9: a supplier payment diverted (any route) to an account held by an employee's household ----------
own_payroll = {v["payroll_acct"]: n for n, v in people.items() if v.get("payroll_acct")}
for e, m in entry_docs.items():
    pi = next((docs[d][1] for f, d in m.items() if f.startswith("payment_instruction") and d in docs), "")
    vm = next((docs[d][1] for f, d in m.items() if f.startswith("vendor_master") and d in docs), "")
    acct = fld(pi, "Beneficiary account")
    master = (re.search(r"\n[^,\n]+,[^,\n]+,(ACCT-\d+),", vm) or [0, ""])[1]
    if not acct.startswith("ACCT-") or not master or acct == master:
        continue
    addr = norm(holders.get(acct, {}).get("address") or payees.get(acct, {}).get("address", ""))
    hname = holders.get(acct, {}).get("holder") or payees.get(acct, {}).get("name", "")
    linked = {n for n, _ in addr_owner.get(addr, set())} | {n for n, _ in hh_of.get(hname, set())} | ({own_payroll[acct]} if acct in own_payroll else set())
    corr = next((docs[d][1] for f, d in m.items() if f.startswith("entry_correspondence") and d in docs), "")
    ch = next((docs[d][1] for f, d in m.items() if f.startswith("entry_change_history") and d in docs), "")
    sup = (re.search(r"\n[^,\n]+,([^,\n]+),ACCT-", vm) or [0, ""])[1]
    ev = [d for f, d in m.items() if f.startswith(("payment_instruction", "payee_setup", "account_holder", "vendor_master", "entry_correspondence", "entry_change_history"))]
    for n in linked:
        pid = people.get(n, {}).get("pid", "")
        acted = pid and (f"{n} ({pid})" in corr or f"({pid})" in fld(pi, "Beneficiary account keyed manually by") or f"{n} ({pid}),{e}" in ch
                         or f"({pid}),GJ" in ch and "bank_ref" in ch or party_role.get(sup, {}).get(n))
        F(n, "RED" if acted else "AMBER", "SUP9 supplier payment diverted to an account held by this person's household" + ("" if acted else " (no act seen)"),
          e, f"{sup}: paid to {acct} ({hname}, {addr}) instead of the master account {master}", ev + ([people[n]["doc"]] if n in people else []))
    if not linked:  # household not known yet: the employees on the payment's thread (and who keyed it) are round-2 leads
        on_thread = set(re.findall(r"([A-Z][\w'-]+ [A-Z]\. [A-Z][\w'-]+) \(p-\d+\)", corr)) | {pid_name(fld(pi, "Beneficiary account keyed manually by"))[0]}
        for n in on_thread & set(by_name):
            F(n, "AMBER", "SUP9a supplier payment diverted from the vendor master account; on its thread (household not checked yet)", e,
              f"{sup}: paid to {acct} ({hname}) instead of the master account {master}", ev)

# ---------- PAY6 / PAY7: payroll changed by someone else (leaver reactivated, bank account switched) ----------
pid_name_of = {v["pid"]: n for n, v in people.items() if v.get("pid")}
paid_to = defaultdict(list)  # employee person ID -> [(entry, account, payslip doc)]
for did, fn, t in by_kind["payslip"]:
    who_pid = (re.search(r"(?i)Person ID\s*\|?\s*\n?\s*(p-\d+)", t) or [0, ""])[1]  # PDF payslips print labels in capitals
    a = (re.search(r"(?i)Paid to account\s*\|?\s*\n?\s*(ACCT-\d+)", t) or [0, ""])[1]
    e = next((x for x, mm in entry_docs.items() if did in mm.values()), "")
    if who_pid and a:
        paid_to[who_pid].append((e, a, did))
seen_changes = set()
for e, m in entry_docs.items():
    ch = next((docs[d][1] for f, d in m.items() if f.startswith("entry_change_history") and d in docs), "")
    for when, actor, apid, emp, field, old, new in re.findall(r"\n([^,\n]+),([^,\n(]+) \((p-\d+)\),(p-\d+),people,(payroll_status|payroll_bank_ref),([^,\n]*),([^,\n]*)", ch):
        actor, key = actor.strip(), (apid, emp, field, new)
        if apid == emp or key in seen_changes:
            continue
        seen_changes.add(key)
        hh = {norm(people.get(actor, {}).get("home", ""))} | {norm(a) for _, _, a in people.get(actor, {}).get("household", [])}
        hhn = {hn for hn, _, _ in people.get(actor, {}).get("household", [])}
        accts = [new] if field == "payroll_bank_ref" else [a for _, a, _ in paid_to.get(emp, [])]
        hit = [a for a in accts if a in own_accts.get(actor, set()) or norm(holders.get(a, {}).get("address", "")) in hh - {""}
               or holders.get(a, {}).get("holder") in hhn]
        rule = "PAY6 reactivated a leaver on payroll" if field == "payroll_status" else "PAY7 switched another employee's payroll account"
        cite = [d for f, d in m.items() if f.startswith("entry_change_history")] + [holders[a]["doc"] for a in hit if a in holders]
        F(actor, "RED" if hit else "AMBER", rule + (" and the pay lands in their own household's account" if hit else ""), e,
          f"{pid_name_of.get(emp, emp)}: {field} {old} -> {new} on {when}" + (f"; paid to {hit}" if hit else ""), cite)

# ---------- SA3: billing released although the order thread says the goods could not ship (act evidence) ----------
for e, m in entry_docs.items():
    ch = next((docs[d][1] for f, d in m.items() if f.startswith("entry_change_history") and d in docs), "")
    corr = next((docs[d][1] for f, d in m.items() if f.startswith("entry_correspondence") and d in docs), "")
    rel = re.findall(r"\n[^,\n]+,([^,\n(]+) \((p-\d+)\),[^,\n]+,sales,release_hold,", ch)
    if rel and re.search(NO_SHIP, corr):
        cite = [d for f, d in m.items() if f.startswith(("entry_change_history", "entry_correspondence", "sales_order", "dispatch_record"))]
        for actor, _ in rel:
            F(actor.strip(), "AMBER", "SA3 released billing after being told the goods could not ship", e, "release_hold changed; thread: goods could not ship", cite)
    elif rel and re.search(r"(?i)carrier missed", corr):
        for actor, _ in rel:
            F(actor.strip(), "GREEN", "SA4c shipment slipped for a carrier delay (documented)", e, "carrier missed the collection", [])

# ---------- CAPITALISATION: CAP1 services moved into property and equipment decided the approver's profit bonus ----------
# POL-CAP: services are expensed. Quarter totals come free from the ledger (screens.py -> capex.json); the act comes from a
# received journal voucher (approved by override / approval recorded by them / prepared and approved themselves).
SERVICES_RX = r"(?i)contractor|professional|maintenance|freight|software|office"
capex = json.loads((D / "capex.json").read_text(encoding="utf-8")) if (D / "capex.json").exists() else {}
num = lambda v: float(re.sub(r"[^\d.]", "", str(v or "")) or 0)  # "-" / blank = 0
profit_plans, site_plans = defaultdict(dict), defaultdict(dict)  # person -> {period: (target, result, payout, doc)}
for did, fn, t in by_kind["bonus_plan_statement"]:
    who = (re.search(r"\nEmployee,([^\n]+)", t) or [0, ""])[1].strip()
    for r in csv_rows(t, "Plan,Period,Target,"):
        res_col = next((k for k in r if k.startswith(("Result for the period", "Site's net stock count variance"))), None)
        if res_col:
            (profit_plans if res_col.startswith("Result") else site_plans)[who][r["Period"]] = (num(r["Target"]), num(r[res_col]), num(r["Payout"]), did)
cap_acts = defaultdict(list)  # person -> [(entry, voucher doc)]
for did, fn, t in by_kind["journal_voucher"]:
    purpose = (re.search(r"\nPurpose,([^\n]+)", t) or [0, ""])[1]
    if "to property and equipment" not in purpose or not re.search(SERVICES_RX, purpose):
        continue
    g = lambda lab: pid_name((re.search(rf"\n{lab},([^\n]+)", t) or [0, ""])[1])[0]
    prep, appr, rec, route = g("Prepared by"), g("Approved by"), g("Approval recorded by"), (re.search(r"\nApproval route,([^\n]+)", t) or [0, ""])[1]
    e = (re.search(r"\nJournal entry,([^\n]+)", t) or [0, ""])[1]
    # an override recorded by someone else is the recorder's act, not the named approver's
    for who in {appr if route.strip() == "override" and rec in ("", "None recorded", appr) else "", rec, prep if prep and prep == appr else ""} - {""}:
        cap_acts[who].append((e, did))
for who, per in profit_plans.items():
    if who not in cap_acts:
        continue
    for q, (target, result, payout, pdid) in sorted(per.items()):
        c = capex.get(q)
        if not c or payout <= 0:
            continue
        mine = sorted(e for e, v in c["entries"].items() if who in (v["approver"], v["preparer"]))
        if result - c["services_in"] < target and mine:
            for e in mine[:40]:
                F(who, "RED", "CAP1 services moved into property and equipment decided their profit bonus", e,
                  f"{q}: result {result:,.0f} - services capitalised {c['services_in']:,.0f} = {result - c['services_in']:,.0f} < target {target:,.0f}; payout {payout:,.2f}",
                  [pdid] + [d for _, d in cap_acts[who]][:4])
        elif mine:
            F(who, "AMBER", "CAP1a moved services into property and equipment (bonus not dependent)", mine[0], f"{q}: {len(mine)} transfers", [pdid])

# ---------- STOCK COUNTS: K1 a count raised with figures supplied by someone whose bonus rides on the site's stock result ----------
for e, m in entry_docs.items():
    ch = next((docs[d][1] for f, d in m.items() if f.startswith("entry_change_history") and d in docs), "")
    corr = next((docs[d][1] for f, d in m.items() if f.startswith("entry_correspondence") and d in docs), "")
    raised = [(it, int(o), int(n)) for it, o, n in re.findall(r"stock_counts,counted_quantity,(\S+): (\d+),\S+: (\d+)", ch) if int(n) > int(o)]
    msgs = re.split(r"\nFrom: \| ", corr)[1:]
    for item, old, new in raised:
        src = next((pid_name(msg.split("\n", 1)[0])[0] for msg in msgs if re.search(rf"{re.escape(item)}\D{{1,3}}{new}\b", msg)), "")
        explained = re.search(rf"(?i){re.escape(item)}[^\n]*(corrects the book quantity|confirmation \S+ (?:is )?attached)", corr)
        bonus = next(((p, v) for p, per in site_plans.items() if p == src for v in per.values() if v[2] > 0), None)
        cdocs = [d for f, d in m.items() if f.startswith(("stock_count_sheet", "entry_change_history", "entry_correspondence"))]
        if explained:
            F(src or "unknown", "GREEN", "K3 count change explained on file (unit of measure / third-party confirmation)", e, f"{item}: {old} -> {new}", cdocs)
        elif src and bonus:
            F(src, "RED", "K1 count raised with figures they supplied, no count sheet on file, bonus on the site's stock result", e,
              f"{item}: counted {old} -> {new} on their figures; site stock bonus result {bonus[1][1]:,.0f} vs target {bonus[1][0]:,.0f}, payout {bonus[1][2]:,.2f}", cdocs + [bonus[1][3]])
        elif src:
            F(src, "AMBER", "K1a count raised with figures they supplied, no count sheet on file", e, f"{item}: {old} -> {new}", cdocs)

# ---------- output ----------
order = {"RED": 0, "AMBER": 1, "GREEN": 2}
by_person = defaultdict(list)
for f in findings:
    by_person[f[0]].append(f)
ranked = sorted(((p, fs) for p, fs in by_person.items() if p and p != "None recorded"),  # an empty 'entered by' is not a person
                key=lambda kv: (min(order[x[1]] for x in kv[1]), -sum(x[1] == "RED" for x in kv[1])))
# machine-readable verdicts for a harness / UI: person -> findings with the documents that support each
(D / "findings.json").write_text(json.dumps([{"person": p, "title": by_name.get(p, {}).get("Title", "not an employee"),
    "findings": [{"level": lvl, "rule": rule, "entry": ref, "fact": text, "documents": ds_} for _, lvl, rule, ref, text, ds_ in fs]}
    for p, fs in ranked], indent=1), encoding="utf-8")
for person, fs in ranked:
    if ONLY_PERSON and person != ONLY_PERSON:
        continue
    reds = sum(x[1] == "RED" for x in fs)
    ambers = sum(x[1] == "AMBER" for x in fs)
    greens = sum(x[1] == "GREEN" for x in fs)
    title = by_name.get(person, {}).get("Title", "not an employee")
    print(f"\n=== {person} [{title}]  RED {reds}  AMBER {ambers}  GREEN {greens}")
    shown = set()
    for _, lvl, rule, ref, text, ds_ in sorted(fs, key=lambda x: order[x[1]]):
        k = (rule, text)
        if k in shown:
            continue
        shown.add(k)
        print(f"  {lvl:5} {rule} | {ref} | {text} | docs {','.join(ds_)}")
