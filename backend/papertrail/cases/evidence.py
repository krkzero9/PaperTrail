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


def _norm(s: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def _empty(v: str | None) -> bool:
    return _norm(v) in NONE_VALUES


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
        own = d["fields"].get("Person ID") == person_id or _norm(d["fields"].get("Employee")) == _norm(name) \
            or _norm(d["fields"].get("Name")) == _norm(name)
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


def findings_for(db: Database, dataset: str, person_id: str, name: str, entry_ids: list[str],
                 idx: PersonIndex | None = None, ledger_roles: dict[str, set[str]] | None = None) -> dict:
    idx = idx or PersonIndex(db, dataset)
    docs = _docs_for(db, dataset, entry_ids)
    prof = _subject_profile(person_id, name, docs, idx)
    me = _norm(name)
    surname = me.split()[-1] if me else ""
    out: list[dict] = []

    def add(kind, strength, d, text, entry=None):
        out.append({"kind": kind, "strength": strength, "entry_id": entry or (d["entries"][0] if d["entries"] else None),
                    "document_id": d["document_id"], "doc_type": d["doc_type"], "text": text[:300]})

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
            if OVERRIDE.search(f"{k} {v}") and not _empty(v):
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
            if ACCOUNT_LABEL.search(k) and v.strip() in prof["accounts"] and "Person ID" not in f:
                add("benefit", "strong", d, f"{d['doc_type']}: {k} {v} is the person's own bank account")
            if ADDRESS_LABEL.search(k) and _norm(v) in prof["addresses"] and "Person ID" not in f:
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
            if re.search(r"(?i)leave date|termination date|left on", k) and _empty(v) and f.get("Person ID"):
                add("contradiction", "medium", d, f"{d['doc_type']}: {f.get('Employee') or f.get('Name')} has {k} = {v}: "
                    "records show they had not left")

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
    # dedupe
    seen, uniq = set(), []
    for x in out:
        k = (x["kind"], x["document_id"], x["text"])
        if k not in seen:
            seen.add(k)
            uniq.append(x)
    order = {"strong": 0, "medium": 1, "weak": 2}
    uniq.sort(key=lambda x: (order[x["strength"]], x["kind"]))
    return {"documents": [{"document_id": d["document_id"], "filename": d["filename"], "doc_type": d["doc_type"],
                           "entries": d["entries"], "status": d["status"]} for d in docs],
            "findings": uniq, "profile": {k: sorted(v) for k, v in prof.items()}}
