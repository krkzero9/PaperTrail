"""Suspect scoring and innocence checks. Zero model calls, zero metered units.

1. Contributions: every rule hit gives each person on it SEVERITY_BASE x ROLE_WEIGHT x volume.
2. Families: independent signals = distinct rule families with a contribution >= SIGNAL_MIN_CONTRIBUTION.
3. Benefit: on flagged entries, does the person (or a related party) receive the money?
4. Innocence: for every flagged entry, everyone who touched it (preparer, approver, beneficiary) is classified:
     benefited > bypassed_controls > initiated_anomaly > approved_within_limits > processed_per_policy
   People whose touches are only the last two, with no benefit and no own signals, are cleared with a reason.
5. Score = 1 - exp(-raw / SCALE), blended with app.ml_scores when that table has rows for the dataset.
Status: "candidate" = >= 2 independent signals AND (benefit or control bypass) -> worth documents (Prompt 4);
        "lead" = anything else above LIST_MIN_SCORE.
"""

from __future__ import annotations

import json
import math
import time
from collections import defaultdict
from dataclasses import dataclass, field

from papertrail.config import Settings, require_dataset
from papertrail.db import APP_SCHEMA, Database, qualified
from papertrail.scoring import weights as W
from papertrail.screening.base import RuleContext
from papertrail.screening.records import RecordCatalog
from papertrail.screening.rules_journals import approval_base
from papertrail.screening.rules_parties import _disclosed_party_sql

CLASS_ORDER = ["benefited", "bypassed_controls", "initiated_anomaly", "approved_within_limits", "processed_per_policy"]
STRONG_BENEFIT = {"paid_directly", "own_employee_number", "interest_party_handled", "possible_relative"}


class NotScreened(LookupError):
    pass


@dataclass
class Params:
    role_weights: dict
    severity_base: dict
    benefit_bonus: dict
    scale: float
    ml_weight: float
    list_min_score: float

    @classmethod
    def from_settings(cls, s: Settings) -> "Params":
        c = s.scoring
        rw = {k: dict(v) for k, v in W.ROLE_WEIGHTS.items()}
        for rule, roles in c.role_weights.items():
            rw.setdefault(rule, {}).update(roles)
        return cls(rw, {**W.SEVERITY_BASE, **c.severity_base}, {**W.BENEFIT_BONUS, **c.benefit_bonus},
                   c.scale or W.SCALE, W.ML_WEIGHT if c.ml_weight is None else c.ml_weight,
                   W.LIST_MIN_SCORE if c.list_min_score is None else c.list_min_score)

    def weight(self, rule: str, role: str) -> float:
        return self.role_weights.get(rule, {}).get(role, W.DEFAULT_ROLE_WEIGHT)


@dataclass
class SuspectsResult:
    dataset: str
    suspects: list[dict] = field(default_factory=list)
    cleared: list[dict] = field(default_factory=list)
    params: dict = field(default_factory=dict)
    ml_blended: bool = False
    duration_ms: int = 0


def _money(x: float | None) -> str:
    return "unlimited" if x is None or x >= 1e17 else f"{x:,.2f}"


def _catalog(con, dataset: str) -> RecordCatalog:
    row = con.execute(f"SELECT catalog_json FROM {APP_SCHEMA}.screening_runs WHERE dataset = ?", [dataset]).fetchone()
    if not row:
        raise NotScreened(f"screening has not run for {dataset}: POST /screening/{dataset}/run")
    cat = RecordCatalog()
    data = json.loads(row[0])
    from papertrail.screening.records import FoundTable
    cat.found = {k: FoundTable(**v) for k, v in data["found"].items()}
    cat.missing = data["missing"]
    return cat


def _ml_scores(con, dataset: str) -> dict[str, float]:
    exists = con.execute("SELECT count(*) FROM duckdb_tables() WHERE schema_name = ? AND table_name = 'ml_scores'",
                         [APP_SCHEMA]).fetchone()[0]
    if not exists:
        return {}
    rows = con.execute(f"""SELECT person_id, arg_max(score, created_at) FROM {APP_SCHEMA}.ml_scores
                           WHERE dataset = ? GROUP BY 1""", [dataset]).fetchall()
    return {p: max(0.0, min(1.0, float(s))) for p, s in rows if s is not None}


FAMILY_TEXT = {"approval": "approval controls", "duplicate": "duplicate invoices", "splitting": "amounts split under a limit",
               "payroll": "payroll after leaving", "related_party": "related-party links", "shell_payee": "payees outside master data",
               "revenue": "revenue / credit notes", "timing": "unusual timing or accounts"}
BENEFIT_TEXT = {"paid_directly": "was paid directly", "own_employee_number": "entries under their own employee number",
                "interest_party_handled": "handled entries of a party they declared an interest in",
                "possible_relative": "payee shares their surname", "interest_party_not_handled": "declared party was paid by others"}


def _summary(s: dict) -> str:
    """Template text (no model): why this person is on the list, and what is still missing."""
    fams = ", ".join(FAMILY_TEXT.get(f, f) for f in s["families"]) or "none"
    parts = [f"{s['independent_signals']} independent signal(s): {fams}."]
    inv = s["involvement"]
    if inv.get("bypassed_controls"):
        parts.append(f"Bypassed a control on {inv['bypassed_controls']} flagged entries.")
    if inv.get("initiated_anomaly"):
        parts.append(f"Prepared the anomaly on {inv['initiated_anomaly']} flagged entries.")
    strong = [b for b in s["benefit"] if b["type"] in STRONG_BENEFIT]
    if strong:
        parts.append("Benefit: " + "; ".join(f"{BENEFIT_TEXT[b['type']]} ({b['n_entries']} entries, {b['amount']:,.2f})"
                                             for b in strong) + ".")
    else:
        parts.append("No benefit to them visible in the ledger yet: documents must show who received the money.")
    if s["cleared_nearby"]:
        parts.append("Cleared around them: " + "; ".join(f"{c['name'] or c['person_id']} ({c['title'] or '?'})"
                                                          for c in s["cleared_nearby"][:3]) + ".")
    if s["status"] == "lead":
        parts.append("Lead only: needs a second independent signal or proof of benefit/bypass.")
    return " ".join(parts)


def compute_suspects(settings: Settings, db: Database, dataset: str) -> SuspectsResult:
    require_dataset(dataset)
    t0 = time.monotonic()
    P = Params.from_settings(settings)
    res = SuspectsResult(dataset, params={"scale": P.scale, "ml_weight": P.ml_weight, "list_min_score": P.list_min_score})
    E = qualified(dataset, "_entries")
    with db.write() as con:
        cat = _catalog(con, dataset)
        ctx = RuleContext(dataset=dataset, cfg=settings.screening, catalog=cat)
        hits = con.execute(f"""SELECT rule_id, severity, hit_key, persons_json, entry_ids, n_entries, amount, explanation
                               FROM {APP_SCHEMA}.rule_hits WHERE dataset = ?""", [dataset]).fetchall()
        staff = {r[0]: {"name": r[1], "title": r[2], "department": r[3]} for r in con.execute(
            f"SELECT person_id, name, title, department FROM {qualified(dataset, '_staff')}").fetchall()} \
            if cat.has("staff") else {}

        # ---- 1+2: contributions per person, owners per entry
        contrib: dict[str, list[dict]] = defaultdict(list)
        owners: dict[str, set[str]] = defaultdict(set)          # entry -> persons who own the anomaly on it
        flagged: set[str] = set()                               # entries in H/M hits
        bypass_owner: set[tuple[str, str]] = set()              # (person, entry) where owning the hit = a bypass
        for rule_id, sev, key, persons_json, eids, n, amount, expl in hits:
            if sev in ("H", "M"):
                flagged.update(eids)
            vol = min(1.5, 1 + 0.25 * math.log10(max(1, n or 1)))
            for p in json.loads(persons_json or "[]"):
                w = P.weight(rule_id, p["role"])
                c = P.severity_base.get(sev, 0.5) * w * vol
                contrib[p["id"]].append({"rule_id": rule_id, "family": W.FAMILIES.get(rule_id, "other"), "severity": sev,
                                         "role": p["role"], "weight": w, "contribution": round(c, 3), "hit_key": key,
                                         "explanation": expl, "entry_ids": eids[:20], "n_entries": n, "amount": amount})
                if c >= W.SIGNAL_MIN_CONTRIBUTION and w >= W.SIGNAL_MIN_WEIGHT:   # owns the anomaly on these entries
                    for e in eids:
                        owners[e].add(p["id"])
                        if rule_id in W.BYPASS_RULES:
                            bypass_owner.add((p["id"], e))

        con.execute("CREATE OR REPLACE TEMP TABLE _flagged (entry_id VARCHAR)")
        if flagged:
            con.executemany("INSERT INTO _flagged VALUES (?)", [[e] for e in sorted(flagged)])

        # ---- 3: benefit links on flagged entries
        benefits: dict[str, list[tuple]] = defaultdict(list)
        if cat.has("staff"):
            S = qualified(dataset, "_staff")
            parts = [f"""SELECT s.person_id, 'paid_directly', e.entry_id, e.amount FROM fe e JOIN {S} s ON s.name_norm = e.cp_norm
                         WHERE e.employee_no IS NULL AND e.cp_norm <> ''""",
                     f"""SELECT s.person_id, 'own_employee_number', e.entry_id, e.amount FROM fe e JOIN {S} s ON s.employee_no = e.employee_no""",
                     f"""SELECT s.person_id, 'possible_relative', e.entry_id, e.amount FROM fe e
                         JOIN (SELECT *, list_last(string_split(name_norm, ' ')) AS surname FROM {S}) s
                           ON s.person_id IN (e.preparer_id, e.approver_id)
                         WHERE length(s.surname) >= 4 AND e.cp_norm <> s.name_norm
                           AND list_contains(string_split(e.cp_norm, ' '), s.surname)"""]
            if cat.has("disclosures"):
                parts.append(f"""SELECT d.person_id, CASE WHEN d.person_id IN (e.preparer_id, e.approver_id)
                                       THEN 'interest_party_handled' ELSE 'interest_party_not_handled' END, e.entry_id, e.amount
                                 FROM fe e JOIN ({_disclosed_party_sql(ctx)}) d ON d.party_norm = e.cp_norm""")
            rows = con.execute(f"""WITH fe AS (SELECT e.* FROM {E} e JOIN _flagged USING (entry_id))
                                   {' UNION ALL '.join(parts)}""").fetchall()
            for pid, kind, eid, amt in rows:
                if pid:
                    benefits[pid].append((kind, eid, amt))

        # ---- 4: who touched each flagged entry, with the approver's limits
        if cat.has("staff", "limits"):
            q = approval_base(ctx) + f"""
                SELECT e.entry_id, e.preparer_id, e.approver_id, e.amount, ap.own_limit, ap.deleg_limit, ap.has_limit_row
                FROM {E} e JOIN _flagged USING (entry_id) LEFT JOIN ap USING (entry_id)"""
        else:
            q = f"""SELECT e.entry_id, e.preparer_id, e.approver_id, e.amount, NULL, NULL, false
                    FROM {E} e JOIN _flagged USING (entry_id)"""
        touches = con.execute(q).fetchall()

        benefit_by_entry: dict[tuple[str, str], str] = {}
        for pid, items in benefits.items():
            for kind, eid, _ in items:
                if kind in STRONG_BENEFIT:
                    benefit_by_entry[(pid, eid)] = kind

        # classification per (person, entry)
        cls: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
        limit_of: dict[str, float | None] = {}
        anomaly_owner: dict[str, set[str]] = {}
        for eid, prep, appr, amount, own_limit, deleg, has_row in touches:
            anomaly_owner[eid] = owners.get(eid, set())
            people = {}
            if prep:
                people[prep] = "preparer"
            if appr:
                people[appr] = "approver" if appr != prep else "self"
            for pid in [p for (p, e) in benefit_by_entry if e == eid]:
                people.setdefault(pid, "beneficiary")
            for pid, role in people.items():
                if (pid, eid) in benefit_by_entry:
                    c = "benefited"
                elif role == "self":
                    c = "bypassed_controls"
                elif role == "approver" and has_row and (
                        (own_limit == 0 and (deleg is None or amount > deleg)) or
                        (own_limit is not None and amount > own_limit and (deleg is None or amount > deleg))):
                    c = "bypassed_controls"
                elif (pid, eid) in bypass_owner:
                    c = "bypassed_controls"
                elif pid in anomaly_owner[eid]:
                    c = "initiated_anomaly"
                elif role == "approver":
                    c = "approved_within_limits"
                    limit_of[pid] = own_limit
                else:
                    c = "processed_per_policy"
                cls[pid][c].append(eid)

        # ---- 5: score
        ml = _ml_scores(con, dataset)
        res.ml_blended = bool(ml)
        people_all = set(contrib) | set(benefits) | set(cls)
        scored: dict[str, dict] = {}
        for pid in people_all:
            items = sorted(contrib.get(pid, []), key=lambda x: -x["contribution"])
            fam: dict[str, list[float]] = defaultdict(list)
            for it in items:
                fam[it["family"]].append(it["contribution"])
            raw = 0.0
            for vals in fam.values():
                raw += min(vals[0] + W.FAMILY_EXTRA_FACTOR * sum(vals[1:]), W.FAMILY_CAP * vals[0])
            signal_fams = sorted({it["family"] for it in items
                                  if it["contribution"] >= W.SIGNAL_MIN_CONTRIBUTION and it["weight"] >= W.SIGNAL_MIN_WEIGHT})
            ben = defaultdict(lambda: {"entries": [], "amount": 0.0})
            for kind, eid, amt in benefits.get(pid, []):
                ben[kind]["entries"].append(eid)
                ben[kind]["amount"] += amt or 0.0
            bonus = max([P.benefit_bonus.get(k, 0.0) for k in ben] or [0.0])
            raw += bonus
            rule_score = 1 - math.exp(-raw / P.scale)
            score = (1 - P.ml_weight) * rule_score + P.ml_weight * ml[pid] if pid in ml else rule_score
            c = cls.get(pid, {})
            bypass = len(c.get("bypassed_controls", []))
            strong_benefit = any(k in STRONG_BENEFIT for k in ben)
            top = items[0]["contribution"] if items else 0.0
            status = ("candidate" if (len(signal_fams) >= 2 and (strong_benefit or bypass))
                      or (len(signal_fams) >= 1 and strong_benefit and top >= W.SOLO_CANDIDATE_MIN) else "lead")
            scored[pid] = {
                "person_id": pid, **staff.get(pid, {"name": None, "title": None, "department": None}),
                "score": round(score, 3), "rule_score": round(rule_score, 3), "ml_score": ml.get(pid), "raw": round(raw, 2),
                "status": status, "independent_signals": len(signal_fams), "families": signal_fams,
                "benefit": [{"type": k, "n_entries": len(v["entries"]), "amount": round(v["amount"], 2),
                             "entry_ids": sorted(set(v["entries"]))[:20]} for k, v in ben.items()],
                "involvement": {k: len(set(c.get(k, []))) for k in CLASS_ORDER if c.get(k)},
                "signals": items,
                "key_entries": sorted({e for k in ("benefited", "bypassed_controls", "initiated_anomaly") for e in c.get(k, [])})[:40],
            }

        # ---- innocence: who is cleared, and the people around each suspect
        def clear_reason(pid: str, entries: set[str] | None = None) -> str | None:
            s, c = scored.get(pid), cls.get(pid, {})
            sel = lambda k: [e for e in c.get(k, []) if entries is None or e in entries]
            if any(sel(k) for k in ("benefited", "bypassed_controls", "initiated_anomaly")):
                return None
            if s and s["independent_signals"] > 0 and entries is None:
                return None
            parts = []
            if sel("approved_within_limits"):
                lim = limit_of.get(pid)
                within = ("with unlimited authority" if lim is None or lim >= 1e17 else f"within their limit of {_money(lim)}")
                parts.append(f"approved {len(set(sel('approved_within_limits')))} flagged entries {within}, "
                             "none prepared by themselves")
            if sel("processed_per_policy"):
                owners_here = sorted({o for e in sel("processed_per_policy") for o in anomaly_owner.get(e, set()) if o != pid})
                parts.append(f"prepared {len(set(sel('processed_per_policy')))} flagged entries as routine processing"
                             + (f"; the anomaly is owned by {', '.join(owners_here[:3])}" if owners_here else ""))
            if not parts:
                return None
            return "; ".join(parts) + "; no payment to them or a related party"

        for pid, s in scored.items():
            mine = set(s["key_entries"])
            around = defaultdict(set)
            for eid, prep, appr, *_ in touches:
                if eid in mine:
                    for other in (prep, appr):
                        if other and other != pid:
                            around[other].add(eid)
            s["cleared_nearby"] = []
            s["also_involved"] = []
            for other, eids in sorted(around.items(), key=lambda kv: -len(kv[1])):
                reason = clear_reason(other, eids)
                info = {"person_id": other, "name": staff.get(other, {}).get("name"),
                        "title": staff.get(other, {}).get("title"), "n_entries": len(eids)}
                other_status = scored.get(other, {}).get("status")
                if reason and other_status != "candidate":
                    s["cleared_nearby"].append({**info, "reason": "for these entries: " + reason})
                else:   # a candidate in their own right is never shown as cleared
                    s["also_involved"].append({**info, "score": scored.get(other, {}).get("score"), "status": other_status,
                                               "note": ("on these entries: " + reason) if reason else None})
            s["cleared_nearby"] = s["cleared_nearby"][:10]
            s["also_involved"] = s["also_involved"][:10]

        cleared_ids = set()
        for pid in sorted(people_all):
            r = clear_reason(pid)
            if r:   # touched flagged entries only by processing / approving within limits, no own signal, no benefit
                cleared_ids.add(pid)
                res.cleared.append({"person_id": pid, **staff.get(pid, {"name": None, "title": None, "department": None}),
                                    "reason": r, "rule_score": scored[pid]["rule_score"],
                                    "involvement": scored[pid]["involvement"]})
        res.cleared.sort(key=lambda c: -sum(c["involvement"].values()))
        ranked = sorted((s for s in scored.values() if s["score"] >= P.list_min_score and s["person_id"] not in cleared_ids),
                        key=lambda s: (s["status"] != "candidate", -s["score"]))
        for i, s in enumerate(ranked, 1):
            s["rank"] = i
            s["summary"] = _summary(s)
        res.suspects = ranked
        res.duration_ms = int((time.monotonic() - t0) * 1000)

        con.execute(f"""CREATE TABLE IF NOT EXISTS {APP_SCHEMA}.suspects (dataset VARCHAR, person_id VARCHAR, rank INTEGER,
                        score DOUBLE, status VARCHAR, signals INTEGER, payload_json VARCHAR, computed_at TIMESTAMP,
                        PRIMARY KEY (dataset, person_id))""")
        con.execute(f"DELETE FROM {APP_SCHEMA}.suspects WHERE dataset = ?", [dataset])
        if ranked:
            con.executemany(f"INSERT INTO {APP_SCHEMA}.suspects VALUES (?, ?, ?, ?, ?, ?, ?, current_timestamp)",
                            [[dataset, s["person_id"], s["rank"], s["score"], s["status"], s["independent_signals"],
                              json.dumps(s, default=str)] for s in ranked])
    return res
