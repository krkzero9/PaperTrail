"""Deterministic rule engine over the cached PBC documents (no API calls).

Usage: python scripts/rules.py <dataset> [--person "Name"]
Parses every cached document into structured records, applies the rules in RULES.md, prints findings grouped by
implicated person (RED = accusation-grade fact, AMBER = lead, GREEN = innocent explanation that clears).

All client wording (labels, columns, record headers, values, phrases, ID / account / name / address formats, document
kinds) is read from scripts/field_aliases.json through scripts/docreader.py. The rule logic below uses internal field
names only. A self-check runs first: if a field every document of a kind must carry is never found, the labels seen
instead are printed and the exit code is 2, so a wording mismatch is never mistaken for "no findings".
"""
import json, re, sys
from collections import defaultdict
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
from docreader import (ACCT, ADDR, CUR, DATE, NAME, PID, _aliases, cells, fld, is_none, kind_of, observe, phrase,
                       pid_name, record_table, section, self_check, table_rows, val)

ds = sys.argv[1]
ONLY_PERSON = sys.argv[sys.argv.index("--person") + 1] if "--person" in sys.argv else None
D = ROOT / "data" / ds
norm = lambda a: re.sub(r"\s+", " ", re.sub(r"\s*[;,]\s*", "; ", a or "")).strip().lower()
num = lambda s: float(re.sub(r"[^\d.]", "", s or "0") or 0)

# ---------- load records (free) ----------
R = D / "records"
staff = {r["Person ID"]: r for r in record_table(R / "company" / "staff-directory.csv")}
by_name = {r["Name"]: r for r in staff.values()}
by_empno = {r["Employee no"]: r for r in staff.values()}
role_of_title = {r["Title"]: r["Role"] for r in record_table(R / "authority_matrix" / "all.csv")}
rights = defaultdict(set)
for r in record_table(R / "access_rights" / "all.csv"):
    rights[r["Role"]].add(r["Right"])
declared = defaultdict(list)  # person name -> [(supplier id, supplier, nature, filed on)]
for r in record_table(R / "disclosures" / "all.csv"):
    declared[pid_name(r["Employee"])[0]].append((r.get("Supplier ID", ""), r.get("Supplier", ""), r.get("Nature", ""), r.get("Filed on", "")))


def is_declared(person, entity):
    """An interest counts as declared if the register names the entity (supplier column or free text)."""
    return [x for x in declared.get(person, []) if entity and (x[1] == entity or entity.lower() in x[2].lower())]


suppliers = {r["Name"]: r for r in record_table(R / "company" / "supplier-list.csv")}

# ---------- load cached documents ----------
docs, entry_docs = {}, defaultdict(list)  # did -> (kind, filename, text);  entry -> [(kind, filename, did)]
for p in (D / "pbc").glob("*.json"):
    j = json.loads(p.read_text())
    for d in j["documents"]:
        f = D / "docs_text" / f"{d['document_id']}.txt"
        if f.exists():
            t = f.read_text(encoding="utf-8")
            k = kind_of(d["filename"], t)
            if d["document_id"] not in docs:
                observe(k, t)
            docs[d["document_id"]] = (k, d["filename"], t)
            entry_docs[j["entry"]].append((k, d["filename"], d["document_id"]))
by_kind = defaultdict(list)
for did, (k, fn, t) in docs.items():
    by_kind[k].append((did, fn, t))


def first(entry, k):
    """(doc id, text) of the first document of kind k on an entry."""
    return next(((did, docs[did][2]) for kk, fn, did in entry_docs.get(entry, []) if kk == k), ("", ""))


def entry_of(did):
    return next((e for e, lst in entry_docs.items() if any(x[2] == did for x in lst)), "")


def goods_receipt(gr):
    """(receiver name, is goods, stores logged nothing) from a goods receipt, whatever its layout."""
    m = re.search(rf"({NAME.pattern})\s*\(({PID})\)", gr)
    receiver = m.group(1) if m else ""
    is_goods = any(val("goods", ln) for ln in gr.splitlines())
    log = [ln for ln in section(gr, "Stores log entry").splitlines() if ln.strip()]
    no_log = bool(log) and is_none(cells(log[0])[0])
    return receiver, is_goods, no_log


# ---------- structured records from documents ----------
people = {}       # name -> personnel record
for did, fn, t in by_kind["personnel_file"]:
    name = fld(t, "Employee")
    hh_sec = section(t, "Emergency contacts and household", "HR actions")
    hh = [tuple(c[:3]) for c in (cells(l) for l in hh_sec.splitlines()) if len(c) >= 3 and NAME.fullmatch(c[0])]
    hr = [tuple(c[:4]) for c in (cells(l) for l in section(t, "HR actions").splitlines())
          if len(c) >= 3 and re.fullmatch(DATE, c[1]) and not is_none(c[0])]
    people[name] = {"pid": fld(t, "Person ID"), "home": fld(t, "Home address"), "household": hh,
                    "payroll_acct": fld(t, "Payroll account"), "expense_acct": fld(t, "Expense reimbursement account"),
                    "hire": fld(t, "Hire date"), "leave": fld(t, "Leave date"), "hr": hr, "doc": did, "title": fld(t, "Title")}
hired = lambda p: any(val("hire", a[0]) or val("rehire", a[0]) for a in p["hr"])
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
    payees[fld(t, "Account")] = {"name": fld(t, "Payee name as keyed"), "address": fld(t, "Address as keyed"),
                                 "setup": fld(t, "Set up from"), "first": fld(t, "First payment"),
                                 "entered_by": fld(t, "Account entered on that payment by"), "doc": did}
old_payroll_accts = {}  # account -> (employee, changed on, doc)  accounts an employee moved AWAY from
for did, fn, t in by_kind["bank_change_history"]:
    who = fld(t, "Name")
    for r in table_rows(t, ["Changed on", "Old account", "New account"]):
        if ACCT.fullmatch(r["Old account"].strip()):
            old_payroll_accts[r["Old account"].strip()] = (who, r["Changed on"], did)
registry = {}
for did, fn, t in by_kind["registry_extract"]:
    ent = fld(t, "Entity")
    if not ent:  # some extracts print the label and value on one line without a separator
        m = re.search(r"(?im)^\s*(?:" + "|".join(map(re.escape, _aliases("labels", "Entity"))) + r")\s+([^\n]+)", t)
        ent = m.group(1).strip() if m else ""
    a = fld(t, "Registered address")
    if not a or not ADDR.search(a):
        after = re.split("(?i)" + "|".join(map(re.escape, _aliases("labels", "Registered address"))), t, maxsplit=1)
        found = ADDR.findall(after[1] if len(after) > 1 else t)
        a = found[0] if found else ""
    registry[ent] = {"people": sorted(set(NAME.findall(t))), "address": a, "doc": did}
vendors = {}
for did, fn, t in by_kind["vendor_master"]:
    for r in table_rows(t, ["Supplier ID", "Name"]):
        vendors[r["Name"]] = dict(r, doc=did)
bank_notices = []
for did, fn, t in by_kind["vendor_change_history"]:
    sup = fld(t, "Supplier")
    for r in table_rows(t, ["Effective on", "New remittance account", "Reason given"]):
        if not is_none(r["Effective on"]):
            bank_notices.append((sup, r["Effective on"], r["New remittance account"], r["Reason given"], did))


def canon(v):
    """Internal value name for a logged value (record type, field, action), else the value itself."""
    if phrase("approved as", v):
        return re.sub(re.escape(phrase("approved as", v)), "approved as", v, flags=re.I)
    from docreader import CFG
    return next((k for k in CFG["values"] if val(k, v)), v)


change_rows = []  # [at, who, record, type, field, old, new, doc]
seen = set()
for did, fn, t in by_kind["entry_change_history"]:
    for r in table_rows(t, ["Changed at", "Changed by", "Record", "Record type", "Field", "Old value", "New value"]):
        row = [r["Changed at"], r["Changed by"], r["Record"], canon(r["Record type"]), canon(r["Field"]), r["Old value"], canon(r["New value"])]
        if tuple(row) not in seen:
            seen.add(tuple(row)); change_rows.append(row + [did])
    ob = fld(t, "Supplier onboarded by")
    if ob and pid_name(ob)[1]:
        ent = fld(t, "Records").replace('"', "").split(", ")[-1]
        change_rows.append(["", ob, ent, "suppliers", "onboarded", "", "", did])
stmt_lines = []  # (entry, counterparty, account, paid out, paid in, doc)
for did, fn, t in by_kind["bank_statement"]:
    for r in table_rows(t, ["Date", "Journal entry", "Description"]):
        stmt_lines.append((r["Journal entry"], r.get("Counterparty", ""), r.get("Account", ""), r.get("Paid out", ""), r.get("Paid in", ""), did))

findings = []  # (person, level, rule, entry or record, text, [doc ids])
F = lambda *a: findings.append(a)

# ---------- PAYROLL ----------
created_by, _created = {}, {}
for at, who, rec, typ, field, old, new, did in change_rows:
    if typ == "people" and field == "record" and new == "created":
        _created[rec] = pid_name(who)[0]
suspect_emp = set()
for n, p in people.items():
    if p["pid"] in _created and not hired(p):
        suspect_emp.add(n); created_by[n] = _created[p["pid"]]
own_accts = defaultdict(set)  # employee -> accounts that are legitimately theirs (payroll / expense / former)
for n, p in people.items():
    own_accts[n] |= {p["payroll_acct"], p["expense_acct"]}
for a, (who, _, _) in old_payroll_accts.items():
    own_accts[who].add(a)
co_resident = lambda a, b: a in people and b in people and people[a]["home"] and norm(people[a]["home"]) == norm(people[b]["home"])
for did, fn, t in by_kind["payslip"]:
    empno = fld(t, "Employee number")
    emp = by_empno.get(empno, {}).get("Name") or fld(t, "Employee")
    acct = fld(t, "Paid to account")
    acct = (ACCT.search(acct) or ACCT.search(t) or [""])[0] if acct or ACCT.search(t) else ""
    entry = entry_of(did)
    h = holders.get(acct, {}).get("holder", "")
    if acct in old_payroll_accts and old_payroll_accts[acct][0] != emp:
        prev, when, bdoc = old_payroll_accts[acct]
        if emp in suspect_emp:
            F(prev, "RED", "PAY2 a record created without HR hire is paid into this person's former payroll account", entry,
              f"{emp} (record created by {created_by.get(emp)}, no HR hire) paid to {acct}, which {prev} moved away from on {when}", [did, bdoc])
        elif co_resident(emp, prev):
            F(prev, "GREEN", "PAY2g co-resident employees sharing an account", entry, f"{emp} and {prev} share a home address", [did])
        else:
            F(prev, "AMBER", "PAY2a pay goes into another employee's former account", entry, f"{emp} -> {acct} (left by {prev} on {when})", [did, bdoc])
    if h and h != emp and not is_none(h):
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
for at, who, rec, typ, field, old, new, did in change_rows:
    if typ == "people" and field == "record" and new == "created":
        p = next((n for n, v in people.items() if v["pid"] == rec), None)
        if p and not hired(people[p]):
            F(pid_name(who)[0], "AMBER", "PAY3 employee record created with no HR hire action", rec, f"created {p} on {at}", [did, people[p]["doc"]])
for n, p in people.items():
    acts = {a[0] for a in p["hr"]}
    if not is_none(p["leave"]) and any(val(k, a) for a in acts for k in ("accrued_leave_payout", "rehire", "resignation_withdrawn")):
        F(n, "GREEN", "PAY5 pay after leaving is explained by an HR action", p["pid"], f"HR actions {sorted(acts)}", [p["doc"]])

# ---------- WIRES / PAYEES ----------
party_role = defaultdict(lambda: defaultdict(set))  # party -> employee name -> {roles}
party_entries = defaultdict(set)
for e in entry_docs:
    party = ""
    _, po = first(e, "purchase_order")
    if po:
        party = fld(po, "Supplier")
        req = NAME.search(fld(po, "Requested by"))
        if req:
            party_role[party][req.group(1)].add("requested the order")
    _, gr = first(e, "goods_receipt")
    if gr and party:
        rec, is_goods, no_log = goods_receipt(gr)
        if rec:
            party_role[party][rec].add("signed the receipt" + (" (no stores log)" if is_goods and no_log else ""))
    _, ap = first(e, "approval_record")
    if ap and party:
        a = pid_name(fld(ap, "Approved by"))[0]
        if a:
            party_role[party][a].add("approved the invoice")
    _, jv = first(e, "journal_voucher")
    if jv:
        _, ps = first(e, "payee_setup")
        names = re.findall(r"\b((?:[A-Z][A-Za-z&'.-]+\s){1,5}[A-Z][A-Za-z&'.-]+)\b", fld(jv, "Purpose"))
        party = party or fld(ps, "Payee name as keyed") or (max(names, key=len) if names else "")
        for lab, role in (("Prepared by", "prepared the wire"), ("Approved by", "approved the wire")):
            who = pid_name(fld(jv, lab))[0]
            if who and party:
                party_role[party][who].add(role)
    _, ch = first(e, "entry_change_history")
    ob = fld(ch, "Supplier onboarded by") if ch else ""
    if ob and party:
        party_role[party][pid_name(ob)[0]].add("brought the supplier in")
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
    elif roles and not txn_roles:  # only brought the supplier in, no role in its transactions: report, do not accuse
        F(n, "AMBER", "SUP7a undeclared link; brought the supplier in but no role in its transactions", party, f"{link}; roles: {sorted(roles)}", ds_)
    elif roles:
        F(n, "RED", "SUP7 undeclared link to an outside party AND a role in its transactions", party,
          f"{link}; roles: {sorted(roles)}; entries seen {len(party_entries.get(party, ()))}", ds_)
    else:
        F(n, "AMBER", "SUP8 undeclared link to an outside party but no role seen in its transactions", party, link, ds_)


# WIR5: an outside payee is paid into an account that is, or was, an employee's own payroll account.
for acct, p in payees.items():
    owner = old_payroll_accts.get(acct, (None,))[0] or next((n for n, v in people.items() if v["payroll_acct"] == acct), None)
    if not owner or p["name"] in by_name or p["name"] == owner or is_none(p["name"]):
        continue
    roles = party_role.get(p["name"], {}).get(owner, set())
    ev = [p["doc"]] + ([old_payroll_accts[acct][2]] if acct in old_payroll_accts else []) + ([people[owner]["doc"]] if owner in people else [])
    if is_declared(owner, p["name"]):
        F(owner, "GREEN", "WIR5g payee paid into own former payroll account, interest DECLARED", p["name"], f"{acct}", ev)
    elif roles & {"prepared the wire", "approved the wire", "requested the order", "signed the receipt (no stores log)"}:
        F(owner, "RED", "WIR5 payee paid into this person's own (former) payroll account, and they handled the payments", p["name"],
          f"{p['name']} paid into {acct} (payroll account of {owner}); roles: {sorted(roles)}; entries seen {len(party_entries.get(p['name'], ()))}", ev)
    else:
        F(owner, "AMBER", "WIR5a payee paid into this person's (former) payroll account, no role seen", p["name"], f"{acct}", ev)

for acct, p in payees.items():
    if p["name"] in by_name:
        continue
    for n, how in addr_owner.get(norm(p["address"]), set()):
        if acct in own_accts[n]:  # the employee's own reimbursement / payroll account in a household member's name
            F(n, "GREEN", "WIR1g own reimbursement/payroll account held in a household member's name", p["first"], f"{acct} held by {p['name']}", [p["doc"]])
            continue
        if pid_name(p["entered_by"])[0] == n:  # keyed the account of a payee at their own address themselves
            F(n, "RED", "WIR1 keyed a payee's bank account at their own home/household address", p["first"],
              f"payee {p['name']} ({acct}) keyed at {p['address']} = {how} {n}", [p["doc"], people[n]["doc"]])
        else:
            linked_case(n, p["name"], f"payee {p['name']} ({acct}) at {p['address']} = {how} {n}", [p["doc"], people[n]["doc"]])
    reg = registry.get(p["name"])
    if reg and reg["address"] and p["address"] and not is_none(p["address"]) and norm(reg["address"]) != norm(p["address"]):
        F(pid_name(p["entered_by"])[0] or p["name"], "AMBER", "WIR3 keyed payee address differs from its registered address", p["first"],
          f"{p['name']}: keyed {p['address']} vs registry {reg['address']}, entered by {p['entered_by']}", [p["doc"], reg["doc"]])
for at, who, rec, typ, field, old, new, did in change_rows:
    if typ == "manual_journals" and field == "approval" and "approved as" in new.lower():
        actor_pid = pid_name(who)[1]
        if actor_pid and actor_pid not in new:
            F(pid_name(who)[0], "RED", "WIR2 recorded a journal approval in someone else's name", rec, f"{who}: {old} -> {new}", [did])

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
        elif phrase("factoring", reason + " " + h):
            F(filer or sup, "GREEN", "SUP1g supplier receivables assigned to a factor (documented)", sup, f"{sup} -> {h} ({reason})", [did])
        else:
            F(filer or sup, "AMBER", "SUP1a supplier bank details changed to an account held by someone else", sup,
              f"{sup} remittance -> {acct} held by {h} on {when} (filed by {filer or '?'}; reason '{reason}')", [did, holders[acct]["doc"]])
    if len(acct_suppliers[acct]) > 1:
        F(filer or sup, "RED", "SUP2 two suppliers redirected to the same bank account", sup, f"{acct}: {sorted(acct_suppliers[acct])}", [did])
for e, cp, acct, out, inn, did in stmt_lines:
    v = vendors.get(cp)
    if v and not is_none(out) and acct and acct != v.get("Remittance account"):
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
for at, who, rec, typ, field, old, new, did in change_rows:
    if typ == "suppliers" and field == "onboarded":
        name, pid = pid_name(who)
        role = role_of_title.get(staff.get(pid, {}).get("Title", ""), "?")
        if not ({"request supplier onboarding", "maintain supplier master"} & rights[role]):
            F(name, "AMBER", "SUP6 brought in a supplier without the access right to request onboarding", rec, f"{who} [{role}]", [did])

# ---------- AP ----------
for e in entry_docs:
    vdid, v = first(e, "ap_voucher")
    if v and val("overridden", fld(v, "Duplicate check result")):
        by = fld(v, "Duplicate check overridden by")
        _, corr = first(e, "entry_correspondence")
        explained = bool(phrase("override_explained", corr))
        F(pid_name(by)[0], "GREEN" if explained else "AMBER", "AP1 duplicate check overridden" + (" WITH documented reason" if explained else " with no documented reason"),
          e, f"overridden by {by}", [vdid])
    gdid, gr = first(e, "goods_receipt")
    _, po = first(e, "purchase_order")
    if gr and po:
        rec, is_goods, no_log = goods_receipt(gr)
        req = NAME.search(fld(po, "Requested by"))
        if is_goods and no_log and req and rec == req.group(1):
            F(rec, "AMBER", "AP2 requester also signed for the goods and stores logged nothing", e, f"requested and received by {rec}", [gdid])
    _, pi = first(e, "payment_instruction")
    keyed = fld(pi, "Beneficiary account keyed manually by") if pi else ""
    if keyed and not is_none(keyed):
        F(pid_name(keyed)[0], "AMBER", "AP3 payment beneficiary account keyed manually", e, f"keyed by {keyed}", [])

# ---------- EXPENSES ----------
for did, fn, t in by_kind["claim_form"]:
    who = fld(t, "Claimant")
    acct = fld(t, "Reimbursed to account")
    h = holders.get(acct, {}).get("holder", "")
    e = entry_of(did)
    if h and h != who:
        own = acct in own_accts.get(who, set()) or any(hn == h for hn, _, _ in people.get(who, {}).get("household", []))
        F(who, "GREEN" if own else "AMBER", "EXP1 reimbursement paid to an account held by someone else" + (" (own household account)" if own else ""),
          e, f"{acct} held by {h}", [did])
    lines = {r.get("Line", str(i + 1)): r for i, r in enumerate(table_rows(t, ["Line", "Claimed"]))}
    receipts = [(fn2, d2) for k2, fn2, d2 in entry_docs.get(e, []) if k2 == "expense_receipt"]
    for i, (fn2, d2) in enumerate(sorted(receipts)):
        rt = docs[d2][2]
        if rt.startswith("[."):  # image or scanned PDF with no text layer: not checked here (RULES.md E2)
            continue
        mm = re.search(r"\.(\d+)\.\w+$", fn2)
        line = lines.get(mm.group(1) if mm else str(i + 1))
        tot = re.search(rf"(?i)\btotal\b[^\d\n]{{0,25}}?(?:{CUR})?\s*([\d][\d,]*\.\d\d)", rt)
        if tot and line and num(line["Claimed"]) - num(tot.group(1)) > 0.01:
            F(who, "RED", "EXP2 claimed more than the receipt shows", e,
              f"line {line.get('Line', '?')} {line.get('Merchant', '').strip()}: claimed {line['Claimed']} vs receipt {tot.group(1)}", [did, d2])

# ---------- output ----------
problems = self_check()
if problems:
    print("SELF-CHECK FAILED: some required fields were never found. Add the client's wording to scripts/field_aliases.json:")
    for p in problems:
        print("  -", p)
order = {"RED": 0, "AMBER": 1, "GREEN": 2}
by_person = defaultdict(list)
for f in findings:
    by_person[f[0]].append(f)
ranked = sorted(by_person.items(), key=lambda kv: (min(order[x[1]] for x in kv[1]), -sum(x[1] == "RED" for x in kv[1])))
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
sys.exit(2 if problems else 0)
