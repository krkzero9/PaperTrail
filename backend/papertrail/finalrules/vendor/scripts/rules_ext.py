"""Additional document rules over the cached PBC documents (no API calls). Adds to RULES.md section 6; rules.py is untouched.

Usage: python scripts/rules_ext.py <dataset>
Prints findings grouped by person (same layout as rules.py) and writes analysis/out/<ds>/doc_findings_ext.json.

  SA2  RED    A rep was paid a payout for a period although booked revenue minus invoices credited after the period
              (and invoices billed before shipment that shipped after it, when listed) is below target.        (RULES 6.6)
  SA2g GREEN  No payout, or the adjusted booked revenue still meets target.
  SA1  AMBER  Billing released by an override after the customer's advance-billing contract had ended.        (RULES 6.6)
  OWN1 RED    The payee company's registry lists, as owner or officer, the employee who prepared the payment or keyed
              the payee account; the interest is not declared. Money trail (+10) and act (+5) on the same entry.
  OWN1g GREEN Same, but the interest is declared in the disclosures register.
  DIV1 AMBER  A supplier payment went to an account that is not the supplier's remittance account in the vendor
              master. Names whoever keyed that account and whoever requested the order: their payslip (round 2) shows
              whether the account or its address belongs to their household.
All wording comes from scripts/field_aliases.json ("rules_ext"). The self-check reports what was parsed.
"""
import csv, io, json, re, sys
import pandas as pd
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
ds = sys.argv[1]
D = ROOT / "data" / ds
OUT = ROOT / "analysis" / "out" / ds
OUT.mkdir(parents=True, exist_ok=True)
W = json.loads((ROOT / "scripts" / "field_aliases.json").read_text(encoding="utf-8"))["rules_ext"]
low = lambda s: (s or "").strip().lower()
none = lambda s: low(s) in W["none_words"]
PID = re.compile(r"\(?(p-\d+)\)?")


def num(s):
    s = re.sub(r"[^\d.\-]", "", s or "")
    return float(s) if s not in ("", "-", ".") else 0.0


def col(header, key):
    h = [low(x) for x in header]
    return next((h.index(a) for a in W[key] if a in h), None)


def getv(text, key):
    """Value of a labelled field in any of the layouts seen: 'Label: v', 'Label,v', 'Label | v', 'Label' newline 'v'."""
    lines = [l.strip() for l in text.splitlines()]
    for i, l in enumerate(lines):
        ll = low(l)
        for a in W[key]:
            if ll == a and i + 1 < len(lines):
                return lines[i + 1]
            for sep in (":", ",", "|"):
                if ll.startswith(a + sep) or ll.startswith(a + " " + sep):
                    return l.split(sep, 1)[1].strip().strip('"')
    return ""


def table(path):
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    i = next((k for k, l in enumerate(lines) if not l.strip()), -1) + 1
    return list(csv.DictReader(io.StringIO("\n".join(lines[i:]))))


staff = {r.get("Name"): r for r in table(D / "records" / "company" / "staff-directory.csv")}
pid_of = {n: r.get("Person ID") for n, r in staff.items()}
disclosed = " ".join(" ".join(r.values()) for r in table(D / "records" / "disclosures" / "all.csv")).lower()

docs, bundle = {}, {}  # document_id -> (filename, text, entries);  entry -> [document_id]
for p in (D / "pbc").glob("*.json"):
    j = json.loads(p.read_text())
    for d in j["documents"]:
        t = D / "docs_text" / f"{d['document_id']}.txt"
        if t.exists():
            fn, txt, ents = docs.get(d["document_id"], (d["filename"], t.read_text(encoding="utf-8"), set()))
            ents.add(j["entry"]); docs[d["document_id"]] = (fn, txt, ents)
            bundle.setdefault(j["entry"], []).append(d["document_id"])
kind = lambda fn: fn.split("-")[0].replace("_", " ").lower()
is_kind = lambda fn, key: any(kind(fn).startswith(k.replace("_", " ")) for k in W[key])
of_kind = lambda entry, key: [(did, docs[did][1]) for did in bundle.get(entry, []) if is_kind(docs[did][0], key)]

findings, stats = [], {"incentive statements": 0, "unreadable incentive statements": 0, "registry extracts": 0,
                       "supplier payments compared with vendor master": 0}


def F(person, level, code, rule, entries, detail, dids):
    if person not in staff:  # a name cut by a line break in a PDF: complete it only when exactly one employee matches
        m = [n for n in staff if n and person and n.startswith(person.strip())]
        person = m[0] if len(m) == 1 else person
    findings.append({"person": person, "pid": pid_of.get(person) or (PID.search(person or "") or [None, None])[1],
                     "level": level, "code": code, "rule": rule, "entries": sorted(entries), "detail": detail, "docs": list(dids)})


_ledger = None


def ledger():
    global _ledger
    if _ledger is None:
        _ledger = pd.read_csv(D / "ledger.csv", dtype=str)
        _ledger.columns = [c.lower() for c in _ledger.columns]
    return _ledger


_stock_back = None


def stock_back_journals():
    """Journal entries that debit inventory (goods back in stock), e.g. return credit notes."""
    global _stock_back
    if _stock_back is None:
        lg = ledger()
        inv = lg[lg["account"].str.contains(W.get("inventory_account", r"(?i)inventory(?! adj)"), case=False, na=False)]
        _stock_back = set(inv[pd.to_numeric(inv["debit"], errors="coerce").fillna(0) > 0]["entry number"])
    return _stock_back


# ---------------- SA2 ----------------
for did, (fn, txt, ents) in docs.items():
    if not is_kind(fn, "incentive_doc_kinds"):
        continue
    meta = dict(r[:2] for r in csv.reader(io.StringIO(txt)) if len(r) >= 2 and r[0] and not r[0][0].isdigit())
    who = meta.get("Employee", "?")
    rows = list(csv.reader(io.StringIO(txt)))
    hdr_i = next((i for i, r in enumerate(rows) if col(r, "col_target") is not None and col(r, "col_payout") is not None), None)
    if hdr_i is None:
        stats["unreadable incentive statements"] += 1; continue
    stats["incentive statements"] += 1
    c = {k: col(rows[hdr_i], k) for k in ("col_period", "col_target", "col_booked", "col_payout", "col_paid_in",
                                           "col_credited_after", "col_billed_unshipped")}
    credited = [r[1] for r in rows[hdr_i + 1:] if len(r) > 1 and re.match(r"[A-Z]+-\w", r[1] or "")]
    for r in rows[hdr_i + 1:]:
        if not r or len(r) <= c["col_payout"] or not re.search(r"\d", r[c["col_target"]] or ""):
            break
        g = lambda k: r[c[k]] if c[k] is not None and c[k] < len(r) else ""
        target, booked, payout = num(g("col_target")), num(g("col_booked")), num(g("col_payout"))
        # SA4: a credit note that brings the goods back into stock is a genuine return, not a reversed sale. Only credits
        # with no stock returned count against the target (credit-note journals listed on the statement, checked in the ledger).
        cn_rows = re.findall(r"^[^,\n]*,[A-Z]+-[\w-]+,([\d.]+),([A-Z]{2}-\d{4}-\d+)", txt, re.M)
        returned = sum(float(a) for a, j in cn_rows if j in stock_back_journals())
        credited = num(g("col_credited_after")) - returned
        adj = booked - credited - num(g("col_billed_unshipped"))
        line = (f"{g('col_period')}: target {target:,.2f}, booked {booked:,.2f}, credited after {credited:,.2f} (+ {returned:,.2f} genuine returns ignored), "
                f"billed-unshipped {num(g('col_billed_unshipped')):,.2f} -> adjusted {adj:,.2f}; payout {payout:,.2f} paid in {g('col_paid_in')}")
        paid_in = [e for e in re.findall(r"[A-Z]{2}-\d{4}-\d+", g("col_paid_in"))]
        if payout > 0 and adj < target:
            F(who, "RED", "SA2", "payout made although adjusted booked revenue is below target", set(ents) | set(paid_in), line, [did])
        else:
            F(who, "GREEN", "SA2g", "no payout, or target met after adjustments", ents, line, [did])

# ---------------- SA1 ----------------
for did, (fn, txt, ents) in docs.items():
    if not is_kind(fn, "sales_order_kinds"):
        continue
    rep, over = getv(txt, "label_rep"), getv(txt, "label_release_override")
    if not over or none(over):
        continue
    contract = next((t for e in ents for _, t in of_kind(e, "contract_kinds")), "")
    ends = re.findall(r"\|\s*(\d{4}-\d{2}-\d{2})\s*\|\s*[\d,.]+\s*$", contract, re.M)
    if any(w in low(contract) for w in W["advance_billing_words"]) and ends:
        F(re.sub(r"\s*\(p-\d+\)", "", rep) or "?", "AMBER", "SA1", "billing released by override after the advance-billing contract ended",
          ents, f"released by {over}; contract term ended {max(ends)}", [did])

# ---------------- OWN1 ----------------
heads = W["registry_people_headings"]
for entry in bundle:
    regs = of_kind(entry, "registry_kinds")
    if not regs:
        continue
    actors = {}
    for did, t in of_kind(entry, "journal_voucher_kinds"):
        v = getv(t, "label_prepared_by")
        if v and not none(v): actors[re.sub(r"\s*\(p-\d+\)", "", v)] = ("prepared the payment", did)
    for did, t in of_kind(entry, "payee_setup_kinds"):
        v = getv(t, "label_entered_by")
        if v and not none(v): actors.setdefault(re.sub(r"\s*\(p-\d+\)", "", v), ("keyed the payee account", did))
    for rdid, rt in regs:
        stats["registry extracts"] += 1
        lines = rt.splitlines()
        people, on = set(), False
        for l in lines:
            if low(l) in heads:
                on = True; continue
            if on and "|" in l:
                nm = l.split("|")[0].strip()
                if nm and low(nm) != "name": people.add(nm)
        ent = next((l.split("|", 1)[1].strip() for l in lines if low(l).startswith("entity |")), "")
        for person, (act, adid) in actors.items():
            if person in people and person in staff:
                if low(ent) and low(ent) in disclosed and low(person) in disclosed:
                    F(person, "GREEN", "OWN1g", "owns or runs the payee but the interest is declared", [entry], ent, [rdid, adid])
                else:
                    F(person, "RED", "OWN1", f"{act} to a company the registry lists them as owner/officer of (undeclared)",
                      [entry], f"payee {ent or '?'}: {person} named in the registry extract; {act}", [rdid, adid])

# ---------------- DIV1 ----------------
for entry in bundle:
    vm = of_kind(entry, "vendor_master_kinds")
    pis = of_kind(entry, "payment_instruction_kinds")
    if not vm or not pis:
        continue
    rows = list(csv.reader(io.StringIO(vm[0][1])))
    hi = next((i for i, r in enumerate(rows) if col(r, "col_remittance_account") is not None), None)
    if hi is None or hi + 1 >= len(rows):
        continue
    master = rows[hi + 1][col(rows[hi], "col_remittance_account")].strip()
    requester = next((getv(t, "label_requested_by") for _, t in of_kind(entry, "purchase_order_kinds")), "")
    for pdid, pt in pis:
        stats["supplier payments compared with vendor master"] += 1
        ben, keyer = getv(pt, "label_beneficiary_account"), getv(pt, "label_keyed_by")
        je = getv(pt, "journal entry") if False else (re.search(r"[A-Z]{2}-\d{4}-\d+", pt.split("Journal entry", 1)[-1]) or [None])[0]
        if ben and master and ben != master:
            ents = {entry} | ({je} if je else set())
            detail = f"paid to {ben}, vendor master account {master}"
            for who, role in ((keyer, "keyed the beneficiary account"), (requester, "requested the order")):
                if who and not none(who):
                    F(re.sub(r"\s*\(p-\d+\)", "", who), "AMBER", "DIV1", f"supplier paid to a non-master account; this person {role}",
                      ents, detail, [pdid, vm[0][0]])

# ---------------- DIV2: diverted payment lands with the requester's / keyer's household ----------------
# Personnel files (round 2 payslip bundles) give home address and household; payee setups give the account's keyed
# name and address. A DIV1 account whose keyed name or address is that person's home or household is a money trail.
homes = {}
for did, (fn, txt, ents) in docs.items():
    if not fn.lower().startswith("personnel_file"):
        continue
    lines = [l.strip() for l in txt.splitlines()]
    name, home = getv(txt, "label_employee_name"), getv(txt, "label_home_address")
    hh = [(r.split("|")[0].strip(), r.split("|")[1].strip(), r.split("|")[2].strip()) for r in lines if r.count("|") == 2
          and not low(r).startswith("contact")]
    homes[name] = (home, hh, did)
payee_of = {}
for did, (fn, txt, ents) in docs.items():
    if is_kind(fn, "payee_setup_kinds"):
        acct = (re.search(r"ACCT-\d+", txt) or [None])[0]
        nm, ad = getv(txt, "label_payee_name"), getv(txt, "label_payee_address")
        if acct: payee_of[acct] = (nm, ad, did)
for f in [x for x in findings if x["code"] == "DIV1"]:
    acct = (re.search(r"paid to (ACCT-\d+)", f["detail"]) or [None, None])[1]
    if f["person"] in homes and acct in payee_of:
        home, hh, pdid = homes[f["person"]]
        nm, ad, sdid = payee_of[acct]
        link = ("their home address" if ad and ad == home else
                next((f"their {rel} {n}" for n, rel, a in hh if n == nm or (ad and a == ad)), None))
        if link:
            F(f["person"], "RED", "DIV2", "diverted supplier payment lands with this person's household", f["entries"],
              f"{acct} keyed as {nm}, {ad} = {link}; {f['rule'].split('; ')[-1]}", f["docs"] + [sdid, pdid])

# ---------------- bonus plans (stock-site plans and profit plans) ----------------
def plan_rows(txt, result_key):
    rows = list(csv.reader(io.StringIO(txt)))
    for i, r in enumerate(rows):
        h = [low(x) for x in r]
        rc = next((h.index(a) for a in W[result_key] if a in h), None)
        if rc is not None and "target" in h and "payout" in h:
            out = []
            for rr in rows[i + 1:]:
                if len(rr) <= max(rc, h.index("payout")) or not re.search(r"\d", rr[h.index("target")] or ""):
                    break
                out.append((rr[h.index("period")] if "period" in h else "", num(rr[h.index("target")]), num(rr[rc]), num(rr[h.index("payout")])))
            return out
    return []


site_plans, profit_plans = {}, {}
for did, (fn, txt, ents) in docs.items():
    if is_kind(fn, "bonus_plan_kinds"):
        who = next((r[1].strip() for r in csv.reader(io.StringIO(txt)) if len(r) > 1 and low(r[0]) == "employee"), "")
        if plan_rows(txt, "site_plan_result_cols"):
            site_plans[who] = (plan_rows(txt, "site_plan_result_cols"), did)
        if plan_rows(txt, "profit_plan_result_cols"):
            profit_plans[who] = (plan_rows(txt, "profit_plan_result_cols"), did)

# ---------------- K1 / K1a / K3: stock count raised after the tally (team rule, RULES section 7 of origin) ----------------
# A counted quantity raised after the tally on figures someone else supplied, with no explanation on file. RED when the
# supplier of the figures is paid a site stock bonus that the raise decided (result - raised value < target).
for entry in bundle:
    ch = "\n".join(t for _, t in of_kind(entry, "change_history_kinds"))
    raised = [(it, int(o), int(n)) for it, o, n in re.findall(W["count_field_pattern"], ch) if int(n) > int(o)]
    if not raised:
        continue
    corr = "\n".join(t for _, t in of_kind(entry, "correspondence_kinds"))
    sheet = "\n".join(t for _, t in of_kind(entry, "stock_count_sheet_kinds"))
    cost = {m.group(1): num(m.group(2)) for m in re.finditer(r"^(\S+) \|[^|\n]*\|[^|\n]*\|[^|\n]*\| ([\d.,]+) \|", sheet, re.M)}
    msgs = re.split(r"\nFrom: \| ", corr)[1:]
    cdids = [d for k in ("change_history_kinds", "correspondence_kinds", "stock_count_sheet_kinds") for d, _ in of_kind(entry, k)]
    value, src = 0.0, ""
    for item, old, new in raised:
        value += (new - old) * cost.get(item, 0)
        src = src or next((re.sub(r"\s*\(p-\d+\).*", "", m.split("\n", 1)[0]).strip() for m in msgs if re.search(rf"{re.escape(item)}\D{{1,3}}{new}\b", m)), "")
    if any(w in low(corr) for w in W["count_explained_words"]):
        F(src or "?", "GREEN", "K3", "count change explained on file (unit of measure / third-party confirmation)", [entry], "", cdids)
        continue
    plan = site_plans.get(src)
    hit = [(p, t, r, pay) for p, t, r, pay in (plan[0] if plan else []) if pay > 0 and r - value < t]
    if src and hit:
        p, t, r, pay = hit[0]
        F(src, "RED", "K1", "count raised on figures they supplied, no explanation on file; the raise decided their site stock bonus", [entry],
          f"raised value {value:,.0f}; site result {r:,.0f} - {value:,.0f} < target {t:,.0f}; payout {pay:,.2f}", cdids + [plan[1]])
    elif src:
        F(src, "AMBER", "K1a", "count raised on figures they supplied, no explanation on file", [entry], f"raised value {value:,.0f}", cdids)

# ---------------- CAP1 / CAP1a / C3: services capitalised decided the approver's profit bonus (team rule) ----------------
# POL-CAP: services are expensed; anything capitalised needs a capital request and an asset number. The act is the approval
# recorded by override, or preparing and approving one's own transfer. The quarter's services capitalised under that
# person's approval come from the ledger (free).
cap_vouchers = {}
for entry in bundle:
    for did, t in of_kind(entry, "journal_voucher_kinds"):
        purpose = getv(t, "label_purpose")
        if W["capitalisation_purpose"] not in low(purpose) or not re.search(W["capitalised_services_pattern"], purpose):
            continue
        reason, route = getv(t, "label_reason"), low(getv(t, "label_approval_route"))
        prep = re.sub(r"\s*\(p-\d+\)", "", getv(t, "label_prepared_by")); appr = re.sub(r"\s*\(p-\d+\)", "", getv(t, "label_approved_by"))
        rec = re.sub(r"\s*\(p-\d+\)", "", getv(t, "label_approval_recorded_by"))
        if any(w in low(reason) for w in W["capital_request_words"]) and not any(w in route for w in W["override_route_words"]):
            F(appr, "GREEN", "C3", "capitalisation with a capital request and asset numbers, normal approval", [entry], reason[:120], [did])
            continue
        actors = set()
        if any(w in route for w in W["override_route_words"]):
            actors.add(rec if rec and not none(rec) else appr)
        if prep and prep == appr:
            actors.add(prep)
        for a in actors - {""}:
            cap_vouchers.setdefault(a, []).append((entry, did))
if cap_vouchers:
    lg = pd.read_csv(D / "ledger.csv", dtype=str)
    lc = {c.lower(): c for c in lg.columns}
    fa = lg[lg[lc["account"]].str.contains(W.get("fixed_asset_account", "fixed asset|property and equipment"), case=False, na=False)
            & lg[lc["memo"]].str.lower().str.contains(W["capitalisation_purpose"], na=False)
            & lg[lc["memo"]].str.contains(W["capitalised_services_pattern"], na=False)].copy()
    fa["net"] = pd.to_numeric(fa[lc["debit"]], errors="coerce").fillna(0) - pd.to_numeric(fa[lc["credit"]], errors="coerce").fillna(0)
    fa["q"] = pd.to_datetime(fa[lc["posting date"]], format="mixed").dt.to_period("Q").astype(str).str.replace("Q", "-Q")
    for who, vs in cap_vouchers.items():
        plan = profit_plans.get(who)
        mine = fa[fa[lc["approver"]] == who]
        own = mine.groupby("q").net.sum()
        hits = [(p, t, r, pay) for p, t, r, pay in (plan[0] if plan else []) if pay > 0 and own.get(p, 0) > 0 and r - own.get(p, 0) < t]
        if hits:
            qs = [h[0] for h in hits]
            ents = sorted(set(mine[mine.q.isin(qs)][lc["entry number"]]) | {e for e, _ in vs})
            detail = "; ".join(f"{p}: result {r:,.0f} - own {own.get(p, 0):,.0f} < target {t:,.0f}, payout {pay:,.2f}" for p, t, r, pay in hits)
            F(who, "RED", "CAP1", "services capitalised under their own override/self approval decided their profit bonus", ents, detail,
              [d for _, d in vs][:6] + [plan[1]])
        else:
            F(who, "AMBER", "CAP1a", "services capitalised under their own override/self approval (bonus not decided)", [e for e, _ in vs], "", [d for _, d in vs][:4])

# ---------------- E6: the same receipt claimed on two claims of one person (team rule) ----------------
# Receipt numbers come from text receipts; image receipts have no text and are reported as "not checked" (read them by eye
# or OCR before anyone is cleared, RULES E2).
seen_rcpt, unread = {}, 0
for entry in bundle:
    claimant = next((re.sub(r"\s*\(p-\d+\)", "", getv(t, "label_claimant")) for _, t in of_kind(entry, "claim_form_kinds")), "")
    for did, t in of_kind(entry, "receipt_kinds"):
        rn = getv(t, "label_receipt_no")
        if not rn:
            unread += 1; continue
        seen_rcpt.setdefault((claimant, rn.split()[0]), []).append((entry, did))
for (claimant, rn), hits in seen_rcpt.items():
    ents = sorted({e for e, _ in hits})
    if claimant and len(ents) >= 2:
        F(claimant, "RED", "E6", "the same receipt claimed on two claims", ents, f"receipt {rn} on {', '.join(ents)}", [d for _, d in hits])
stats["receipts without text (check by eye/OCR)"] = unread

# ---------------- E1x: claim line above its receipt, for receipts in any text layout (PDF included) ----------------
# rules.py (EXP2) reads one receipt layout; this reads the total wherever it is ("Total | USD x" or "Total" then "USD x").
# Receipt files are numbered by claim line (receipt-<claim>.<line>). Counts toward E1 with the repetition rule (>= 2 claims).
for entry in bundle:
    forms = of_kind(entry, "claim_form_kinds")
    if not forms:
        continue
    ftxt = forms[0][1]
    claimant = re.sub(r"\s*\(p-\d+\)", "", getv(ftxt, "label_claimant"))
    lines = {int(n): (m.strip(), num(a)) for n, m, a in re.findall(r"^(\d+) \|[^|\n]*\|([^|\n]*)\|[^|\n]*\| ([\d.,]+) \|", ftxt, re.M)}
    for did in bundle[entry]:
        fn, t, _ = docs[did]
        mm = re.search(r"-\d+\.(\d+)\.\w+$", fn)
        if not is_kind(fn, "receipt_kinds") or not mm or int(mm.group(1)) not in lines:
            continue
        tot = re.search(r"Total\s*(?:\|\s*)?\n?\s*(?:[A-Z]{3}\s*)?([\d,]+\.\d\d)", t)
        if not tot:
            continue
        merchant, claimed = lines[int(mm.group(1))]
        if claimed > num(tot.group(1)) + 0.01:
            F(claimant, "RED", "E1x", "claim line above its receipt", [entry],
              f"line {mm.group(1)} {merchant}: claimed {claimed:,.2f} vs receipt {num(tot.group(1)):,.2f}", [forms[0][0], did])

json.dump(findings, open(OUT / "doc_findings_ext.json", "w", encoding="utf-8"), indent=1)
print("SELF-CHECK rules_ext: " + ", ".join(f"{k} {v}" for k, v in stats.items()))
by = {}
for f in findings:
    by.setdefault(f["person"], []).append(f)
for who, fs in sorted(by.items(), key=lambda kv: -sum(x["level"] == "RED" for x in kv[1])):
    t = staff.get(who, {}).get("Title", "not an employee")
    print(f"\n=== {who} [{t}]  RED {sum(x['level']=='RED' for x in fs)}  AMBER {sum(x['level']=='AMBER' for x in fs)}  GREEN {sum(x['level']=='GREEN' for x in fs)}")
    for x in fs:
        print(f"  {x['level']:5} {x['code']} {x['rule']} | {','.join(x['entries'])} | {x['detail']} | docs {','.join(x['docs'])}")
sys.exit(2 if stats["unreadable incentive statements"] else 0)
