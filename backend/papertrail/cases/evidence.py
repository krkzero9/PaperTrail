"""Document findings per suspect (tier 0, no model).

Turns document facts into short, citable findings about ONE person, generically (no document layouts,
names or accounts are hard-coded; labels are matched by meaning words like "by", "beneficiary", "holder"):

  benefit        the person, a relative/contact, or their own bank account receives the money or owns the payee
  self_control   the person performs two control steps on the same record (prepared + approved, keyed + paid)
  override       a document records an override / bypass / manual route by or for the person's entry
  alteration     a change history shows the person editing a record (approval, amount, bank account, dates)
  correspondence messages exist about the entry (text passed to the judge as a short snippet)
  action         the person appears in a document doing something (weak; context only)
  contradiction  a document contradicts the ledger-based signal (e.g. the leave date is "None recorded")
  explained      a documented action explains the pattern for everyone (e.g. resignation withdrawn, rehire)

Each finding: {kind, strength (strong|medium|weak), entry_id, document_id, doc_type, text}.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict

from papertrail.db import APP_SCHEMA, Database

NONE_VALUES = {"", "-", "none", "none recorded", "n/a", "na", "null", "no"}
ACTION_LABEL = re.compile(r"(?i)(\bby\b|^signed for|signatory|^requested|^prepared|^approved|^authori[sz]ed|^released|^submitted)")
RECEIVER_LABEL = re.compile(r"(?i)(beneficiary|account holder|holder|payee|paid to|recipient|owner|shareholder|"
                            r"director|entity|name as keyed|remit)")
ACCOUNT_LABEL = re.compile(r"(?i)(account|iban|remittance)")
ADDRESS_LABEL = re.compile(r"(?i)address")
KEYED_ACCOUNT = re.compile(r"(?i)(account|bank|iban|beneficiary).*(entered|keyed|changed|set up|typed).*\bby\b")
INVOICE_LABEL = re.compile(r"(?i)^(supplier )?invoice( no\.?| number)?$")
ORDER_LABEL = re.compile(r"(?i)^purchase order|^order( no\.?| number)?$|^po( no\.?)?$")
OVERRIDE = re.compile(r"(?i)\b(override|overrid\w+|bypass\w*|manual(ly)? (route|approval|keyed|entered)|exception)\b")
CONTACT_TABLE = re.compile(r"(?i)(contact|relationship|relative|family|emergency|next of kin)")
OWNER_TABLE = re.compile(r"(?i)(holding|share|owner|director|officer)")
BY_COLUMN = re.compile(r"(?i)\bby\b")
# labels by meaning (no layout is assumed): the record's subject, a leave date, an HR action that undoes a leaving
SUBJECT_ID_LABEL = re.compile(r"(?i)^(person|employee|staff|worker)[ _]?(id|no\.?|number|ref)$")
SUBJECT_NAME_LABEL = re.compile(r"(?i)^(employee|name|full name|employee name|staff member|worker)$")
LEAVE_LABEL = re.compile(r"(?i)(leave|leaving|termination|exit|separation|end of employment) date|left on")
HR_ACTION_TABLE = re.compile(r"(?i)(hr action|personnel action|employment event|action type)")
UNDOES_LEAVING = re.compile(r"(?i)(withdr[ae]wn?|rescind\w*|revok\w*|cancel\w*|reinstat\w*|rehir\w*|re-hir\w*|return\w*|retract\w*)")


def _subject_ids(f: dict) -> set[str]:
    return {(v or "").strip() for k, v in f.items() if SUBJECT_ID_LABEL.search(k.strip()) and not _empty(v)}


def _subject_names(f: dict) -> set[str]:
    return {_norm(v) for k, v in f.items() if SUBJECT_NAME_LABEL.search(k.strip()) and not _empty(v)}


def _norm(s: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def _empty(v: str | None) -> bool:
    return _norm(v) in NONE_VALUES


NEGATED = re.compile(r"(?i)^\s*(no|none|nil|n/?a|not (applicable|required|needed|used)|without|never)\b")


def _negated(v: str | None) -> bool:
    """'No exceptions', 'None recorded', 'Not applicable': the field says the thing did NOT happen."""
    return _empty(v) or bool(NEGATED.search(v or ""))


class PersonIndex:
    """Recognise staff in document text by ID or exact full name."""

    def __init__(self, db: Database, dataset: str):
        with db.connect() as con:
            rows = con.execute(f"SELECT person_id, name FROM {dataset}._staff").fetchall()
        self.by_id = {r[0]: r[1] for r in rows if r[0]}
        self.by_name = {_norm(r[1]): r[0] for r in rows if r[1]}
        ids = sorted(self.by_id, key=len, reverse=True)
        self._id_re = re.compile(r"(?<![\w-])(" + "|".join(map(re.escape, ids)) + r")(?![\w-])") if ids else None

    def people_in(self, text: str | None) -> set[str]:
        if not text:
            return set()
        found = set(self._id_re.findall(text)) if self._id_re else set()
        n = _norm(text)
        for name, pid in self.by_name.items():
            if name and len(name) > 5 and re.search(rf"(?<![a-z0-9]){re.escape(name)}(?![a-z0-9])", n):
                found.add(pid)
        return found


def _docs_for(db: Database, dataset: str, entry_ids: list[str]) -> list[dict]:
    if not entry_ids:
        return []
    with db.connect() as con:
        rows = con.execute(f"""SELECT d.document_id, d.filename, d.transaction_ids, f.status, f.facts_json
                               FROM {APP_SCHEMA}.documents d JOIN {APP_SCHEMA}.doc_facts f
                                 ON f.dataset = d.dataset AND f.document_id = d.document_id
                               WHERE d.dataset = ? AND len(list_intersect(d.transaction_ids, ?)) > 0""",
                           [dataset, entry_ids]).fetchall()
    out = []
    for r in rows:
        facts = json.loads(r[4])
        out.append({"document_id": r[0], "filename": r[1], "entries": [t for t in r[2] if t in entry_ids],
                    "status": r[3], **facts})
    return out


def _subject_profile(person_id: str, name: str, docs: list[dict], idx: PersonIndex) -> dict:
    """What identifies the person's own money: their accounts, addresses, relatives (from their own records)."""
    accounts, addresses, relatives = set(), set(), set()
    for d in docs:
        own = person_id in _subject_ids(d["fields"]) or _norm(name) in _subject_names(d["fields"])
        if not own:
            continue
        for k, v in d["fields"].items():
            if ACCOUNT_LABEL.search(k) and re.search(r"\d{6,}", v or ""):
                accounts.add(v.strip())
            if ADDRESS_LABEL.search(k) and not _empty(v):
                addresses.add(_norm(v))
        for t in d["tables"]:
            if any(CONTACT_TABLE.search(c or "") for c in t["columns"]):
                for row in t["rows"]:
                    if row and not _empty(row[0]):
                        relatives.add(_norm(row[0]))
                        for c, v in zip(t["columns"], row):
                            if ADDRESS_LABEL.search(c or "") and not _empty(v):
                                addresses.add(_norm(v))
    return {"accounts": accounts, "addresses": addresses, "relatives": relatives}


def _accounts_of_relatives(docs: list[dict], prof: dict) -> set[str]:
    out = set()
    for d in docs:
        f = d["fields"]
        holder = next((v for k, v in f.items() if RECEIVER_LABEL.search(k) and not _empty(v)), None)
        if holder and _norm(holder) in prof["relatives"]:
            out |= {v.strip() for k, v in f.items() if ACCOUNT_LABEL.search(k) and re.search(r"\d{6,}", v or "")}
    return out


# --- entity-first, dataset-wide: who controls a party's payment details (any held document, not just this case) ---
PARTY_ID_LABEL = re.compile(r"(?i)^(supplier|vendor|payee|party|creditor)[ _]?(id|no\.?|number|ref|code)$")
PARTY_NAME_LABEL = re.compile(r"(?i)^(supplier|vendor|payee|creditor)( name)?$")
HOLDER_LABEL = re.compile(r"(?i)(account holder|holder name|name on (the )?account|beneficiary name)")
ACCOUNT_KEY = re.compile(r"(?i)^(account|account (no\.?|number|id)|iban|bank account)$")
PAYMENT_FIELD = re.compile(r"(?i)(bank|account|remittance|iban|beneficiary|payee)")
REQUEST_ACT = re.compile(r"(?i)request|order")
RECEIPT_ACT = re.compile(r"(?i)accept|receiv|signed for|confirmed")
LEGAL_WORDS = {"ltd", "llc", "inc", "co", "corp", "gmbh", "ag", "plc", "sa", "bv", "the", "and", "of", "limited", "company"}


def _col(cols: list[str], pat: str) -> int | None:
    return next((i for i, c in enumerate(cols) if re.search(pat, c or "", re.I)), None)


def _same_party(a: str, b: str) -> bool:
    ta = {t for t in _norm(a).split() if t not in LEGAL_WORDS and len(t) > 1}
    tb = {t for t in _norm(b).split() if t not in LEGAL_WORDS and len(t) > 1}
    return bool(ta & tb)


def party_control_findings(db: Database, dataset: str, idx: PersonIndex) -> dict[str, list[dict]]:
    """person_id -> findings from ALL held documents (0 units, 0 tokens).

    redirected_payee: the person changed a party's bank/remittance details to an account whose holder is not
      that party (strong when the same person also ordered from / confirmed receipt for that party, medium otherwise).
    purchase_sod: the person both requested and confirmed receipt for the same party (medium; common for services,
      so it only ever counts next to another signal).
    Innocent readings: a supplier factoring its receivables, a sole trader paid into a personal account,
    a manager who confirms services they ordered in a small team."""
    with db.connect() as con:
        rows = con.execute(f"""SELECT d.document_id, d.transaction_ids, f.facts_json FROM {APP_SCHEMA}.documents d
                               JOIN {APP_SCHEMA}.doc_facts f ON f.dataset = d.dataset AND f.document_id = d.document_id
                               WHERE d.dataset = ?""", [dataset]).fetchall()
    holders: dict[str, str] = {}
    names: dict[str, str] = {}
    acts: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    act_doc: dict[tuple[str, str], tuple[str, str, list[str]]] = {}
    changes: list[tuple[str, str, str, str, str, list[str]]] = []
    parsed = [(doc_id, tx, json.loads(fj)) for doc_id, tx, fj in rows]
    # ledger entries named in any document that mentions an account: where money moved to / from that account
    entries_by_account: dict[str, set[str]] = defaultdict(set)
    for _, _, d in parsed:
        blob = json.dumps([d.get("fields"), d.get("tables")])
        for acct in set(re.findall(r"\b[A-Z]{2,5}-\d{6,}\b", blob)):
            entries_by_account[_norm(acct)].update((d.get("ids") or {}).get("entry", []))
    for _, _, d in parsed:          # first pass: party id <-> name, so documents naming only the party resolve
        f = d.get("fields", {})
        pid = next((v.strip() for k, v in f.items() if PARTY_ID_LABEL.search(k) and not _empty(v)), None)
        pname = next((v for k, v in f.items() if PARTY_NAME_LABEL.search(k) and not _empty(v)), None)
        if pid and pname:
            names[pid] = pname
    by_name = {_norm(v): k for k, v in names.items()}
    for doc_id, tx, d in parsed:
        f, dt = d.get("fields", {}), d.get("doc_type", "")
        acct = next((v for k, v in f.items() if ACCOUNT_KEY.search(k) and not _empty(v)), None)
        hold = next((v for k, v in f.items() if HOLDER_LABEL.search(k) and not _empty(v)), None)
        if acct and hold:
            holders[_norm(acct)] = hold
        pid = next((v.strip() for k, v in f.items() if PARTY_ID_LABEL.search(k) and not _empty(v)), None)
        pname = next((v for k, v in f.items() if PARTY_NAME_LABEL.search(k) and not _empty(v)), None)
        pid = pid or (by_name.get(_norm(pname)) if pname else None)
        if pid:
            for k, v in f.items():
                if ACTION_LABEL.search(k):
                    for person in idx.people_in(v):
                        acts[pid][person].add(_norm(k))
                        act_doc[(pid, person)] = (doc_id, dt, list(tx or []))
        for t in d.get("tables", []):
            cols = t.get("columns") or []
            by, rec, fld, new = (_col(cols, r"\bby\b"), _col(cols, r"^record$|record id|^party|^supplier"),
                                 _col(cols, r"^field$|changed field|attribute"), _col(cols, r"^new( value)?$|new value"))
            if None in (by, rec, fld, new):
                continue
            for r in t.get("rows", []):
                if max(by, rec, fld, new) >= len(r) or _empty(r[new]) or not PAYMENT_FIELD.search(r[fld] or ""):
                    continue
                for person in idx.people_in(r[by]):
                    changes.append((person, r[rec].strip(), r[new].strip(), doc_id, dt, list(tx or [])))
    out: dict[str, list[dict]] = defaultdict(list)
    # insiders: employees and the relatives / home addresses their personnel files list (dataset-wide)
    insiders: dict[str, tuple[str, str]] = {}          # normalised name or address -> (person_id, how)
    owners: dict[str, tuple[str, str]] = {nm: (pid_, "the employee themself") for nm, pid_ in getattr(idx, "by_name", {}).items() if nm}
    for doc_id, tx, d in parsed:
        f = d.get("fields", {})
        subj = next((v.strip() for k, v in f.items() if SUBJECT_ID_LABEL.search(k) and re.match(r"^[A-Za-z]{1,3}-\d+$", v.strip())), None)
        if not subj:
            continue
        for k, v in f.items():
            if ADDRESS_LABEL.search(k) and not _empty(v):
                insiders.setdefault(_norm(v), (subj, "the employee's home address"))
        for t in d.get("tables", []):
            cols = t.get("columns") or []
            if not any(CONTACT_TABLE.search(c or "") for c in cols) and not CONTACT_TABLE.search(t.get("heading") or ""):
                continue
            ni, ri, ai = _col(cols, r"contact|name"), _col(cols, r"relation"), _col(cols, r"address")
            for r in t.get("rows", []):
                if ni is not None and ni < len(r) and not _empty(r[ni]):
                    rel = r[ri] if ri is not None and ri < len(r) else "contact"
                    insiders.setdefault(_norm(r[ni]), (subj, f"the employee's {rel} {r[ni]}"))
                if ai is not None and ai < len(r) and not _empty(r[ai]):
                    insiders.setdefault(_norm(r[ai]), (subj, "a relative's address"))

    def controls(pid_: str, party_id: str | None) -> set[str]:
        return acts.get(party_id, {}).get(pid_, set()) if party_id else set()

    for doc_id, tx, d in parsed:
        f, dt = d.get("fields", {}), d.get("doc_type", "")
        entity = next((v for k, v in f.items() if re.search(r"(?i)^(entity|company|company name)$", k) and not _empty(v)), None)
        party_id = by_name.get(_norm(entity)) if entity else None
        # registry: shareholders / directors of a party that are insiders
        if entity:
            for t in d.get("tables", []):
                cols = t.get("columns") or []
                ni = _col(cols, r"^name$|holder|director|officer")
                if ni is None or not (OWNER_TABLE.search(" ".join(cols)) or OWNER_TABLE.search(t.get("heading") or "")):
                    continue
                for r in t.get("rows", []):
                    hit = (insiders.get(_norm(r[ni])) or owners.get(_norm(r[ni]))) if ni < len(r) else None
                    if hit:
                        pid_, how = hit
                        mine = controls(pid_, party_id)
                        out[pid_].append({"kind": "owns_party", "strength": "strong" if mine else "medium",
                                          "entry_id": tx[0] if tx else None, "document_id": doc_id, "doc_type": dt,
                                          "text": (f"{dt}: {r[ni]} ({how}) is listed in {entity}'s registry ({' / '.join(r[1:3])})"
                                                   + (f"; the person also {', '.join(sorted(mine))} for {entity}" if mine else ""))[:300]})
        # account holder / payee: an insider receives a party's payments
        acct = next((v for k, v in f.items() if ACCOUNT_KEY.search(k) and not _empty(v)), None)
        hold = next((v for k, v in f.items() if HOLDER_LABEL.search(k) and not _empty(v)), None)
        addr = next((v for k, v in f.items() if ADDRESS_LABEL.search(k) and not _empty(v)), None)
        if acct and (hold or addr):
            hit = insiders.get(_norm(hold or "")) or insiders.get(_norm(addr or ""))
            if hit:
                pid_, how = hit
                related = sorted(entries_by_account.get(_norm(acct), set()))
                out[pid_].append({"kind": "paid_to_insider", "strength": "medium", "entry_id": tx[0] if tx else None,
                                  "document_id": doc_id, "doc_type": dt, "related_entries": related,
                                  "text": f"{dt}: account {acct} is held by {hold or addr} ({how})"[:300]})
    for person, rec, new, doc_id, dt, tx in changes:
        holder, party = holders.get(_norm(new)), names.get(rec)
        if not holder or not party or _same_party(holder, party):
            continue
        mine = acts.get(rec, {}).get(person, set())
        strong = bool(mine)
        out[person].append({"kind": "redirected_payee", "strength": "strong" if strong else "medium",
                            "entry_id": tx[0] if tx else None, "document_id": doc_id, "doc_type": dt,
                            # payments to the redirected account (cited with the accusation)
                            "related_entries": sorted(entries_by_account.get(_norm(new), set()) - set(tx[:1])),
                            "text": (f"{dt}: the person changed {party}'s payment account to {new}, held by {holder} "
                                     f"(not the supplier)" + (f"; the same person also {', '.join(sorted(mine))} for "
                                                              f"{party}" if strong else ""))[:300]})
    for pid, by_person in acts.items():
        for person, a in by_person.items():
            req, rec = {x for x in a if REQUEST_ACT.search(x)}, {x for x in a if RECEIPT_ACT.search(x)}
            if req and rec:
                doc_id, dt, tx = act_doc[(pid, person)]
                out[person].append({"kind": "purchase_sod", "strength": "medium", "entry_id": tx[0] if tx else None,
                                    "document_id": doc_id, "doc_type": dt,
                                    "text": f"{dt}: the person both {sorted(req)[0]} and {sorted(rec)[0]} for "
                                            f"{names.get(pid, pid)} (no independent receipt)"[:300]})
    return dict(out)


def findings_for(db: Database, dataset: str, person_id: str, name: str, entry_ids: list[str],
                 idx: PersonIndex | None = None, ledger_roles: dict[str, set[str]] | None = None,
                 party_findings: dict[str, list[dict]] | None = None) -> dict:
    idx = idx or PersonIndex(db, dataset)
    docs = _docs_for(db, dataset, entry_ids)
    prof = _subject_profile(person_id, name, docs, idx)
    me = _norm(name)
    surname = me.split()[-1] if me else ""
    out: list[dict] = []

    def add(kind, strength, d, text, entry=None):
        out.append({"kind": kind, "strength": strength, "entry_id": entry or (d["entries"][0] if d["entries"] else None),
                    "document_id": d["document_id"], "doc_type": d["doc_type"], "text": text[:300]})

    # genuine payee: the payment went to the account the party's OWN master record / registry holds.
    # Exculpatory for a control bypass on that entry (an overpayment to the real supplier is refunded, not stolen).
    master_accounts: dict[str, str] = {}          # account -> party name, from master tables and account holder docs
    for d in docs:
        for t in d.get("tables", []):
            cols = t.get("columns") or []
            ai = next((i for i, c in enumerate(cols) if re.search(r"(?i)remittance account|bank account|^account$", c or "")), None)
            ni = next((i for i, c in enumerate(cols) if re.search(r"(?i)^name$|supplier name|vendor name", c or "")), None)
            if ai is not None and ni is not None and d.get("doc_type", "").endswith("master"):
                for r in t.get("rows", []):
                    if max(ai, ni) < len(r) and not _empty(r[ai]):
                        master_accounts[_norm(r[ai])] = r[ni]
    for d in docs:
        f = d["fields"]
        ben = next((v for k, v in f.items() if re.search(r"(?i)beneficiary account|paid to account|payee account", k) and not _empty(v)), None)
        party = next((v for k, v in f.items() if re.search(r"(?i)^beneficiary( name)?$|^supplier$|^payee( name)?$", k) and not _empty(v)), None)
        if ben and _norm(ben) in master_accounts and (not party or _same_party(master_accounts[_norm(ben)], party)):
            add("genuine_payee", "medium", d, f"{d['doc_type']}: paid to account {ben}, the remittance account in the master "
                                             f"record of {master_accounts[_norm(ben)]} (the genuine party)")

    # corrected error: the document shows it was later voided / reversed / cancelled (a later adjustment row, or an
    # adjustment note of that type). A duplicate that was voided before payment hid nothing and cost nothing.
    VOID = re.compile(r"(?i)\b(void\w*|revers\w*|cancel\w*|withdrawn|annul\w*)\b")
    for d in docs:
        f = d["fields"]
        adj = next((v for k, v in f.items() if re.search(r"(?i)adjustment type|^action$|^status$", k) and VOID.search(v or "")), None)
        if adj:
            add("corrected", "strong", d, f"{d['doc_type']}: this entry is a {adj} of an earlier document (error corrected)")
        for t in d.get("tables", []):
            cols = t.get("columns") or []
            ti = next((i for i, c in enumerate(cols) if re.search(r"(?i)later adjustment|adjustment|status", c or "")), None)
            if ti is None:
                continue
            for r in t.get("rows", []):
                if ti < len(r) and VOID.search(r[ti] or ""):
                    add("corrected", "strong", d, f"{d['doc_type']}: later {r[ti]} recorded ({' / '.join(r[:4])}): "
                                                 "the document was corrected")

    actions_by_entry: dict[str, set[str]] = defaultdict(set)
    for d in docs:
        f = d["fields"]
        # 1. who did what (labels with "by" etc.)
        for k, v in f.items():
            if ACTION_LABEL.search(k) and person_id in idx.people_in(v):
                for e in d["entries"]:
                    actions_by_entry[e].add(_norm(k))
                if KEYED_ACCOUNT.search(k):
                    add("keyed_account", "medium", d, f"{d['doc_type']}: {k} = {v} (the person typed in the bank account paid)")
                else:
                    add("action", "weak", d, f"{d['doc_type']}: {k} = {v}")
            if OVERRIDE.search(f"{k} {v}") and not _negated(v):
                involved = any(person_id in idx.people_in(x) for x in f.values())
                if involved:
                    add("override", "strong", d, f"{d['doc_type']}: {k} = {v}")
        # 2. who receives / owns
        for k, v in f.items():
            if _empty(v):
                continue
            if RECEIVER_LABEL.search(k):
                nv = _norm(v)
                if me and nv == me:
                    add("benefit", "strong", d, f"{d['doc_type']}: {k} is the person themself ({v})")
                elif nv in prof["relatives"]:
                    add("benefit", "strong", d, f"{d['doc_type']}: {k} {v} is listed as the person's contact/relative")
                elif surname and len(surname) > 3 and nv.split()[-1:] == [surname] and nv != me and len(nv.split()) >= 2:
                    add("benefit", "medium", d, f"{d['doc_type']}: {k} {v} shares the person's surname")
            if ACCOUNT_LABEL.search(k) and v.strip() in prof["accounts"] and not _subject_ids(f):
                add("benefit", "strong", d, f"{d['doc_type']}: {k} {v} is the person's own bank account")
            if ADDRESS_LABEL.search(k) and _norm(v) in prof["addresses"] and not _subject_ids(f):
                add("benefit", "strong", d, f"{d['doc_type']}: {k} {v} matches the person's/relative's address")
        # 3. tables: change history (rows with a 'by' column), owners, messages
        for t in d["tables"]:
            cols = [c or "" for c in t["columns"]]
            by_cols = [i for i, c in enumerate(cols) if BY_COLUMN.search(c)]
            for row in t["rows"]:
                if not row or _empty(row[0]):
                    continue
                cells = dict(zip(cols, row))
                if t.get("kind") == "messages":
                    continue
                if any(person_id in idx.people_in(row[i]) for i in by_cols if i < len(row)):
                    desc = "; ".join(f"{c}: {v}" for c, v in cells.items() if not _empty(v))
                    is_change = any(re.search(r"(?i)(old|new) value|field", c) for c in cols)
                    own_record = person_id in row or any(person_id == (v or "").strip() for v in row)
                    to_relative = any(_norm(v) in prof["relatives"] for v in row) or any(
                        (v or "").strip() and (v or "").strip() in _accounts_of_relatives(docs, prof) for v in row)
                    strength = "strong" if is_change and (own_record and re.search(r"(?i)bank|account|iban", desc)) \
                        else "medium" if is_change else "weak"
                    add("alteration" if is_change else "action", strength, d,
                        f"{d['doc_type']}: {desc}" + (" (the person edited their own record)" if own_record and is_change else "")
                        + (" (to a relative's account)" if to_relative else ""))
                if any(OWNER_TABLE.search(c) for c in cols):
                    owner = _norm(row[0])
                    if owner == me or owner in prof["relatives"]:
                        add("benefit", "strong", d, f"{d['doc_type']}: {row[0]} owns/directs the payee ({'; '.join(row[1:])})")
                    elif surname and len(surname) > 3 and owner.split()[-1:] == [surname]:
                        add("benefit", "medium", d, f"{d['doc_type']}: owner {row[0]} shares the person's surname")
        # 4. correspondence
        for t in d["tables"]:
            if t.get("kind") != "messages":
                continue
            for row in t["rows"]:
                frm, date, to, subj, body = (row + [""] * 5)[:5]
                involved = person_id in idx.people_in(frm) or person_id in idx.people_in(to) or person_id in idx.people_in(body)
                add("correspondence", "medium" if involved else "weak", d,
                    f"{date} {frm} -> {to}: [{subj}] {body}")
        # 5. contradictions of a 'left the company' signal
        for k, v in f.items():
            if LEAVE_LABEL.search(k) and _empty(v) and _subject_ids(f):
                who = next(iter(_subject_names(f)), "the employee")
                add("contradiction", "medium", d, f"{d['doc_type']}: {who} has {k} = {v}: records show they had not left")
        # 6. an HR action that undoes the leaving (resignation withdrawn, rehire, reinstatement) explains later pay
        for t in d["tables"]:
            if not any(HR_ACTION_TABLE.search(c or "") for c in t["columns"]):
                continue
            for row in t["rows"]:
                if row and UNDOES_LEAVING.search(row[0] or ""):
                    add("explained", "strong", d, f"{d['doc_type']}: HR action '{'; '.join(x for x in row if x)}' "
                        "undoes the leaving: pay after the final pay is expected")

    # concealment: two vouchers for the same order and amount whose invoice numbers differ only by an added
    # suffix (the duplicate check passes because the number was altered) - one of them on the person's entries
    vouchers = []
    for d in docs:
        f = d["fields"]
        inv = next((v for k, v in f.items() if INVOICE_LABEL.search(k) and not _empty(v)), None)
        order = next((v for k, v in f.items() if ORDER_LABEL.search(k) and not _empty(v)), None)
        amt = next((v for k, v in f.items() if re.search(r"(?i)invoice amount|amount|total", k) and not _empty(v)), None)
        if inv and order and amt and d["entries"]:
            vouchers.append((d, inv.strip(), order.strip(), re.sub(r"[^\d.]", "", amt)))
    for d1, inv1, o1, a1 in vouchers:
        for d2, inv2, o2, a2 in vouchers:
            if d1 is d2 or o1 != o2 or a1 != a2 or inv1 == inv2 or not inv2.startswith(inv1):
                continue
            if re.fullmatch(r"[\s/_.-]*[A-Za-z0-9]{1,3}", inv2[len(inv1):]):
                check = next((f"{k} = {v}" for k, v in d2["fields"].items() if re.search(r"(?i)duplicate", k)), "")
                add("concealment", "strong", d2,
                    f"{d2['doc_type']}: invoice {inv2} repeats invoice {inv1} (same order {o1}, same amount {a1}) "
                    f"with an added suffix{'; ' + check if check else ''}", d2["entries"][0])

    # self control: same person performs two control steps on one entry in the documents
    for e, acts in actions_by_entry.items():
        prep = {a for a in acts if re.search(r"prepared|requested|keyed|entered|created|submitted", a)}
        appr = {a for a in acts if re.search(r"approv|authori|released|recorded", a)}
        if prep and appr:
            add("self_control", "strong", {"document_id": None, "doc_type": "documents", "entries": [e]},
                f"documents show the person both {sorted(prep)[0]} and {sorted(appr)[0]} on {e}", e)
        # purchasing segregation: the requester also confirmed receipt (medium: requesters often confirm services)
        recv = {a for a in acts if re.search(r"accept|receiv|signed for|confirmed", a)}
        req = {a for a in acts if re.search(r"request|order", a)}
        if req and recv:
            add("self_control", "medium", {"document_id": None, "doc_type": "documents", "entries": [e]},
                f"documents show the person both {sorted(req)[0]} and {sorted(recv)[0]} on {e} "
                "(no independent receipt)", e)
    # dedupe
    seen, uniq = set(), []
    for x in out:
        k = (x["kind"], x["document_id"], x["text"])
        if k not in seen:
            seen.add(k)
            uniq.append(x)
    if party_findings is not None:
        uniq += [x for x in party_findings.get(person_id, []) if x not in uniq]
    order = {"strong": 0, "medium": 1, "weak": 2}
    uniq.sort(key=lambda x: (order[x["strength"]], x["kind"]))
    return {"documents": [{"document_id": d["document_id"], "filename": d["filename"], "doc_type": d["doc_type"],
                           "entries": d["entries"], "status": d["status"]} for d in docs],
            "findings": uniq, "profile": {k: sorted(v) for k, v in prof.items()}}
