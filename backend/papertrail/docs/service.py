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
from papertrail.docs.pbc_client import BudgetExceeded, PbcClient, PbcError, units_spent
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


def make_plan(settings: Settings, db: Database, dataset: str, max_units: int | None = None,
              people: list[str] | None = None) -> Plan:
    require_dataset(dataset)
    cfg = settings.pbc
    res = compute_suspects(settings, db, dataset)
    have = requested_ids(db, dataset)
    spent = units_spent(db, dataset)
    budget = int(cfg.budgets.get(dataset, cfg.default_budget))
    cap = budget - spent if max_units is None else min(max_units, budget - spent)

    # how many candidates' strong signals contain each entry (a document that serves two cases is worth more)
    owners: dict[str, set[str]] = defaultdict(set)
    for s in res.suspects:
        for sig in s["signals"]:
            if sig["weight"] >= 0.5:
                for e in sig["entry_ids"]:
                    owners[e].add(s["person_id"])

    chosen: list[str] = []
    out, skipped = [], []
    for s in res.suspects:
        pid = s["person_id"]
        if people and pid not in people:
            continue
        if s["status"] == "lead" and s["score"] < cfg.lead_min_score:
            skipped.append({"person_id": pid, "name": s["name"], "reason": f"lead with score {s['score']} < {cfg.lead_min_score}"})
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
        result["units_spent_total"] = units_spent(db, dataset)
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
