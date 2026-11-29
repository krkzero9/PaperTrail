"""Document planner (value of information), document cache and plan execution.

Plan (dry run, free): for each suspect in rank order pick the 1-3 entries whose documents would change the
decision most, skip people already cleared, leads below pbc.lead_min_score and entries already requested,
then cut the plan at the unit budget. A plan is stored with an ID; executing requires that ID and an explicit
confirmation, so exactly what a human looked at is what gets requested.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path

from papertrail.config import Settings, require_dataset
from papertrail.db import APP_SCHEMA, Database
from papertrail.docs.pbc_client import BudgetExceeded, PbcClient, PbcError, token_fingerprint, units_spent
from papertrail.scoring.service import compute_suspects

log = logging.getLogger(__name__)


MIN_VOI = 1.0


class PlanNotFound(LookupError):
    pass


@dataclass
class PlannedEntry:
    entry_id: str
    voi: float
    why: list[str]
    shared_with: list[str] = field(default_factory=list)
    primary_rule: str = ""
    _best_gain: float = 0.0


@dataclass
class Plan:
    plan_id: str
    dataset: str
    units: int
    budget: int
    spent: int
    remaining_after: int
    suspects: list[dict]
    skipped: list[dict]
    transaction_ids: list[str]
    note: str = ""


def requested_ids(db: Database, dataset: str) -> set[str]:
    with db.connect() as con:
        return {r[0] for r in con.execute(f"SELECT transaction_id FROM {APP_SCHEMA}.pbc_requested WHERE dataset = ?",
                                          [dataset]).fetchall()}


def _decided(db: Database, dataset: str) -> dict[str, str]:
    """People whose verdict more documents cannot change: knowing with every required check met, or innocent."""
    out: dict[str, str] = {}
    try:
        with db.connect() as con:
            rows = con.execute(f"SELECT person_id, verdict, payload_json FROM {APP_SCHEMA}.cases WHERE dataset = ?",
                               [dataset]).fetchall()
    except Exception:
        return out
    for pid, verdict, pj in rows:
        checks = (json.loads(pj).get("tier0") or {}).get("checks") or []
        if verdict == "knowing" and checks and all(c["ok"] for c in checks if c.get("required")):
            out[pid] = "already proven (every required check met): more documents cannot change the verdict"
        elif verdict == "innocent":
            out[pid] = "cleared by documents: more documents cannot change the verdict"
    return out


def make_plan(settings: Settings, db: Database, dataset: str, max_units: int | None = None,
              people: list[str] | None = None) -> Plan:
    require_dataset(dataset)
    cfg = settings.pbc
    res = compute_suspects(settings, db, dataset)
    have = requested_ids(db, dataset)
    spent = units_spent(db, dataset, token_fingerprint(settings))
    budget = int(cfg.budgets.get(dataset, cfg.default_budget))
    cap = budget - spent if max_units is None else min(max_units, budget - spent)

    # how many candidates' strong signals contain each entry (a document that serves two cases is worth more)
    owners: dict[str, set[str]] = defaultdict(set)
    for s in res.suspects:
        for sig in s["signals"]:
            if sig["weight"] >= 0.5:
                for e in sig["entry_ids"]:
                    owners[e].add(s["person_id"])

    # pre-PBC triage (llm/triage.py): model vote on each person; without a stored vote the SQL score decides
    from papertrail.llm.triage import load_triage
    tri = load_triage(db, dataset) if settings.llm.triage.enabled else {}
    order = sorted(res.suspects, key=lambda x: -(tri.get(x["person_id"], {}).get("combined", x["score"])))
    decided = _decided(db, dataset)

    chosen: list[str] = []
    out, skipped = [], []
    for s in order:
        pid = s["person_id"]
        if people and pid not in people:
            continue
        if s["independent_signals"] < cfg.min_signals:
            skipped.append({"person_id": pid, "name": s["name"],
                            "reason": f"{s['independent_signals']} independent signal(s) < {cfg.min_signals}: cannot be accused, "
                                      "documents would not change the decision"})
            continue
        if s["status"] == "lead" and s["score"] < cfg.lead_min_score:
            skipped.append({"person_id": pid, "name": s["name"], "reason": f"lead with score {s['score']} < {cfg.lead_min_score}"})
            continue
        if pid in decided:
            skipped.append({"person_id": pid, "name": s["name"], "reason": decided[pid]})
            continue
        t = tri.get(pid)
        if t and t.get("vetoed"):
            o = t.get("output") or {}
            skipped.append({"person_id": pid, "name": s["name"],
                            "reason": f"triage veto ({t.get('model')}): priority {o.get('priority')}, SQL score {s['score']}. "
                                      f"Likely innocent: {(o.get('innocent_explanation') or o.get('reason') or '')[:200]}"})
            continue
        k = cfg.entries_per_candidate if s["status"] == "candidate" else cfg.entries_per_lead
        voi: dict[str, PlannedEntry] = {}
        best_by_family: dict[str, tuple[float, str]] = {}
        for sig in s["signals"]:
            if sig["weight"] < 0.5:
                continue
            for i, e in enumerate(sig["entry_ids"]):
                pe = voi.setdefault(e, PlannedEntry(e, 0.0, []))
                # the hit's own key entry (e.g. the re-keyed copy) decides most; others follow in hit order
                gain = sig["contribution"] * (1.5 if e == sig.get("hit_key") else 1 / (1 + 0.1 * i))
                pe.voi += gain
                pe.why.append(f"{sig['rule_id']} ({sig['role']})")
                if gain > pe._best_gain:
                    pe._best_gain, pe.primary_rule = gain, sig["rule_id"]
                if gain > best_by_family.get(sig["family"], (0.0, ""))[0]:
                    best_by_family[sig["family"]] = (gain, e)
        for b in s["benefit"]:
            for e in b["entry_ids"]:
                pe = voi.setdefault(e, PlannedEntry(e, 0.0, []))
                pe.voi += 1.0
                pe.why.append(f"benefit: {b['type']} (documents show who received the money)")
        for e in ((t or {}).get("output") or {}).get("entries_to_check", []):
            if e in voi:
                voi[e].voi += settings.llm.triage.entry_bonus
                voi[e].why.append("triage: model picked this entry to settle the case")
        for e, pe in voi.items():
            others = sorted(owners.get(e, set()) - {pid})
            if others:
                pe.voi += 0.5 * len(others)
                pe.shared_with = others
            pe.voi = round(pe.voi, 3)
        if not voi:
            skipped.append({"person_id": pid, "name": s["name"], "reason": "no entries with an owned signal"})
            continue
        fresh = {e: pe for e, pe in voi.items() if e not in have}
        if not fresh:
            skipped.append({"person_id": pid, "name": s["name"], "reason": "documents for the deciding entries already held"})
            continue
        # worth a unit only if it can move the decision: >= MIN_VOI and >= 40% of this suspect's best entry
        floor = max(MIN_VOI, 0.4 * max(p.voi for p in fresh.values()))
        fresh = {e: p for e, p in fresh.items() if p.voi >= floor}
        if not fresh:
            skipped.append({"person_id": pid, "name": s["name"], "reason": "no remaining entry worth a unit"})
            continue
        picks: list[PlannedEntry] = []
        covered: set[str] = set()      # one document per rule is enough to confirm that signal
        # one entry per independent signal first, so the documents can confirm each signal
        for fam, (_, e) in sorted(best_by_family.items(), key=lambda kv: -kv[1][0]):
            pe = fresh.get(e)
            if pe and pe not in picks and pe.primary_rule not in covered and len(picks) < k:
                picks.append(pe)
                covered.add(pe.primary_rule)
        for pe in sorted(fresh.values(), key=lambda p: -p.voi):
            if len(picks) >= k:
                break
            if pe not in picks and pe.primary_rule not in covered:
                picks.append(pe)
                covered.add(pe.primary_rule)
        new_ids = [p.entry_id for p in picks if p.entry_id not in chosen]
        if len(chosen) + len(new_ids) > cap:
            skipped.append({"person_id": pid, "name": s["name"],
                            "reason": f"over the unit budget ({cap} units available)"})
            continue
        chosen += new_ids
        out.append({"rank": s["rank"], "person_id": pid, "name": s["name"], "title": s["title"], "status": s["status"],
                    "score": s["score"], "new_units": len(new_ids),
                    "triage": None if not t else {"model": t.get("model"), "combined": t.get("combined"),
                                                  "priority": t.get("priority"), "worth": t.get("worth"),
                                                  "reason": ((t.get("output") or {}).get("reason") or "")[:300]},
                    "entries": [{k2: v for k2, v in asdict(p).items() if not k2.startswith("_")} for p in picks]})

    ids = sorted(set(chosen))
    plan_id = "plan-" + hashlib.sha256(f"{dataset}|{','.join(ids)}".encode()).hexdigest()[:16]
    plan = Plan(plan_id, dataset, len(ids), budget, spent, budget - spent - len(ids), out, skipped, ids,
                note=f"dry run: nothing has been requested. Execute with POST /docs/{dataset}/plans/{plan_id}/execute?confirm=true")
    with db.write() as con:
        con.execute(f"DELETE FROM {APP_SCHEMA}.doc_plans WHERE plan_id = ? AND executed_at IS NULL", [plan_id])
        if not con.execute(f"SELECT count(*) FROM {APP_SCHEMA}.doc_plans WHERE plan_id = ?", [plan_id]).fetchone()[0]:
            con.execute(f"INSERT INTO {APP_SCHEMA}.doc_plans VALUES (?, ?, ?, ?, ?, current_timestamp, NULL, NULL)",
                        [plan_id, dataset, ids, len(ids), json.dumps(asdict(plan))])
    return plan


def _safe_name(name: str) -> str:
    base = Path(name or "document").name
    return re.sub(r"[^A-Za-z0-9._-]", "_", base)[:120] or "document"


def _store_response(con, dataset: str, tid: str, body: dict | None, status: str) -> list[dict]:
    docs = (body or {}).get("documents", []) if body else []
    con.execute(f"DELETE FROM {APP_SCHEMA}.pbc_requested WHERE dataset = ? AND transaction_id = ?", [dataset, tid])
    con.execute(f"INSERT INTO {APP_SCHEMA}.pbc_requested VALUES (?, ?, ?, ?, ?, ?, ?, current_timestamp)",
                [dataset, tid, (body or {}).get("request_id"), status, len(docs), [d["document_id"] for d in docs],
                 json.dumps((body or {}).get("unavailable", []))])
    for d in docs:
        row = con.execute(f"SELECT transaction_ids FROM {APP_SCHEMA}.documents WHERE dataset = ? AND document_id = ?",
                          [dataset, d["document_id"]]).fetchone()
        if row:
            con.execute(f"UPDATE {APP_SCHEMA}.documents SET transaction_ids = list_distinct(list_append(transaction_ids, ?)) "
                        "WHERE dataset = ? AND document_id = ?", [tid, dataset, d["document_id"]])
        else:
            con.execute(f"INSERT INTO {APP_SCHEMA}.documents VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, false, NULL)",
                        [dataset, d["document_id"], [tid], d.get("filename"), d.get("content_type"), d.get("bytes"),
                         d.get("sha256"), d.get("download_path")])
    return docs


def download_missing(settings: Settings, db: Database, dataset: str, client: PbcClient) -> dict:
    """Download every known document that is not on disk yet; verify X-Content-SHA256."""
    with db.connect() as con:
        rows = con.execute(f"""SELECT document_id, filename, download_path, sha256 FROM {APP_SCHEMA}.documents
                               WHERE dataset = ? AND (local_path IS NULL OR NOT verified)""", [dataset]).fetchall()
    ok, bad = 0, []
    for doc_id, filename, path, expected in rows:
        try:
            content, header_sha, ctype = client.download(path)
        except (PbcError, ValueError) as e:
            bad.append({"document_id": doc_id, "error": str(e)})
            continue
        actual = hashlib.sha256(content).hexdigest()
        verified = (header_sha is None or header_sha.lower() == actual) and (expected is None or expected.lower() == actual)
        dest = settings.dataset_dir(dataset) / "docs" / _safe_name(doc_id) / _safe_name(filename)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(content)
        with db.write() as con:
            con.execute(f"""UPDATE {APP_SCHEMA}.documents SET local_path = ?, sha256 = ?, bytes = ?, verified = ?,
                            fetched_at = current_timestamp WHERE dataset = ? AND document_id = ?""",
                        [str(dest), actual, len(content), verified, dataset, doc_id])
        if verified:
            ok += 1
        else:
            bad.append({"document_id": doc_id, "error": "checksum mismatch"})
    return {"downloaded": ok, "failed": bad}


def execute_plan(settings: Settings, db: Database, dataset: str, plan_id: str, client: PbcClient | None = None) -> dict:
    require_dataset(dataset)
    with db.connect() as con:
        row = con.execute(f"SELECT transaction_ids, executed_at FROM {APP_SCHEMA}.doc_plans WHERE plan_id = ? AND dataset = ?",
                          [plan_id, dataset]).fetchone()
    if not row:
        raise PlanNotFound(f"no plan {plan_id!r} for {dataset}: create one with GET /docs/{dataset}/plan")
    ids = row[0]
    have = requested_ids(db, dataset)
    todo = [t for t in ids if t not in have]          # never request an ID twice
    pbc = client or PbcClient(settings, db, dataset)
    result = {"plan_id": plan_id, "requested": [], "already_held": sorted(set(ids) - set(todo)),
              "no_evidence": [], "errors": [], "documents": 0, "stopped": None}
    try:
        try:
            server_units = pbc.usage().get("metered_units")
        except PbcError:
            server_units = None
        size = max(1, settings.pbc.batch_size)
        for i in range(0, len(todo), size):
            batch = todo[i:i + size]
            try:
                body = pbc.request_documents(batch, server_units)
                if server_units is not None:
                    server_units += len(batch)
            except BudgetExceeded as e:
                result["stopped"] = str(e)
                break
            except PbcError as e:
                if e.status == 422 and e.reason == "no_evidence":
                    with db.write() as con:
                        for t in batch:
                            _store_response(con, dataset, t, None, "no_evidence")
                    result["no_evidence"] += batch
                else:
                    result["errors"].append({"ids": batch, "error": str(e)})
                continue
            with db.write() as con:
                for t in batch:   # with batch_size 1 each document maps to exactly this entry
                    docs = _store_response(con, dataset, t, body, "ok")
                    result["documents"] += len(docs)
            result["requested"] += batch
        if settings.pbc.download_documents:
            result["downloads"] = download_missing(settings, db, dataset, pbc)
        result["units_spent_total"] = units_spent(db, dataset, token_fingerprint(settings))
    finally:
        if client is None:
            pbc.close()
    with db.write() as con:
        con.execute(f"UPDATE {APP_SCHEMA}.doc_plans SET executed_at = current_timestamp, result_json = ? WHERE plan_id = ?",
                    [json.dumps(result), plan_id])
    return result


def list_documents(db: Database, dataset: str, transaction_id: str | None = None) -> list[dict]:
    q = f"""SELECT document_id, transaction_ids, filename, content_type, bytes, sha256, verified, local_path IS NOT NULL
            FROM {APP_SCHEMA}.documents WHERE dataset = ?"""
    args: list = [dataset]
    if transaction_id:
        q += " AND list_contains(transaction_ids, ?)"
        args.append(transaction_id)
    with db.connect() as con:
        rows = con.execute(q + " ORDER BY document_id", args).fetchall()
    return [{"document_id": r[0], "transaction_ids": r[1], "filename": r[2], "content_type": r[3], "bytes": r[4],
             "sha256": r[5], "verified": r[6], "downloaded": r[7]} for r in rows]


def entity_sweep_plan(settings: Settings, db: Database, dataset: str, max_units: int | None = None) -> Plan:
    """Entity-first (DRY RUN): one payment per paid party we hold no documents for.

    Some schemes live only in documents (a supplier's bank account redirected, a fictitious supplier onboarded by
    the person who also orders from it). The ledger names only the clerks who processed the payment, so person-driven
    plans never reach them. A payment's documents show the beneficiary account and its holder, the party's bank-change
    notices and who onboarded it: evidence.party_control_findings turns that into findings about the controller.
    The largest payment per party is chosen (most money at stake). Parties already covered by held documents are skipped.
    """
    require_dataset(dataset)
    cash = settings.screening.cash_account_pattern
    have = requested_ids(db, dataset)
    spent = units_spent(db, dataset, token_fingerprint(settings))
    budget = int(settings.pbc.budgets.get(dataset, settings.pbc.default_budget))
    cap = budget - spent if max_units is None else min(max_units, budget - spent)
    E = f"{dataset}._entries"
    with db.connect() as con:
        held_parties = {r[0] for r in con.execute(f"""
            SELECT DISTINCT e.cp_norm FROM {E} e JOIN {APP_SCHEMA}.documents d
              ON d.dataset = ? AND list_contains(d.transaction_ids, e.entry_id) WHERE e.cp_norm <> ''""", [dataset]).fetchall()}
        rows = con.execute(f"""
            SELECT cp_norm, arg_max(entry_id, amount), max(amount), count(*), any_value(counterparty)
            FROM {E}
            WHERE invoice_no IS NOT NULL AND cp_norm <> ''
              AND len(list_filter(coalesce(credit_accounts, []), lambda a: regexp_matches(a, ?))) > 0
            GROUP BY 1 ORDER BY 3 DESC""", [cash]).fetchall()
    picks, skipped = [], []
    for cp, entry, amount, n, party in rows:
        if cp in held_parties or entry in have:
            skipped.append({"person_id": cp, "name": party, "reason": "documents for this party already held"})
            continue
        if len(picks) >= cap:
            skipped.append({"person_id": cp, "name": party, "reason": f"over the unit budget ({cap} units available)"})
            continue
        picks.append({"rank": len(picks) + 1, "person_id": f"party:{cp}", "name": party, "title": "party (entity lead)",
                      "status": "entity", "score": 0.0, "new_units": 1, "triage": None,
                      "entries": [{"entry_id": entry, "voi": round(float(amount or 0), 2), "shared_with": [],
                                   "why": [f"largest of {n} payment(s) to {party}: who controls this party's payment account?"],
                                   "primary_rule": "ENTITY_SWEEP"}]})
    ids = sorted({p["entries"][0]["entry_id"] for p in picks})
    plan_id = "plan-" + hashlib.sha256(f"{dataset}|sweep|{','.join(ids)}".encode()).hexdigest()[:16]
    plan = Plan(plan_id, dataset, len(ids), budget, spent, budget - spent - len(ids), picks, skipped, ids,
                note=f"entity sweep, dry run: nothing has been requested. Execute with POST /docs/{dataset}/plans/{plan_id}/execute?confirm=true")
    with db.write() as con:
        con.execute(f"DELETE FROM {APP_SCHEMA}.doc_plans WHERE plan_id = ? AND executed_at IS NULL", [plan_id])
        if not con.execute(f"SELECT count(*) FROM {APP_SCHEMA}.doc_plans WHERE plan_id = ?", [plan_id]).fetchone()[0]:
            con.execute(f"INSERT INTO {APP_SCHEMA}.doc_plans VALUES (?, ?, ?, ?, ?, current_timestamp, NULL, NULL)",
                        [plan_id, dataset, ids, len(ids), json.dumps(asdict(plan))])
    return plan


# ---------------------------------------------------------------------------------------------------------------
# Scheme sweep: "books made to look better" schemes and payroll ghosts. The ledger names who prepared and approved
# these entries, but the proof (count sheets, capital requests, personnel files) is only in the documents. All
# patterns are generic: account and memo wording comes from config (pbc.scheme_sweep), never a company's names.
# ---------------------------------------------------------------------------------------------------------------
SCHEME_DEFAULTS = {
    "inventory_account": r"(?i)\binventor(y|ies)\b",
    "variance_account": r"(?i)variance|adjust|write.?off|shrink",
    "count_memo": r"(?i)stock count|inventory count|physical count|stocktake",
    "asset_account": r"(?i)property|plant|equipment|fixed asset",
    "service_memo": r"(?i)contractor|professional|maintenance|repair|freight|software|consult|service",
    "payroll_memo": r"(?i)^payroll\b",
    "pay_outlier_ratio": 1.3,
    "max_counts": 20, "max_capex": 10, "max_payroll": 25, "max_wire_payees": 12, "max_dup_suppliers": 10,
    "wire_min_payments": 5,
}


def scheme_sweep_plan(settings: Settings, db: Database, dataset: str, max_units: int | None = None) -> Plan:
    """Scheme sweep (DRY RUN): one entry per scheme lead the person and party plans never reach.

    - stock count adjustments that RAISE inventory, largest first (counted stock that may not be there);
    - services moved into property and equipment, the largest per (preparer, approver, quarter), self-approved first
      (costs capitalised to reach a profit target);
    - payroll records paid above `pay_outlier_ratio` x their title's median and first paid after the ledger opens
      (a record created in-year: ghost-employee lead), one payslip each.
    Entries already requested are skipped; the unit budget is enforced by the client as always.
    """
    require_dataset(dataset)
    cfg = {**SCHEME_DEFAULTS, **(getattr(settings.pbc, "scheme_sweep", None) or {})}
    have = requested_ids(db, dataset)
    spent = units_spent(db, dataset, token_fingerprint(settings))
    budget = int(settings.pbc.budgets.get(dataset, settings.pbc.default_budget))
    cap = budget - spent if max_units is None else min(max_units, budget - spent)
    E, S = f"{dataset}._entries", f"{dataset}._staff"
    leads: list[tuple[str, str, str, str, float]] = []   # (entry, family, subject, why, value)
    with db.connect() as con:
        for e, amt, prep, appr, memo in con.execute(f"""
            SELECT entry_id, amount, preparer_name, approver_name, memo FROM {E}
            WHERE regexp_matches(coalesce(memo, ''), ?)
              AND len(list_filter(coalesce(debit_accounts, []), lambda a: regexp_matches(a, ?) AND NOT regexp_matches(a, ?))) > 0
            ORDER BY amount DESC LIMIT ?""",
                [cfg["count_memo"], cfg["inventory_account"], cfg["variance_account"], int(cfg["max_counts"])]).fetchall():
            leads.append((e, "STOCK_COUNT_GAIN", memo or e, f"count raised inventory by {amt:,.2f} (prepared by {prep}, approved by {appr}): "
                          "who counted, was it amended, do movements or a third-party confirmation support it?", float(amt or 0)))
        for e, amt, prep, appr, q in con.execute(f"""
            SELECT arg_max(entry_id, amount), max(amount), preparer_name, approver_name, strftime(date_trunc('quarter', entry_date), '%Y-Q') ||
                   CAST(quarter(any_value(entry_date)) AS VARCHAR) q
            FROM {E}
            WHERE regexp_matches(coalesce(memo, ''), ?)
              AND len(list_filter(coalesce(debit_accounts, []), lambda a: regexp_matches(a, ?))) > 0
              AND len(list_filter(coalesce(credit_accounts, []), lambda a: regexp_matches(a, ?))) = 0
            GROUP BY preparer_name, approver_name, date_trunc('quarter', entry_date)
            ORDER BY sum(amount) * (CASE WHEN preparer_name = approver_name THEN 3 ELSE 1 END) DESC LIMIT ?""",
                [cfg["service_memo"], cfg["asset_account"], cfg["asset_account"], int(cfg["max_capex"])]).fetchall():
            self_ = " (prepared and approved by the same person)" if prep == appr else ""
            leads.append((e, "SERVICES_CAPITALISED", f"{prep} / {appr} {q}", f"services moved into fixed assets in {q}{self_}: "
                          "capital request, asset number, policy, and whose profit bonus it decides?", float(amt or 0)))
        for e, emp, name, title, pay, med in con.execute(f"""
            WITH p AS (SELECT employee_no, min(entry_date) first_paid, median(amount) pay, arg_min(entry_id, entry_date) first_entry
                       FROM {E} WHERE employee_no IS NOT NULL AND regexp_matches(coalesce(memo, ''), ?) GROUP BY 1),
                 s AS (SELECT p.*, st.name, st.title, median(p.pay) OVER (PARTITION BY st.title) med
                       FROM p JOIN {S} st ON st.employee_no = p.employee_no)
            SELECT first_entry, employee_no, name, title, pay, med FROM s
            WHERE pay > ? * med AND first_paid > (SELECT min(entry_date) FROM {E}) + INTERVAL 31 DAY
            ORDER BY pay / med DESC LIMIT ?""",
                [cfg["payroll_memo"], float(cfg["pay_outlier_ratio"]), int(cfg["max_payroll"])]).fetchall():
            leads.append((e, "PAYROLL_NEW_OUTLIER", name or emp, f"{name} ({title}) first paid in-year at {pay:,.2f}, "
                          f"{pay / med:.1f}x the title median: who created the record, HR hire action, whose account?", float(pay or 0)))
        # recurring payees outside the supplier list paid by wire, ALL prepared by one person (normal recurring payees
        # have several preparers): who keyed the payee, its address vs the registry, the payee's real owners
        cash = settings.screening.cash_account_pattern
        for cp, e, n, tot, prep in con.execute(f"""
            SELECT cp_norm, arg_max(entry_id, amount), count(*), sum(amount), any_value(preparer_name) FROM {E}
            WHERE invoice_no IS NULL AND cp_norm <> '' AND preparer_id IS NOT NULL
              AND len(list_filter(coalesce(credit_accounts, []), lambda a: regexp_matches(a, ?))) > 0
              AND cp_norm NOT IN (SELECT DISTINCT cp_norm FROM {E} WHERE invoice_no IS NOT NULL AND cp_norm <> '')
              AND cp_norm NOT IN (SELECT name_norm FROM {S})
            GROUP BY 1 HAVING count(*) >= ? AND count(DISTINCT preparer_id) = 1
            ORDER BY sum(amount) DESC LIMIT ?""", [cash, int(cfg["wire_min_payments"]), int(cfg["max_wire_payees"])]).fetchall():
            leads.append((e, "SINGLE_PREPARER_PAYEE", cp, f"{n} payments ({tot:,.2f}) to a non-supplier payee, all prepared by {prep}: "
                          "payee address as keyed vs registry, who set it up, whose account?", float(tot or 0)))
        # suppliers with re-keyed duplicate invoices (screening rule) for which no document is held yet: the copy
        for e, amt, cp, n in con.execute(f"""
            WITH h AS (SELECT json_extract_string(details_json, '$.copy_entry') e, amount FROM {APP_SCHEMA}.rule_hits
                       WHERE dataset = ? AND rule_id = 'DUP_INVOICE_REKEYED')
            SELECT arg_max(h.e, h.amount), max(h.amount), x.cp_norm, count(*) FROM h JOIN {E} x ON x.entry_id = h.e
            WHERE x.cp_norm NOT IN (SELECT DISTINCT e2.cp_norm FROM {E} e2 JOIN {APP_SCHEMA}.documents d
                                    ON d.dataset = ? AND list_contains(d.transaction_ids, e2.entry_id) WHERE e2.cp_norm <> '')
            GROUP BY x.cp_norm ORDER BY sum(h.amount) DESC LIMIT ?""", [dataset, dataset, int(cfg["max_dup_suppliers"])]).fetchall():
            leads.append((e, "DUP_SUPPLIER_UNREAD", cp, f"{n} re-keyed duplicate invoice(s) from {cp}, no document held: was the "
                          "copy paid to another account, who filed the bank change?", float(amt or 0)))
    picks, skipped, seen = [], [], set()
    for e, fam, subj, why, val in leads:
        if e in have or e in seen:
            skipped.append({"person_id": e, "name": subj, "reason": "already requested"})
            continue
        if len(picks) >= cap:
            skipped.append({"person_id": e, "name": subj, "reason": f"over the unit budget ({cap} units available)"})
            continue
        seen.add(e)
        picks.append({"rank": len(picks) + 1, "person_id": f"scheme:{fam}:{e}", "name": subj, "title": fam.lower().replace("_", " "),
                      "status": "scheme", "score": 0.0, "new_units": 1, "triage": None,
                      "entries": [{"entry_id": e, "voi": round(val, 2), "shared_with": [], "why": [why], "primary_rule": fam}]})
    ids = sorted(seen)
    plan_id = "plan-" + hashlib.sha256(f"{dataset}|scheme|{','.join(ids)}".encode()).hexdigest()[:16]
    plan = Plan(plan_id, dataset, len(ids), budget, spent, budget - spent - len(ids), picks, skipped, ids,
                note=f"scheme sweep, dry run: nothing has been requested. Execute with POST /docs/{dataset}/plans/{plan_id}/execute?confirm=true")
    with db.write() as con:
        con.execute(f"DELETE FROM {APP_SCHEMA}.doc_plans WHERE plan_id = ? AND executed_at IS NULL", [plan_id])
        if not con.execute(f"SELECT count(*) FROM {APP_SCHEMA}.doc_plans WHERE plan_id = ?", [plan_id]).fetchone()[0]:
            con.execute(f"INSERT INTO {APP_SCHEMA}.doc_plans VALUES (?, ?, ?, ?, ?, current_timestamp, NULL, NULL)",
                        [plan_id, dataset, ids, len(ids), json.dumps(asdict(plan))])
    return plan


def actor_payslip_plan(settings: Settings, db: Database, dataset: str, person_ids: list[str]) -> Plan:
    """Round 2 (DRY RUN): the first payslip of each named employee, to get their personnel file (home address,
    household) and payroll bank history. Used for people whose own act is documented (created a record without HR hire,
    changed someone's payroll account, keyed a payee) but whose link to the money is not shown yet."""
    require_dataset(dataset)
    cfg = {**SCHEME_DEFAULTS, **(getattr(settings.pbc, "scheme_sweep", None) or {})}
    have = requested_ids(db, dataset)
    spent = units_spent(db, dataset, token_fingerprint(settings))
    budget = int(settings.pbc.budgets.get(dataset, settings.pbc.default_budget))
    E, S = f"{dataset}._entries", f"{dataset}._staff"
    picks, skipped = [], []
    with db.connect() as con:
        for pid in person_ids:
            row = con.execute(f"""SELECT st.name, arg_min(e.entry_id, e.entry_date) FROM {S} st JOIN {E} e ON e.employee_no = st.employee_no
                                  WHERE st.person_id = ? AND regexp_matches(coalesce(e.memo, ''), ?) GROUP BY 1""",
                              [pid, cfg["payroll_memo"]]).fetchone()
            if not row:
                skipped.append({"person_id": pid, "name": pid, "reason": "no payslip in the ledger"})
                continue
            name, entry = row
            held = con.execute(f"""SELECT count(*) FROM {APP_SCHEMA}.documents d, {S} st WHERE d.dataset = ? AND st.person_id = ?
                                   AND d.filename ILIKE 'personnel_file-' || st.person_id || '%'""", [dataset, pid]).fetchone()[0]
            if held or entry in have:
                skipped.append({"person_id": pid, "name": name, "reason": "personnel file already held"})
            elif len(picks) >= budget - spent:
                skipped.append({"person_id": pid, "name": name, "reason": "over the unit budget"})
            else:
                picks.append({"rank": len(picks) + 1, "person_id": pid, "name": name, "title": "round 2 (own act documented)",
                              "status": "round2", "score": 0.0, "new_units": 1, "triage": None,
                              "entries": [{"entry_id": entry, "voi": 0.0, "shared_with": [], "primary_rule": "ACTOR_PAYSLIP",
                                           "why": [f"{name}'s personnel file: home address, household, former payroll accounts"]}]})
    ids = sorted({p["entries"][0]["entry_id"] for p in picks})
    plan_id = "plan-" + hashlib.sha256(f"{dataset}|actors|{','.join(ids)}".encode()).hexdigest()[:16]
    plan = Plan(plan_id, dataset, len(ids), budget, spent, budget - spent - len(ids), picks, skipped, ids,
                note="round 2 actor payslips, dry run: nothing has been requested")
    with db.write() as con:
        con.execute(f"DELETE FROM {APP_SCHEMA}.doc_plans WHERE plan_id = ? AND executed_at IS NULL", [plan_id])
        if not con.execute(f"SELECT count(*) FROM {APP_SCHEMA}.doc_plans WHERE plan_id = ?", [plan_id]).fetchone()[0]:
            con.execute(f"INSERT INTO {APP_SCHEMA}.doc_plans VALUES (?, ?, ?, ?, ?, current_timestamp, NULL, NULL)",
                        [plan_id, dataset, ids, len(ids), json.dumps(asdict(plan))])
    return plan


def entries_plan(settings: Settings, db: Database, dataset: str, entries: list[str], label: str,
                 why: dict[str, str] | None = None) -> Plan:
    """DRY RUN plan for an exact list of entries chosen elsewhere (e.g. the final rule set's round 1 / round 2).
    Entries already requested are skipped (never twice); the list is cut at the unit budget. Execute with execute_plan."""
    require_dataset(dataset)
    have = requested_ids(db, dataset)
    spent = units_spent(db, dataset, token_fingerprint(settings))
    budget = int(settings.pbc.budgets.get(dataset, settings.pbc.default_budget))
    todo = [e for e in dict.fromkeys(entries) if e not in have]
    ids = todo[:max(0, budget - spent)]
    skipped = [{"entry_id": e, "reason": "already requested"} for e in dict.fromkeys(entries) if e in have]
    skipped += [{"entry_id": e, "reason": "over the unit budget"} for e in todo[len(ids):]]
    picks = [{"rank": i + 1, "person_id": "", "name": label, "title": label, "status": "rule set", "score": 0.0, "new_units": 1,
              "triage": None, "entries": [{"entry_id": e, "voi": 0.0, "shared_with": [], "primary_rule": label,
                                           "why": [(why or {}).get(e, label)]}]} for i, e in enumerate(ids)]
    plan_id = "plan-" + hashlib.sha256(f"{dataset}|{label}|{','.join(sorted(ids))}".encode()).hexdigest()[:16]
    plan = Plan(plan_id, dataset, len(ids), budget, spent, budget - spent - len(ids), picks, skipped, sorted(ids),
                note=f"{label}, dry run: nothing has been requested")
    with db.write() as con:
        con.execute(f"DELETE FROM {APP_SCHEMA}.doc_plans WHERE plan_id = ? AND executed_at IS NULL", [plan_id])
        if not con.execute(f"SELECT count(*) FROM {APP_SCHEMA}.doc_plans WHERE plan_id = ?", [plan_id]).fetchone()[0]:
            con.execute(f"INSERT INTO {APP_SCHEMA}.doc_plans VALUES (?, ?, ?, ?, ?, current_timestamp, NULL, NULL)",
                        [plan_id, dataset, sorted(ids), len(ids), json.dumps(asdict(plan))])
    return plan
