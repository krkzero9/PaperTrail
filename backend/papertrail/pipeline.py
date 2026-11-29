"""Command-line pipeline for the final-day runbook and the timed rehearsal.

    python -m papertrail.pipeline run <dataset> [--no-model]   ingest -> profile -> screening -> scoring -> plan (DRY RUN)
    python -m papertrail.pipeline investigate <dataset>         read held documents -> cases -> drafts (no units, no accusations)
    python -m papertrail.pipeline reset <dataset> [--keep-docs|--all]

Never spends metered units and never accuses: PBC execution and approval stay in the dashboard / API with
confirm=true and a human. `reset` keeps the document cache by default, because a transaction ID requested
again is charged again (`--all` drops it too and asks for the dataset name to be typed).
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from dataclasses import asdict

from papertrail.config import get_settings, require_dataset
from papertrail.db import APP_SCHEMA, Database

# analysis tables (rebuilt by the pipeline) vs. the paid document cache (never dropped by default)
ANALYSIS_TABLES = ["rule_hits", "rule_runs", "screening_runs", "suspects", "cases", "doc_plans", "accusation_drafts"]
DOC_CACHE_TABLES = ["pbc_requested", "documents", "doc_facts"]


def _step(name: str, timings: dict, fn):
    t0 = time.monotonic()
    print(f"▶ {name} …", flush=True)
    out = fn()
    timings[name] = round(time.monotonic() - t0, 1)
    print(f"  ✓ {name} in {timings[name]} s", flush=True)
    return out


def run(dataset: str) -> dict:
    from papertrail.docs.service import make_plan
    from papertrail.ingest.service import ingest
    from papertrail.profile.service import get_profile
    from papertrail.scoring.service import compute_suspects
    from papertrail.screening.engine import run_screening
    s = get_settings()
    db = Database(s.duckdb_path)
    t: dict[str, float] = {}
    ing = _step("ingest (free downloads)", t, lambda: ingest(s, db, dataset))
    prof = _step("profile", t, lambda: get_profile(s, db, dataset))
    scr = _step("screening", t, lambda: run_screening(s, db, dataset))
    sus = _step("scoring", t, lambda: compute_suspects(s, db, dataset))
    if s.llm.triage.enabled:
        from papertrail.llm.triage import run_triage
        _step("triage (SQL + Gemini, 0 units)", t, lambda: run_triage(s, db, dataset))
    plan = _step("document plan (DRY RUN, 0 units)", t, lambda: make_plan(s, db, dataset))
    p = asdict(prof)
    roles = {r: f"{v['column']} ({v['confidence']})" for r, v in (p.get("roles") or {}).items() if v}
    print(json.dumps({"tables": len(getattr(ing, "tables", []) or []), "profile_roles": roles,
                      "profile_missing": p.get("missing_required"), "profile_warnings": p.get("warnings"),
                      "warnings": scr.warnings, "entries": scr.entries,
                      "candidates": sum(x["status"] == "candidate" for x in sus.suspects),
                      "leads": sum(x["status"] == "lead" for x in sus.suspects),
                      "plan": {"plan_id": plan.plan_id, "units": plan.units, "budget": plan.budget, "spent": plan.spent},
                      "timings_s": t}, indent=1, default=str))
    print(f"\nNext: review the plan, then execute it in the dashboard or with\n"
          f"  POST /docs/{dataset}/plans/{plan.plan_id}/execute?confirm=true   (spends {plan.units} units)")
    return t


def investigate(dataset: str, use_model: bool) -> dict:
    from papertrail.accuse.service import draft_all
    from papertrail.cases.judge import build_cases
    from papertrail.llm.extract import extract_all
    from papertrail.llm.models import token_totals
    s = get_settings()
    db = Database(s.duckdb_path)
    t: dict[str, float] = {}
    ext = _step("read documents (tier 0 code, tier 1 for scans)", t, lambda: extract_all(s, db, dataset, use_model=use_model))
    aud = None
    if s.llm.extract_audit.enabled:
        from papertrail.llm.extract_audit import run_audit
        aud = _step("extraction audit (coverage free; 1 tier-1 spot check per type)", t,
                    lambda: run_audit(s, db, dataset, use_model=use_model))
    cases = _step("cases + judge", t, lambda: build_cases(s, db, dataset, use_model=use_model))
    drafts = _step("accusation drafts (nothing is sent)", t, lambda: draft_all(s, db, dataset, use_model=use_model))
    tok = token_totals(db, dataset)
    audit = None if not aud else {"types": aud["types"], "model_reads": aud["model_reads"], "filled": len(aud["filled"]),
                                  "weak_types": {k: v["agreement"] for k, v in aud["spot_checks"].items()
                                                 if v["agreement"] < s.llm.extract_audit.min_agreement},
                                  "low_coverage": len(aud["low_coverage"])}
    print(json.dumps({"extraction": ext, "extraction_audit": audit, "verdicts": {v: [c["name"] for c in cases if c["verdict"] == v]
                                                      for v in ("knowing", "unclear", "innocent")},
                      "drafts": [{"name": d.get("name"), "confidence": d.get("confidence"), "error": d.get("error")}
                                 for d in drafts],
                      "tokens": tok["tokens_in"] + tok["tokens_out"], "cost_usd": tok["cost_usd"], "timings_s": t},
                     indent=1))
    print("\nNext: open the dashboard, review each draft, approve only what the evidence supports.")
    return t


def reset(dataset: str, drop_docs: bool) -> None:
    s = get_settings()
    db = Database(s.duckdb_path)
    tables = ANALYSIS_TABLES + (DOC_CACHE_TABLES if drop_docs else [])
    with db.write() as con:
        con.execute(f"DROP SCHEMA IF EXISTS {dataset} CASCADE")
        existing = {r[0] for r in con.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = ?", [APP_SCHEMA]).fetchall()}
        for t in tables:
            if t in existing:
                # sent accusations stay: their accusation_id is needed to withdraw, and they are the audit trail
                keep = " AND status NOT IN ('submitted', 'withdrawn', 'sending')" if t == "accusation_drafts" else ""
                con.execute(f"DELETE FROM {APP_SCHEMA}.{t} WHERE dataset = ?{keep}", [dataset])
        if "ingest_tables" in existing:
            con.execute(f"DELETE FROM {APP_SCHEMA}.ingest_tables WHERE dataset = ?", [dataset])
    kept = "kept" if not drop_docs else "DROPPED"
    print(f"reset {dataset}: schema and analysis tables cleared; document cache {kept}; "
          "api_calls and llm_calls (the audit trail) kept.")


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.WARNING)
    ap = argparse.ArgumentParser(prog="papertrail.pipeline")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("run", "investigate", "reset"):
        p = sub.add_parser(name)
        p.add_argument("dataset")
        if name == "investigate":
            p.add_argument("--no-model", action="store_true", help="tier 0 only (no Gemini calls)")
        if name == "reset":
            p.add_argument("--all", action="store_true", help="also drop the paid document cache")
    a = ap.parse_args(argv)
    ds = require_dataset(a.dataset)
    if a.cmd == "run":
        run(ds)
    elif a.cmd == "investigate":
        investigate(ds, use_model=not a.no_model)
    else:
        if a.all and input(f"This drops the paid document cache for {ds}; re-fetching costs units. "
                           f"Type the dataset name to confirm: ").strip() != ds:
            print("aborted")
            return 1
        reset(ds, a.all)
    return 0


if __name__ == "__main__":
    sys.exit(main())
