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
        # normalised text is only [a-z0-9] words joined by single spaces, so a whole-word name match is a plain
        # substring test on " name " (no per-name regex: building thousands of them per call made judging ~30 min)
        self._names = [(f" {nm} ", pid) for nm, pid in self.by_name.items() if nm and len(nm) > 5]
        self._cache: dict[str, frozenset[str]] = {}

    def people_in(self, text: str | None) -> set[str]:
        if not text:
            return set()
        hit = self._cache.get(text)
        if hit is None:
            found = set(self._id_re.findall(text)) if self._id_re else set()
            n = f" {_norm(text)} "
            found.update(pid for nm, pid in self._names if nm in n)
            hit = self._cache[text] = frozenset(found)
        return set(hit)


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
        rows = con.execute(f"""SELECT d.document_id, d.transaction_ids, f.facts_json, d.filename FROM {APP_SCHEMA}.documents d
                               JOIN {APP_SCHEMA}.doc_facts f ON f.dataset = d.dataset AND f.document_id = d.document_id
                               WHERE d.dataset = ?""", [dataset]).fetchall()
    holders: dict[str, str] = {}
    names: dict[str, str] = {}
    acts: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    act_doc: dict[tuple[str, str], tuple[str, str, list[str]]] = {}
    changes: list[tuple[str, str, str, str, str, list[str]]] = []
    parsed = [(doc_id, tx, {**json.loads(fj), "filename": fn}) for doc_id, tx, fj, fn in rows]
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

    own_accounts: set[tuple[str, str]] = set()     # (person, account) shown by a document to be the person's own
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
                # held by the employee themself = their own bank account (salary, expense refunds): shown, never a benefit
                if hold and owners.get(_norm(hold), ("",))[0] == pid_:
                    own_accounts.add((pid_, _norm(acct)))
                    out[pid_].append({"kind": "own_account", "strength": "weak", "entry_id": tx[0] if tx else None,
                                      "document_id": doc_id, "doc_type": dt, "related_entries": related, "account": acct,
                                      "text": f"{dt}: account {acct} is the employee's own account ({hold}): "
                                              f"salary / expense refunds, not a benefit"[:300]})
                    continue
                out[pid_].append({"kind": "paid_to_insider", "strength": "medium", "entry_id": tx[0] if tx else None,
                                  "document_id": doc_id, "doc_type": dt, "related_entries": related, "account": acct,
                                  "text": f"{dt}: account {acct} is held by {hold or addr} ({how})"[:300]})
    # another document (e.g. payee setup with only the home address) about an account that is the person's own:
    # the same own account, not a payment to an insider
    for pid_, fs in out.items():
        for f in fs:
            if f["kind"] == "paid_to_insider" and (pid_, _norm(f.get("account") or "")) in own_accounts:
                f.update(kind="own_account", strength="weak",
                         text=f"{f['doc_type']}: account {f['account']} is the employee's own account: salary / expense refunds, not a benefit"[:300])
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
    for pid_, fs in document_rule_findings(parsed, idx).items():
        out[pid_].extend(fs)
    for pid_, fs in capitalisation_findings(db, dataset, parsed, idx).items():
        out[pid_].extend(fs)
    for pid_, fs in people_payee_findings(db, dataset, parsed, idx).items():
        out[pid_].extend(fs)
    for pid_, fs in stock_count_findings(parsed, idx).items():
        out[pid_].extend(fs)
    return dict(out)


COUNT_FIELD = re.compile(r"(?i)count(ed)?[ _]?(quantity|qty)|quantity counted|tally")
COUNT_EXPLAINED = re.compile(r"(?i)unit of measure|corrects? the book|book quantity was wrong|confirmation\b[^.]{0,40}\battached|"
                             r"third.party confirmation|written confirmation")
SUPPORT_MISSING = re.compile(r"(?i)still (do not|don't) have|never (sent|received|arrived)|not (yet )?received|holds only|"
                             r"no (count|hall|supporting) sheet")


def stock_count_findings(parsed: list[tuple[str, list, dict]], idx: PersonIndex) -> dict[str, list[dict]]:
    """Stock counted that is not there (0 units: count sheet, change history, correspondence, bonus plans held).

    Three independent facts, each its own finding so the two-signal rule counts them separately:
    count_raised_own_figures (act, strong): counted quantities raised after the count on figures this person sent
      by message, no reason on file.
    stock_bonus_depends (benefit, strong): the person's bonus rides on the site's stock result and, without this
      count's gain, the result would be below the target (medium "stock_bonus_on_file" when it would still be met).
    count_support_missing (concealment, medium): the support the person promised (count sheet) never reached the file.
    Innocent reading (no finding): the change is explained on file (unit of measure, book quantity corrected,
      third-party / customer confirmation attached)."""
    stock_bonus: dict[str, tuple[str, float, float, float, str]] = {}   # person -> (period, target, result, payout, doc)
    for doc_id, _, d in parsed:
        f = d.get("fields", {})
        subj = sorted(idx.people_in(" ".join(str(v) for k, v in f.items() if SUBJECT_ID_LABEL.search(k) or SUBJECT_NAME_LABEL.search(k))))
        for t in d.get("tables", []):
            cols = t.get("columns") or []
            vi, ti, ci = _col(cols, r"(?i)stock|inventory|count variance"), _col(cols, r"^target$"), _col(cols, r"^payout$")
            if None in (vi, ti, ci) or not subj:
                continue
            for r in t.get("rows", []):
                if len(r) == len(cols) and (_amount(r[ci]) or 0) > 0:
                    for p in subj:
                        stock_bonus.setdefault(p, (r[1] if len(r) > 1 else "", _amount(r[ti]) or 0, _amount(r[vi]) or 0,
                                                   _amount(r[ci]) or 0, doc_id))
    by_entry: dict[str, list[tuple[str, dict]]] = defaultdict(list)
    for doc_id, tx, d in parsed:
        for e in (tx or [])[:1]:
            by_entry[e].append((doc_id, d))
    out: dict[str, list[dict]] = defaultdict(list)
    for e, docs in by_entry.items():
        corr_docs = [(x, d) for x, d in docs if re.search(r"(?i)correspondence|message|mail", d.get("doc_type", ""))]
        corr = " ".join(d.get("text", "") for _, d in corr_docs)
        msgs = re.split(r"From:\s*\|", corr)[1:]
        gain = next((_amount(v) for _, d in docs for k, v in d.get("fields", {}).items()
                     if re.search(r"(?i)net variance|total variance", k) and _amount(v) is not None), None)
        raised: dict[str, list[str]] = defaultdict(list)       # person -> ["item old -> new"]
        cdoc: dict[str, str] = {}
        for doc_id, d in docs:
            for t in d.get("tables", []):
                cols = t.get("columns") or []
                fi, oi, ni = _col(cols, r"^field$"), _col(cols, r"^old( value)?$"), _col(cols, r"^new( value)?$")
                if None in (fi, oi, ni):
                    continue
                for r in t.get("rows", []):
                    if max(fi, oi, ni) >= len(r) or not COUNT_FIELD.search(r[fi] or ""):
                        continue
                    om, nm = re.search(r"([\w./-]+)\W+(\d[\d,]*)\s*$", r[oi] or ""), re.search(r"([\w./-]+)\W+(\d[\d,]*)\s*$", r[ni] or "")
                    if not om or not nm or float(nm.group(2).replace(",", "")) <= float(om.group(2).replace(",", "")):
                        continue
                    item, old, new = nm.group(1), om.group(2), nm.group(2)
                    if COUNT_EXPLAINED.search(corr):
                        continue
                    src = next((m for m in msgs if re.search(rf"{re.escape(item)}\D{{1,4}}{re.escape(new)}\b", m)), None)
                    for p in idx.people_in(src.split("|", 1)[0] if src else ""):
                        raised[p].append(f"{item} {old} -> {new}")
                        cdoc[p] = doc_id
        for p, items in raised.items():
            corr_id = corr_docs[0][0] if corr_docs else None
            cite = [x for x, dd in docs if re.search(r"(?i)count|correspondence", dd.get("doc_type", "")) and x != cdoc[p]]
            out[p].append({"kind": "count_raised_own_figures", "strength": "strong", "entry_id": e, "document_id": cdoc[p],
                           "doc_type": "entry_change_history", "related_documents": cite[:4],
                           "text": f"counted quantities raised after the count on figures the person sent by message, no reason "
                                   f"on file: {', '.join(items[:6])}"[:300]})
            b = stock_bonus.get(p)
            if b:
                period, target, result, payout, bdoc = b
                depends = gain is not None and result - gain < target
                out[p].append({"kind": "stock_bonus_depends" if depends else "stock_bonus_on_file",
                               "strength": "strong" if depends else "medium", "entry_id": e, "document_id": bdoc,
                               "doc_type": "bonus_plan_statement",
                               "text": (f"bonus on the site's stock result {period}: result {result:,.2f} vs target {target:,.2f}, "
                                        f"payout {payout:,.2f}" + (f"; without this count's gain of {gain:,.2f} the result would be "
                                        f"{result - gain:,.2f}, below target" if depends else
                                        " (the target would be met even without this count)"))[:300]})
            mine_promised = any(p in idx.people_in(m.split("|", 1)[0]) and re.search(r"(?i)I will .{0,40}(attach|send)", m) for m in msgs)
            if mine_promised and SUPPORT_MISSING.search(corr) and corr_id:
                out[p].append({"kind": "count_support_missing", "strength": "medium", "entry_id": e, "document_id": corr_id,
                               "doc_type": "entry_correspondence",
                               "text": "the person promised the supporting count sheet; the counter later wrote it was still "
                                       "missing and the file holds only the original tally"})
    return dict(out)


HIRE_ACTION = re.compile(r"(?i)\b(re-?hire|hire|hired|onboard\w*|new starter|joiner|appoint\w*)\b")
PEOPLE_RECORD = re.compile(r"(?i)^(people|person|employee|staff|worker|hr)s?$")


def people_payee_findings(db: Database, dataset: str, parsed: list[tuple[str, list, dict]],
                          idx: PersonIndex) -> dict[str, list[dict]]:
    """Ghost employees and outside payees paid into an employee's own account (0 units: held documents + ledger roles).

    ghost_paid_to_creator (strong): an employee record created in the system with NO HR hire action is paid into an
      account held by the creator, the creator's household / home address, or an account the creator used to be paid
      into. record_created_no_hire (medium lead): the same record, no link to the creator found yet.
    payee_into_own_account (strong when the person prepared or approved that payee's payments, medium otherwise): a
      payee outside the staff list is paid into an account that is, or was, an employee's own payroll account.
    Innocent readings: records migrated from an older system, co-resident employees sharing an account, an employee
      who is also a sole-trader supplier and declared it."""
    person: dict[str, dict] = {}
    former: dict[str, tuple[str, str]] = {}            # account -> (person id it used to pay, doc)
    created: dict[str, tuple[str, str, list]] = {}     # record person id -> (creator id, doc, entries)
    holders: dict[str, tuple[str, str, str]] = {}      # account -> (holder, address, doc)
    paid: dict[str, set[str]] = defaultdict(set)       # person id -> accounts their pay went to
    payees: list[tuple[str, str, str, list]] = []      # (account, payee name, doc, entries)
    for doc_id, tx, d in parsed:
        f, dt = d.get("fields", {}), d.get("doc_type", "")
        subj = next((v.strip() for k, v in f.items() if SUBJECT_ID_LABEL.search(k) and re.match(r"^[A-Za-z]{1,3}-\d+$", v.strip())), None)
        acct = next((v.strip() for k, v in f.items() if re.search(r"(?i)^account$|paid to account|payroll account", k) and not _empty(v)), None)
        if subj:
            p = person.setdefault(subj, {"home": "", "household": set(), "acct": set(), "hr": None, "doc": None})
            for k, v in f.items():
                if re.search(r"(?i)home address", k) and not _empty(v):
                    p["home"], p["doc"] = _norm(v), doc_id
                if re.search(r"(?i)payroll account|paid to account", k) and not _empty(v):
                    (p["acct"] if re.search(r"(?i)payroll account", k) else paid[subj]).add(_norm(v))
            for t in d.get("tables", []):
                cols, head = t.get("columns") or [], t.get("heading") or ""
                if HR_ACTION_TABLE.search(head) or any(HR_ACTION_TABLE.search(c or "") for c in cols):
                    acts = [" ".join(r) for r in t.get("rows", []) if r and not _empty(r[0])]
                    p["hr"] = acts
                    p["doc"] = p["doc"] or doc_id
                if CONTACT_TABLE.search(head) or any(CONTACT_TABLE.search(c or "") for c in cols):
                    for r in t.get("rows", []):
                        p["household"].update(_norm(x) for x in r if not _empty(x))
                oi = _col(cols, r"^old account|old (bank|value)")
                if oi is not None and re.search(r"(?i)bank", dt + head + " ".join(cols)):
                    for r in t.get("rows", []):
                        if oi < len(r) and re.match(r"^[A-Z]{2,5}-\d{6,}$", (r[oi] or "").strip()):
                            former[_norm(r[oi])] = (subj, doc_id)
        hold = next((v for k, v in f.items() if HOLDER_LABEL.search(k) and not _empty(v)), None)
        if acct and hold:
            addr = next((v for k, v in f.items() if ADDRESS_LABEL.search(k) and not _empty(v)), "")
            holders[_norm(acct)] = (hold, _norm(addr), doc_id)
        pname = next((v for k, v in f.items() if re.search(r"(?i)payee name|^payee$|beneficiary name", k) and not _empty(v)), None)
        if acct and pname:
            payees.append((_norm(acct), pname, doc_id, list(tx or [])))
        for t in d.get("tables", []):
            cols = t.get("columns") or []
            by, rec, typ, fld, new = (_col(cols, r"\bby\b"), _col(cols, r"^record$"), _col(cols, r"record type"),
                                      _col(cols, r"^field$"), _col(cols, r"^new( value)?$"))
            if None in (by, rec, typ, fld, new):
                continue
            for r in t.get("rows", []):
                if max(by, rec, typ, fld, new) < len(r) and PEOPLE_RECORD.match((r[typ] or "").strip()) \
                        and (r[fld] or "").strip().lower() == "record" and (r[new] or "").lower().startswith("created"):
                    who = sorted(idx.people_in(r[by]))
                    if who:
                        created.setdefault(r[rec].strip(), (who[0], doc_id, list(tx or [])))
    out: dict[str, list[dict]] = defaultdict(list)
    names = {pid_: nm for nm, pid_ in getattr(idx, "by_name", {}).items()}
    for rec, (creator, cdoc, ctx) in created.items():
        p = person.get(rec)
        if rec == creator or p is None or p["hr"] is None or any(HIRE_ACTION.search(a) for a in p["hr"]):
            continue
        c = person.get(creator, {"home": "", "household": set(), "acct": set()})
        links = []
        for a in sorted(p["acct"] | paid.get(rec, set())):
            h, haddr, hdoc = holders.get(a, ("", "", None))
            how = ("the creator's own account" if a in c["acct"] or _norm(h) == _norm(names.get(creator, "")) and h else
                   "an account the creator used to be paid into" if former.get(a, ("",))[0] == creator else
                   f"held by {h}, of the creator's household" if h and _norm(h) in c["household"] else
                   f"held at the creator's home address" if haddr and haddr in ({c["home"]} | c["household"]) - {""} else None)
            if how:
                links.append((a, how, hdoc))
        nm = names.get(rec, rec)
        docs = [x for x in [cdoc, p["doc"]] + [l[2] for l in links] if x]
        if links:
            a, how, _ = links[0]
            out[creator].append({"kind": "ghost_paid_to_creator", "strength": "strong", "entry_id": (ctx or [None])[0],
                                 "document_id": cdoc, "doc_type": "entry_change_history", "related_documents": docs[1:8],
                                 "account": a, "text": f"created the employee record of {nm} with no HR hire action on file; "
                                                       f"that pay goes to {a}, {how}"[:300]})
        else:
            out[creator].append({"kind": "record_created_no_hire", "strength": "medium", "entry_id": (ctx or [None])[0],
                                 "document_id": cdoc, "doc_type": "entry_change_history", "related_documents": docs[1:4],
                                 "text": f"created the employee record of {nm} with no HR hire action on file "
                                         f"(no link between the paid account and the creator found yet)"[:300]})
    own = {a: pid_ for pid_, p in person.items() for a in p["acct"]}
    own.update({a: v[0] for a, v in former.items() if a not in own})
    staff_names = set(getattr(idx, "by_name", {}))
    seen = set()
    for a, pname, doc_id, tx in payees:
        e = own.get(a)
        if not e or _norm(pname) in staff_names or (e, _norm(pname)) in seen:
            continue
        seen.add((e, _norm(pname)))
        with db.connect() as con:
            roles = con.execute(f"""SELECT list(DISTINCT entry_id), bool_or(preparer_id = ?), bool_or(approver_id = ?)
                                    FROM {dataset}._entries WHERE cp_norm = ?""", [e, e, _norm(pname)]).fetchone()
        ents, prep, appr = (roles[0] or []), bool(roles[1]), bool(roles[2])
        if not ents:                 # no payment to this payee in the books: a payslip's own payee record, not an outside payee
            continue
        acted = [w for w, b in (("prepared", prep), ("approved", appr)) if b]
        out[e].append({"kind": "payee_into_own_account", "strength": "strong" if acted else "medium",
                       "entry_id": (tx or [None])[0], "document_id": doc_id, "doc_type": "payee_setup",
                       "related_entries": sorted(ents)[:40],
                       "related_documents": [x for x in [person.get(e, {}).get("doc"), former.get(a, (None, None))[1]] if x],
                       "account": a, "text": (f"payee {pname} (not an employee) is paid into {a}, which is or was this "
                                              f"employee's own payroll account" + (f"; the person {' and '.join(acted)} "
                                              f"its payments" if acted else " (no role in its payments seen)"))[:300]})
    return dict(out)


def _thread_messages(path: str) -> list[tuple[str, str]]:
    """(sender, body) of every message in an HTML mail thread: a block whose header row is labelled "From"."""
    try:
        from lxml import html as lh
    except ImportError:
        return []
    try:
        root = lh.fromstring(open(path, "rb").read())
    except Exception:
        return []
    out = []
    for th in root.xpath("//th[starts-with(normalize-space(.), 'From')] | //dt[starts-with(normalize-space(.), 'From')]"):
        sender = " ".join(th.getnext().text_content().split()) if th.getnext() is not None else ""
        block = th.getparent()
        while block is not None and block.getparent() is not None and block.tag not in ("div", "section", "article", "li"):
            block = block.getparent()
        if block is None:
            continue
        head = block.find(".//table")
        body = block.text_content()
        if head is not None:
            body = body.replace(head.text_content(), " ", 1)
        out.append((sender, " ".join(body.split())))
    return out


def capitalisation_findings(db: Database, dataset: str, parsed: list[tuple[str, list, dict]],
                            idx: PersonIndex) -> dict[str, list[dict]]:
    """Costs recorded as assets to reach a profit target (0 units: ledger + held bonus plans + journal vouchers).

    capitalised_for_bonus: in a quarter where a person's profit bonus was paid, the profit result minus the services
      moved into fixed assets that quarter is below the target (the bonus depended on it), and the person
      prepared AND approved such transfers themself (strong) or only approved / only prepared them (medium lead).
    Innocent readings: genuine capital projects (a capital request / asset number on the voucher), transfers moved
      back later, a quarter with ample headroom. Policies usually say services are expensed."""
    from papertrail.docs.service import SCHEME_DEFAULTS
    plans: dict[str, list[tuple[str, float, float, float, str]]] = defaultdict(list)   # pid -> (period, target, result, payout, doc)
    for doc_id, _, d in parsed:
        f = d.get("fields", {})
        subj = sorted(idx.people_in(" ".join(str(v) for k, v in f.items() if SUBJECT_ID_LABEL.search(k) or SUBJECT_NAME_LABEL.search(k))))
        for t in d.get("tables", []):
            cols = t.get("columns") or []
            pi_, ti, ri, ci = (_col(cols, r"^period$|quarter"), _col(cols, r"^target$"),
                               _col(cols, r"result|profit|earnings|ebit"), _col(cols, r"^payout$|bonus paid"))
            if None in (pi_, ti, ri, ci) or not subj:
                continue
            for r in t.get("rows", []):
                if len(r) == len(cols) and _amount(r[ti]) is not None:
                    for p in subj:
                        plans[p].append((r[pi_].strip(), _amount(r[ti]) or 0, _amount(r[ri]) or 0, _amount(r[ci]) or 0, doc_id))
    if not plans:
        return {}
    voucher: dict[str, tuple[str, str]] = {}            # entry -> (doc id, short note on capital request / asset no.)
    override_by: dict[str, set[str]] = defaultdict(set)  # entry -> people who recorded an override approval on it
    genuine: set[str] = set()                           # entries whose voucher cites a capital request AND asset numbers
    for doc_id, tx, d in parsed:
        f = d.get("fields", {})
        if not any(re.search(r"(?i)property|equipment|fixed asset|capitali", str(v)) for v in f.values()):
            continue
        blob = " ".join(str(v) for v in f.values())
        capreq = next((v for k, v in f.items() if re.search(r"(?i)capital (request|expenditure)|capex|asset (no|number|id)", k)), None)
        cites = re.search(r"(?i)capital request\s+[A-Z]{1,4}-\d", blob) and re.search(r"(?i)\bassets?\s+[A-Z]{1,4}-\d", blob)
        note = (f"voucher cites {capreq}" if capreq and not _empty(capreq) else
                "voucher cites a capital request and asset numbers" if cites else "no capital request or asset number on the voucher")
        route = next((v for k, v in f.items() if re.search(r"(?i)approval route|route", k)), "") or ""
        rec = next((v for k, v in f.items() if re.search(r"(?i)approval recorded by|recorded by", k)), "") or ""
        for e in (d.get("ids") or {}).get("entry", []) or tx or []:
            voucher.setdefault(e, (doc_id, note))
            if cites or (capreq and not _empty(capreq)):
                genuine.add(e)
            if OVERRIDE.search(route):
                override_by[e] |= idx.people_in(rec)
    # replies in the entry's correspondence admitting there is no project behind the transfer (concealment)
    admits: dict[str, list[tuple[str, str, str]]] = defaultdict(list)   # person -> [(entry, doc, quote)]
    ADMIT = re.compile(r"(?i)(no (project|capital request|asset) (number|reference)?|there is no project|had to come in above|"
                       r"above plan|hit the (plan|target)|leave the entries as they are|i will deal with the paperwork)")
    corr_ids = [doc_id for doc_id, tx, d in parsed if re.search(r"(?i)correspondence|mail|message", d.get("doc_type", ""))
                and set(tx or []) & (set(voucher) | set(override_by))]
    msgs_of: dict[str, list[tuple[str, str]]] = {}      # doc -> [(sender, body)] read from the file itself
    if corr_ids:                     # the stored text is shortened and deduplicated; read each thread from its file (few documents)
        with db.connect() as con:
            for doc_id, path in con.execute(f"SELECT document_id, local_path FROM {APP_SCHEMA}.documents WHERE dataset = ? "
                                            f"AND list_contains(?, document_id) AND local_path IS NOT NULL", [dataset, corr_ids]).fetchall():
                msgs_of[doc_id] = _thread_messages(path)
    for doc_id, tx, d in parsed:
        for sender, body in msgs_of.get(doc_id, []):
            hit = ADMIT.search(body)
            if hit:
                for p in idx.people_in(sender):
                    admits[p].append(((tx or [None])[0], doc_id, body.strip()[:160]))
    cfg = SCHEME_DEFAULTS
    with db.connect() as con:
        rows = con.execute(f"""
            SELECT entry_id, amount, preparer_id, approver_id, year(entry_date) || '-Q' || quarter(entry_date) q FROM {dataset}._entries
            WHERE regexp_matches(coalesce(memo, ''), ?)
              AND len(list_filter(coalesce(debit_accounts, []), lambda a: regexp_matches(a, ?))) > 0
              AND len(list_filter(coalesce(credit_accounts, []), lambda a: regexp_matches(a, ?))) = 0""",
                           [cfg["service_memo"], cfg["asset_account"], cfg["asset_account"]]).fetchall()
        back = con.execute(f"""
            SELECT year(entry_date) || '-Q' || quarter(entry_date) q, sum(amount) FROM {dataset}._entries
            WHERE regexp_matches(coalesce(memo, ''), ?)
              AND len(list_filter(coalesce(credit_accounts, []), lambda a: regexp_matches(a, ?))) > 0
              AND len(list_filter(coalesce(debit_accounts, []), lambda a: regexp_matches(a, ?))) = 0 GROUP BY 1""",
                           [cfg["service_memo"], cfg["asset_account"], cfg["asset_account"]]).fetchall()
    by_q: dict[str, float] = defaultdict(float)
    for e, amt, _, _, q in rows:
        if e not in genuine:
            by_q[q] += float(amt or 0)
    for q, amt in back:                      # services moved back out again (caught and corrected) do not count
        by_q[q] -= float(amt or 0)
    out: dict[str, list[dict]] = defaultdict(list)
    for p, per in plans.items():
        for period, target, result, payout, pdoc in per:
            q = period.replace(" ", "")
            moved = by_q.get(q, 0.0)
            if payout <= 0 or not moved or result - moved >= target:
                continue
            mine = [(e, a, pr == ap == p or p in override_by.get(e, set())) for e, a, pr, ap, qq in rows
                    if qq == q and p in (pr, ap) and e not in genuine]
            if not mine:
                continue
            self_ = [m for m in mine if m[2]]
            ents = sorted(e for e, _, _ in (self_ or mine))
            notes = sorted({voucher[e][1] for e in ents if e in voucher})
            out[p].append({"kind": "capitalised_for_bonus", "strength": "strong" if self_ else "medium",
                           "entry_id": ents[0], "document_id": pdoc, "doc_type": "bonus_plan_statement",
                           "related_entries": ents[1:40], "related_documents": [voucher[e][0] for e in ents if e in voucher][:6],
                           "text": (f"{q}: profit result {result:,.0f} minus {moved:,.0f} of services moved into fixed assets "
                                    f"(net of any moved back) = {result - moved:,.0f}, below the bonus target {target:,.0f}; "
                                    f"payout {payout:,.2f}. The person "
                                    + (f"prepared and approved, or recorded the override approval of, {len(self_)} such "
                                       f"transfer(s) themself ({sum(a for _, a, _ in self_):,.0f})"
                                       if self_ else f"prepared or approved {len(mine)} such transfer(s)")
                                    + (f"; {'; '.join(notes)}" if notes else ""))[:400]})
    for p, items in admits.items():
        if p in out and any(f["strength"] == "strong" for f in out[p]):
            e, doc_id, quote = items[0]
            out[p].append({"kind": "capex_admitted", "strength": "strong", "entry_id": e, "document_id": doc_id,
                           "doc_type": "entry_correspondence",
                           "text": f"asked which project the capitalised charges were for, the person replied: \"{quote}\""[:300]})
    return dict(out)


# ---- document rules (0 units): expense over-claims, approvals in another's name, shared supplier accounts,
#      payroll bank changes by someone else. Labels are generic English defaults, matched loosely.
CLAIMANT_LABEL = re.compile(r"(?i)^(claimant|employee|submitted by|claimed by)$")
CLAIMED_COL = re.compile(r"(?i)^(claimed|amount claimed|claim amount|amount)$")
LINE_COL = re.compile(r"(?i)^(line|line no\.?|#|item)$")
TOTAL_LABEL = re.compile(r"(?i)^(total|total paid|amount paid|grand total|total due)$")
CLAIM_DOC = re.compile(r"(?i)claim")
RECEIPT_DOC = re.compile(r"(?i)receipt(?!.*advice)")
QUERY_DIFF = re.compile(r"(?i)(receipt|amount)s?\b.*\b(differ|does not match|doesn't match|higher than|exceeds)")
INSIST = re.compile(r"(?i)\b(as submitted|are correct|is correct|stand by|no change)\b")
ROW_FIELD = re.compile(r"(?i)^field$")
APPROVED_AS = re.compile(r"(?i)approved as\s+([A-Za-z]{1,3}-\d+)")
PAYROLL_BANK = re.compile(r"(?i)(payroll|salary|pay)[ _]?(bank|account|acct)")
REMIT_COL = re.compile(r"(?i)(new )?(remittance|bank) account")
REQUESTED_CHANGE = re.compile(r"(?i)(my )?bank details (have )?changed|signed (bank )?form|change of bank")


def _amount(v: str | None) -> float | None:
    m = re.search(r"-?\d[\d,]*\.?\d*", (v or "").replace(" ", ""))
    try:
        return float(m.group(0).replace(",", "")) if m else None
    except ValueError:
        return None


def document_rule_findings(parsed: list[tuple[str, list, dict]], idx: PersonIndex) -> dict[str, list[dict]]:
    """person_id -> findings from rules that only need held documents.

    overclaim (strong): an expense claim line is higher than the receipt total for that line. Innocent reading: a
      receipt in another currency or a tip not on the receipt; a single small difference is weak, so it needs a
      second signal. overclaim_confirmed (strong): the claimant was told the receipt differs and insisted on the
      claimed amounts (knowing). approval_as_other (strong): a journal approval recorded in another person's name.
      shared_remittance (strong): two different suppliers' bank details changed to the same account.
      payroll_bank_by_other (medium, lead only): someone changed a colleague's payroll account and the colleague kept
      the old account for expenses; cleared when the colleague's correspondence says they asked for the change.
    """
    out: dict[str, list[dict]] = defaultdict(list)
    by_entry: dict[str, list[tuple[str, dict]]] = defaultdict(list)
    for doc_id, tx, d in parsed:
        for e in tx or []:
            by_entry[e].append((doc_id, d))

    def corr_bodies(entry: str) -> list[str]:
        bodies = []
        for _, d in by_entry.get(entry, []):
            if re.search(r"(?i)correspondence|mail|email|message", d.get("doc_type", "")):
                for t in d.get("tables", []):
                    for r in t.get("rows", []):
                        bodies += [c for c in r if c and len(c) > 15]
                bodies += [v for v in d.get("fields", {}).values() if v and len(v) > 15]
        return bodies

    # expense over-claims
    for entry, docs in by_entry.items():
        claims = [(i, d) for i, d in docs if CLAIM_DOC.search(d.get("doc_type", "")) and "list" not in d.get("doc_type", "")]
        receipts = [(i, d) for i, d in docs if RECEIPT_DOC.search(d.get("doc_type", ""))]
        if not claims or not receipts:
            continue
        cid, c = claims[0]
        f = c.get("fields", {})
        claimant = next((v for k, v in f.items() if CLAIMANT_LABEL.search(k) and not _empty(v)), "")
        who = sorted(idx.people_in(f.get("Person ID", "") + " " + claimant)) or sorted(idx.people_in(claimant))
        if not who:
            continue
        lines = []
        for t in c.get("tables", []):
            cols = t.get("columns") or []
            ci, li = _col(cols, CLAIMED_COL.pattern), _col(cols, LINE_COL.pattern)
            if ci is None:
                continue
            for n, r in enumerate(t.get("rows", []), 1):
                if ci < len(r) and _amount(r[ci]) is not None:
                    lines.append((r[li].strip() if li is not None and li < len(r) else str(n), _amount(r[ci]),
                                  " ".join(x for x in r if x)[:80]))
        over = []
        for k, (rid, rd) in enumerate(sorted(receipts, key=lambda x: x[1].get("_file", "") or x[0])):
            rf = rd.get("fields", {})
            tot = next((_amount(v) for kk, v in rf.items() if TOTAL_LABEL.search(kk)), None)
            m = re.search(r"\.(\d+)\.\w+$", rd.get("filename", "") or "")
            line = next((l for l in lines if m and l[0] == m.group(1)), lines[k] if len(lines) == len(receipts) else None)
            if tot is not None and line and line[1] - tot > 0.01:
                over.append((line, tot, rid))
        if not over:
            continue
        bodies = corr_bodies(entry)
        queried = any(QUERY_DIFF.search(b) for b in bodies)
        insisted = queried and any(INSIST.search(b) for b in bodies)
        diff = sum(l[1] - t for l, t, _ in over)
        for pid_ in who:
            out[pid_].append({"kind": "overclaim", "strength": "strong", "entry_id": entry, "document_id": cid,
                              "doc_type": c.get("doc_type", ""), "related_documents": [r for _, _, r in over],
                              "text": (f"expense claim on {entry}: {len(over)} line(s) claimed above the receipt total, "
                                       f"{diff:,.2f} over in all ("
                                       + "; ".join(f"{l[2][:40]}: claimed {l[1]:,.2f} vs receipt {t:,.2f}" for l, t, _ in over[:3])
                                       + ")")[:300]})
            if insisted:
                cdoc = next((i for i, d in by_entry[entry] if re.search(r"(?i)correspondence|mail", d.get("doc_type", ""))), cid)
                out[pid_].append({"kind": "overclaim_confirmed", "strength": "strong", "entry_id": entry,
                                  "document_id": cdoc, "doc_type": "entry_correspondence",
                                  "text": f"on {entry} the claimant was told a receipt total differs from the amount "
                                          f"claimed and replied that the amounts are as submitted (knowing)"[:300]})
    # sales incentives: a payout although booked revenue minus invoices credited after the period is below target
    # (unearned_payout, strong benefit; lead alone: genuine returns also credit invoices), and a sales order whose
    # billing hold the rep released themself (self_release, strong bypass: billing before shipment on their own sale)
    for doc_id, tx, d in parsed:
        f = d.get("fields", {})
        subj = sorted(idx.people_in(" ".join(str(v) for k, v in f.items() if SUBJECT_ID_LABEL.search(k) or SUBJECT_NAME_LABEL.search(k)
                                             or CLAIMANT_LABEL.search(k))))
        for t in d.get("tables", []):
            cols = t.get("columns") or []
            ti, bi, pi_ = _col(cols, r"^target$"), _col(cols, r"^booked$"), _col(cols, r"^payout$")
            ci = _col(cols, r"credited after|reversed after|returned after")
            if None in (ti, bi, pi_) or not subj:
                continue
            credit_entries = [c for r in t.get("rows", []) for c in r if re.match(r"^[A-Z]{2,4}-\d{4}-\d{5,}$", (c or "").strip())]
            for r in t.get("rows", []):
                if len(r) != len(cols) or _amount(r[ti]) is None:
                    continue
                target, booked, payout = _amount(r[ti]) or 0, _amount(r[bi]) or 0, _amount(r[pi_]) or 0
                credited = (_amount(r[ci]) or 0) if ci is not None else 0
                if payout > 0 and booked - credited < target:
                    for p in subj:
                        out[p].append({"kind": "unearned_payout", "strength": "strong", "entry_id": (tx or [None])[0],
                                       "document_id": doc_id, "doc_type": d.get("doc_type", ""),
                                       "related_entries": credit_entries[:20],
                                       "text": (f"{d.get('doc_type', 'incentive statement')} {r[0]}: target {target:,.2f}, booked "
                                                f"{booked:,.2f}, credited after the period {credited:,.2f} -> {booked - credited:,.2f} "
                                                f"below target, yet a payout of {payout:,.2f} was made")[:300]})
        rep = next((v for k, v in f.items() if re.search(r"(?i)sales rep|representative", k) and not _empty(v)), "")
        ovr = next((v for k, v in f.items() if re.search(r"(?i)release.*overrid|overrid.*release", k) and not _empty(v)), "")
        if rep and ovr:
            same = idx.people_in(rep) & idx.people_in(ovr)
            for p in same:
                out[p].append({"kind": "self_release", "strength": "strong", "entry_id": (tx or [None])[0],
                               "document_id": doc_id, "doc_type": d.get("doc_type", ""),
                               "text": f"{d.get('doc_type', 'sales order')}: the sales representative released the billing "
                                       f"hold on their own order by override ({ovr}): billed before shipment"[:300]})
    # change-history rows: approvals in another's name, payroll bank changes by someone else, supplier remittance
    remit: dict[str, set[tuple[str, str]]] = defaultdict(set)
    remit_by: dict[str, set[tuple[str, str, list]]] = defaultdict(set)   # account -> (who changed a party to it, doc)
    payroll: list[tuple[str, str, str, str, str, list]] = []
    seen_rows: set[tuple] = set()
    for doc_id, tx, d in parsed:
        f = d.get("fields", {})
        for t in d.get("tables", []):
            cols = t.get("columns") or []
            by, fld, new, rec = _col(cols, r"(?i)\bby\b"), _col(cols, ROW_FIELD.pattern), _col(cols, r"(?i)^new value$"), _col(cols, r"(?i)^record$")
            ri = _col(cols, REMIT_COL.pattern)
            if ri is not None:
                sup = next((v for k, v in f.items() if PARTY_NAME_LABEL.search(k) and not _empty(v)), "")
                for r in t.get("rows", []):
                    if ri < len(r) and re.match(r"^[A-Z]{2,5}-\d{6,}$", (r[ri] or "").strip()) and sup:
                        remit[r[ri].strip()].add((sup, doc_id))
            if None in (by, fld, new):
                continue
            for r in t.get("rows", []):
                if max(by, fld, new) >= len(r) or tuple(r) in seen_rows:
                    continue
                seen_rows.add(tuple(r))
                actor = sorted(idx.people_in(r[by]))
                m = APPROVED_AS.search(r[new] or "")
                if m and actor and m.group(1) not in actor and m.group(1) in idx.by_id:
                    for a in actor:
                        out[a].append({"kind": "approval_as_other", "strength": "strong", "entry_id": (tx or [None])[0],
                                       "document_id": doc_id, "doc_type": d.get("doc_type", ""),
                                       "text": f"change history: {r[by]} recorded the approval of {r[rec] if rec is not None else ''} "
                                               f"as {idx.by_id[m.group(1)]} ({m.group(1)})"[:300]})
                newv = (r[new] or "").strip()
                if (PAYMENT_FIELD.search(r[fld] or "") and not PAYROLL_BANK.search(r[fld] or "")
                        and re.match(r"^[A-Z]{2,5}-\d{6,}$", newv) and actor and not idx.people_in(r[rec] if rec is not None and rec < len(r) else "")):
                    for a in actor:
                        remit_by[newv].add((a, doc_id, tuple(tx or [])))
                if PAYROLL_BANK.search(r[fld] or "") and rec is not None and rec < len(r):
                    subject = sorted(idx.people_in(r[rec]))
                    if actor and subject and subject[0] not in actor:
                        payroll.append((actor[0], subject[0], r[new], doc_id, d.get("doc_type", ""), list(tx or [])))
    for acct, sups in remit.items():
        names_ = sorted({s for s, _ in sups})
        if len(names_) > 1:
            for a, doc_id, tx in remit_by.get(acct, set()):     # only when a document shows who made the change
                out[a].append({"kind": "shared_remittance", "strength": "strong", "entry_id": tx[0] if tx else None,
                               "document_id": doc_id, "doc_type": "change history",
                               "text": f"{', '.join(names_)} were all changed to pay into the same account {acct}; "
                                       f"the person made at least one of these changes"[:300]})
    for actor, subject, new, doc_id, dt, tx in payroll:
        asked = any(REQUESTED_CHANGE.search(b) for e in tx for b in corr_bodies(e))
        if asked:
            continue
        out[actor].append({"kind": "payroll_bank_by_other", "strength": "medium", "entry_id": tx[0] if tx else None,
                           "document_id": doc_id, "doc_type": dt,
                           "text": f"change history: the person changed {idx.by_id.get(subject, subject)}'s payroll account to "
                                   f"{new}; no request from the employee was found (lead: who holds {new}?)"[:300]})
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
