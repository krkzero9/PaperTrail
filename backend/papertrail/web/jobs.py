"""Run the whole pipeline as one background job and watch it live.

POST /pipeline/{dataset}/run starts it (spending units needs confirm=true: a human decision), GET /pipeline/{dataset}
returns the job's log plus live counters read from api_calls / llm_calls since it started, POST .../stop stops it
between stages. It never sends an accusation."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query

from papertrail.config import Settings, require_dataset
from papertrail.db import APP_SCHEMA, Database
from papertrail import jobs
from papertrail.web.auth import require_reviewer
from papertrail.web.deps import db_dep, settings_dep

router = APIRouter(tags=["pipeline"])


def _ds(dataset: str) -> str:
    try:
        return require_dataset(dataset)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


def _live(db: Database, dataset: str, since) -> dict:
    """What happened since the job started, from the call logs (shows progress inside long stages)."""
    out = {"pbc_requests": 0, "units": 0, "downloads": 0, "api_errors": 0, "llm_calls": 0, "tokens": 0, "cost_usd": 0.0,
           "recent": []}
    try:
        with db.connect() as con:
            have = {r[0] for r in con.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = ?",
                                              [APP_SCHEMA]).fetchall()}
            if "api_calls" in have:
                r = con.execute(f"""SELECT count(*) FILTER (WHERE method = 'POST' AND endpoint LIKE '%/pbc'),
                                           coalesce(sum(units), 0),
                                           count(*) FILTER (WHERE method = 'GET' AND endpoint LIKE '%/documents/%'),
                                           count(*) FILTER (WHERE status >= 400 OR error IS NOT NULL AND error <> '')
                                    FROM {APP_SCHEMA}.api_calls WHERE dataset = ? AND ts >= ?""", [dataset, since]).fetchone()
                out.update(pbc_requests=r[0], units=int(r[1]), downloads=r[2], api_errors=r[3])
                out["recent"] += [{"ts": str(t)[11:19], "kind": "api", "text": f"{m} {e.split('/api/')[-1][:60]} → {s}"
                                   + (f" · {u} unit{'s' if u != 1 else ''}" if u else "")}
                                  for t, m, e, s, u in con.execute(
                                      f"""SELECT ts, method, endpoint, status, coalesce(units, 0) FROM {APP_SCHEMA}.api_calls
                                          WHERE dataset = ? AND ts >= ? ORDER BY ts DESC LIMIT 12""", [dataset, since]).fetchall()]
            if "llm_calls" in have:
                r = con.execute(f"""SELECT count(*), coalesce(sum(tokens_in + tokens_out), 0), coalesce(sum(cost_usd), 0)
                                    FROM {APP_SCHEMA}.llm_calls WHERE dataset = ? AND ts >= ?""", [dataset, since]).fetchone()
                out.update(llm_calls=r[0], tokens=int(r[1]), cost_usd=round(float(r[2]), 4))
                out["recent"] += [{"ts": str(t)[11:19], "kind": "llm", "text": f"{st} · {mo} · {ti + to:,} tokens"}
                                  for t, st, mo, ti, to in con.execute(
                                      f"""SELECT ts, step, model, coalesce(tokens_in, 0), coalesce(tokens_out, 0)
                                          FROM {APP_SCHEMA}.llm_calls WHERE dataset = ? AND ts >= ? ORDER BY ts DESC LIMIT 12""",
                                      [dataset, since]).fetchall()]
    except Exception:            # the writer may hold the file for a moment: counters catch up on the next poll
        out["busy"] = True
    out["recent"] = sorted(out["recent"], key=lambda x: x["ts"], reverse=True)[:14]
    return out


@router.post("/pipeline/{dataset}/run")
def run(dataset: str, use_model: bool = True, spend: bool = True, confirm: bool = False, fresh: bool = True,
        settings: Settings = Depends(settings_dep), db: Database = Depends(db_dep),
        user: str = Depends(require_reviewer)) -> dict:
    name = _ds(dataset)
    if spend and not confirm:
        raise HTTPException(400, "This run requests documents and spends metered units. Repeat with ?confirm=true.")
    try:
        job = jobs.start(settings, db, name, use_model=use_model, spend=spend, fresh=fresh)
    except RuntimeError as e:
        raise HTTPException(409, str(e)) from e
    job.log(f"started by {user}: {'rules + Gemini' if use_model else 'rules only'}, "
            f"{'requests documents' if spend else 'no document requests'}; budget {settings.pbc.budgets.get(name)} units")
    return job.view()


@router.get("/pipeline/{dataset}")
def status(dataset: str, db: Database = Depends(db_dep)) -> dict:
    name = _ds(dataset)
    job = jobs.current(name)
    if not job:
        return {"dataset": name, "status": "idle", "stages": jobs.STAGES, "done_stages": [], "skipped": [], "lines": []}
    return job.view() | {"live": _live(db, name, job.started.astimezone().replace(tzinfo=None))}


@router.post("/pipeline/{dataset}/stop")
def stop(dataset: str, user: str = Depends(require_reviewer)) -> dict:
    job = jobs.current(_ds(dataset))
    if not job or job.status != "running":
        raise HTTPException(409, "no run is going for this dataset")
    job.stop.set()
    job.log(f"stop requested by {user}: stops before the next stage", "warn")
    return job.view()


@router.post("/pipeline/{dataset}/step/{step}")
def run_step(dataset: str, step: str, use_model: bool = True, settings: Settings = Depends(settings_dep),
             db: Database = Depends(db_dep), user: str = Depends(require_reviewer)) -> dict:
    """Run one free step (load, screen, rank, triage, judge, drafts) as a job; poll GET /pipeline/job/{id}."""
    name = _ds(dataset)
    if step not in jobs.STEPS:
        raise HTTPException(404, f"unknown step {step!r}; one of {', '.join(jobs.STEPS)}")
    try:
        job = jobs.start_step(settings, db, name, step, use_model=use_model)
    except RuntimeError as e:
        raise HTTPException(409, str(e)) from e
    job.log(f"started by {user}")
    return job.view()


@router.get("/pipeline/job/{job_id}")
def job_status(job_id: str, db: Database = Depends(db_dep)) -> dict:
    job = jobs.by_id(job_id)
    if not job:
        raise HTTPException(404, "no such job (the backend restarted?)")
    return job.view() | {"live": _live(db, job.dataset, job.started.astimezone().replace(tzinfo=None))}


@router.post("/pipeline/{dataset}/finalrules")
def run_finalrules(dataset: str, max_units: int = Query(130, ge=0, le=500), confirm: bool = False, use_model: bool = True,
                   settings: Settings = Depends(settings_dep), db: Database = Depends(db_dep),
                   user: str = Depends(require_reviewer)) -> dict:
    """Run the final rule set as a job (spends up to max_units: needs confirm=true). Poll GET /pipeline/job/{id}."""
    name = _ds(dataset)
    if not confirm:
        raise HTTPException(400, f"This requests documents and spends up to {max_units} metered units. Repeat with ?confirm=true.")
    try:
        job = jobs.start_finalrules(settings, db, name, max_units=max_units, use_model=use_model)
    except RuntimeError as e:
        raise HTTPException(409, str(e)) from e
    job.log(f"started by {user}: at most {max_units} units in this run")
    return job.view()
