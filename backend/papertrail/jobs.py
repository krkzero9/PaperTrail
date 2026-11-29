"""The whole pipeline as one background job with a live log: load -> screen -> rank -> triage -> documents (triage plan,
entity sweep, scheme sweep, record creators' payslips) -> team rule engine -> judge -> drafts. Routes: web/jobs.py.

It writes a live log (`log(text)`) that the dashboard polls, and stops between stages when asked. Units are spent only
through `execute_plan`, so the PBC client's budget cap, idempotency keys and "never twice" cache still apply.
It NEVER sends an accusation: drafts wait for a person to sign them in the UI.
"""
from __future__ import annotations

import threading
import time
from collections.abc import Callable
import logging
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlsplit

from papertrail.config import Settings
from papertrail.db import Database

STAGES = ["Load the books", "Screen the ledger", "Rank the suspects", "Request documents (final rule set)",
          "Team rule engine", "Apply the gate and judge", "Draft accusations"]
RULESET_CAP = 130          # units one run of the final rule set may spend (round 1 + round 2); the dataset budget still caps


class Stopped(Exception):
    pass


@dataclass
class Job:
    dataset: str
    use_model: bool
    spend: bool
    label: str = "Run the whole pipeline"
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    started: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    status: str = "running"                  # running | done | failed | stopped
    stage: str = ""
    done_stages: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    lines: list[dict] = field(default_factory=list)
    summary: dict = field(default_factory=dict)
    stop: threading.Event = field(default_factory=threading.Event)
    finished: datetime | None = None

    def log(self, text: str, level: str = "info") -> None:
        self.lines.append({"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "stage": self.stage,
                           "level": level, "text": text})
        del self.lines[:-400]

    def view(self) -> dict:
        return {"id": self.id, "label": self.label, "dataset": self.dataset, "status": self.status, "stage": self.stage, "stages": STAGES if self.label == "Run the whole pipeline" else [self.label],
                "done_stages": self.done_stages, "skipped": self.skipped, "use_model": self.use_model, "spend": self.spend,
                "started": self.started.isoformat(timespec="seconds"),
                "finished": self.finished.isoformat(timespec="seconds") if self.finished else None,
                "lines": self.lines[-200:], "summary": self.summary}


def _has(db: Database, schema: str, table: str) -> bool:
    with db.connect() as con:
        return bool(con.execute("SELECT 1 FROM information_schema.tables WHERE table_schema = ? AND table_name = ?",
                                [schema, table]).fetchone())


def run_pipeline(settings: Settings, db: Database, job: Job) -> None:
    """Run every stage in order; each stage logs what it did. Raises nothing: the outcome is on the job."""
    from papertrail.accuse.service import draft_all
    from papertrail.cases.judge import build_cases
    from papertrail.docs.service import token_fingerprint, units_spent
    from papertrail.finalrules import service as finalrules
    from papertrail.ingest.service import ingest
    from papertrail.llm.extract import extract_all
    from papertrail.teamrules.service import run_engine
    from papertrail.web.screening import _run as screen
    from papertrail.web.suspects import _compute as rank

    ds, log = job.dataset, job.log
    fp = token_fingerprint(settings)
    budget = settings.pbc.budgets.get(ds)

    def stage(name: str) -> None:
        if job.stop.is_set():
            raise Stopped
        if job.stage and job.stage not in job.done_stages:
            job.done_stages.append(job.stage)
        job.stage = name
        log("started")

    try:
        stage(STAGES[0])
        if _has(db, ds, "ledger"):
            log("ledger and records already loaded (free downloads kept)")
        else:
            r = ingest(settings, db, ds, refresh=False)
            log(f"loaded {len(r.tables)} tables")

        stage(STAGES[1])
        t = time.time()
        r = screen(settings, db, ds)
        log(f"24 ledger SQL rules in {time.time() - t:.0f} s: " + str({k: v for k, v in r.items() if isinstance(v, (int, float, str))})[:200])

        stage(STAGES[2])
        r = rank(settings, db, ds)
        log(f"{len(r['suspects'])} suspects ranked")

        stage(STAGES[3])
        if job.spend:
            cap = min(RULESET_CAP, max(0, (budget or 0) - units_spent(db, ds, fp)))
            log(f"free rules pick round 1, round 2 follows the documented acts; at most {cap} units in this run")
            res = finalrules.run(settings, db, ds, max_units=cap, say=log, use_model=job.use_model)
        else:                                    # no spending: re-apply the rules to the documents already held (0 units)
            log("spending is off: applying the rule set to the documents already held")
            finalrules.prepare(settings, ds)
            extract_all(settings, db, ds, use_model=job.use_model)
            log(f"documents held: {finalrules.export_docs(settings, db, ds)}")
            res = finalrules.dry_run(settings, ds)
            log(f"would request {len(res['round1'])} round-1 and {len(res['round2'])} round-2 entries")
        log(f"stored: {finalrules.store(settings, db, ds)}")
        for d in res["drafts"]:
            log(f"accusation-ready: {d['name']}")

        stage(STAGES[4])
        try:
            r = run_engine(settings, db, ds)
            log("second opinion: " + str({k: v for k, v in r.items() if isinstance(v, (int, float, str))})[:200])
        except Exception as e:      # the cross-check never blocks judging
            log(f"team engine skipped: {e}"[:300], "warn")

        stage(STAGES[5])
        t = time.time()
        cases = build_cases(settings, db, ds, use_model=job.use_model)
        knowing = [c for c in cases if c["verdict"] == "knowing"]
        log(f"{len(cases)} cases in {time.time() - t:.0f} s: {len(knowing)} accusation-ready, "
            f"{sum(c['verdict'] == 'unclear' for c in cases)} open, {sum(c['verdict'] == 'innocent' for c in cases)} cleared")
        for c in knowing:
            log(f"ready: {c['name']} ({c['title']}): {', '.join((c.get('ruleset') or {}).get('money_rules', []))}")
        for c in cases:
            rs = c.get("ruleset") or {}
            if rs.get("our_verdict") == "knowing" and not rs.get("ready"):
                log(f"held back by the gate: {c['name']}: {c['tier0']['reasons'][0][:160]}", "warn")

        stage(STAGES[6])
        d = draft_all(settings, db, ds)
        log(f"{len(d)} drafts written; nothing sent")
        job.done_stages.append(job.stage)
        job.summary = {"cases": len(cases), "proven": len(knowing), "drafts": len(d), "units": units_spent(db, ds, fp),
                       "budget": budget}
        job.status = "done"
    except Stopped:
        job.log("stopped on request before this stage", "warn")
        job.status = "stopped"
    except Exception as e:
        job.log(f"failed: {type(e).__name__}: {e}"[:500], "error")
        job.status = "failed"
    finally:
        job.finished = datetime.now(timezone.utc)


_JOBS: dict[str, Job] = {}          # latest job per dataset
_BY_ID: dict[str, Job] = {}
_LOCK = threading.Lock()
_THREAD_JOB: dict[int, Job] = {}    # thread -> job, so log records land in the job that made them


def _short(record: logging.LogRecord) -> str | None:
    """One readable line for the UI. HTTP lines keep method, host and path only (never a query string or header)."""
    msg = record.getMessage()
    if record.name.startswith("httpx"):
        m = re.match(r'HTTP Request: (\w+) (\S+) "HTTP/[\d.]+ (\d+)', msg)
        if not m:
            return None
        method, url, code = m.groups()
        u = urlsplit(url)
        q = parse_qs(u.query).get("query", [""])[0]
        if q:                                            # ClickHouse: show the statement head only
            return f"ClickHouse {' '.join(q.split()[:4])[:90]} → {code}"
        host = u.hostname or ""
        if "generativelanguage" in host:
            return f"Gemini {u.path.rsplit('/', 1)[-1].split(':')[0]} → {code}"
        if host in ("127.0.0.1", "localhost"):
            return f"ClickHouse {method} → {code}" if u.port == 8123 else None
        return f"{method} {host}{u.path[:80]} → {code}"
    if record.levelno < logging.INFO:
        return None
    return f"{record.name.removeprefix('papertrail.')}: {msg}"[:300]


class _Capture(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        job = _THREAD_JOB.get(record.thread or 0)
        if job is None:
            return
        try:
            line = _short(record)
        except Exception:
            return
        if line:
            job.log(line, "error" if record.levelno >= logging.ERROR else "warn" if record.levelno >= logging.WARNING else "detail")


_handler = _Capture(level=logging.INFO)
if not any(isinstance(h, _Capture) for h in logging.getLogger().handlers):
    logging.getLogger().addHandler(_handler)
for _name in ("papertrail", "httpx"):
    if logging.getLogger(_name).getEffectiveLevel() > logging.INFO:
        logging.getLogger(_name).setLevel(logging.INFO)


def start(settings: Settings, db: Database, dataset: str, use_model: bool, spend: bool,
          runner: Callable[[Settings, Database, Job], None] = run_pipeline, label: str = "Run the whole pipeline") -> Job:
    """Start a job in a background thread; one job at a time across datasets (DuckDB has one writer)."""
    with _LOCK:
        if any(j.status == "running" for j in _JOBS.values()):
            busy = next(j for j in _JOBS.values() if j.status == "running")
            raise RuntimeError(f"'{busy.label}' is still running on {busy.dataset}")
        job = Job(dataset=dataset, use_model=use_model, spend=spend, label=label)
        _JOBS[dataset] = job
        _BY_ID[job.id] = job

    def go() -> None:
        _THREAD_JOB[threading.get_ident()] = job
        try:
            runner(settings, db, job)
        finally:
            _THREAD_JOB.pop(threading.get_ident(), None)
            if job.status == "running":
                job.status = "done"
            job.finished = job.finished or datetime.now(timezone.utc)

    threading.Thread(target=go, name=f"job-{job.id}", daemon=True).start()
    return job


def current(dataset: str) -> Job | None:
    return _JOBS.get(dataset)


def by_id(job_id: str) -> Job | None:
    return _BY_ID.get(job_id)


# ---- single steps (the Pipeline page's per-step buttons), each a job with its own live log ----

def _step(label: str, body: Callable[[Settings, Database, Job], None]) -> Callable[[Settings, Database, Job], None]:
    def runner(settings: Settings, db: Database, job: Job) -> None:
        job.stage = label
        t = time.time()
        try:
            body(settings, db, job)
            job.done_stages.append(label)
            job.log(f"finished in {time.time() - t:.1f} s")
            job.status = "done"
        except Exception as e:
            job.log(f"failed: {type(e).__name__}: {str(e).splitlines()[0] if str(e) else ''}"[:400], "error")
            job.status = "failed"
    return runner


def _load(settings: Settings, db: Database, job: Job) -> None:
    from papertrail.ingest.service import ingest
    ds = job.dataset
    job.log("downloading ledger and records if missing (free), unpacking, loading every CSV into DuckDB")
    r = ingest(settings, db, ds, refresh=False)
    for t in r.tables:
        job.log(f"DuckDB {ds}.{t['table']}: {t['rows']:,} rows, {t['columns']} columns")
    job.log(f"{len(r.tables)} tables in DuckDB schema {ds}; copying them into ClickHouse")
    try:
        from papertrail.web.clickhouse import _ch
        from papertrail.clickhouse.loader import load_dataset
        with _ch(settings) as ch:
            c = load_dataset(settings, db, ds, ch)
        job.log(f"ClickHouse: {len(c.get('tables', []))} tables loaded in {(c.get('ms') or 0) / 1000:.2f} s")
    except Exception as e:
        job.log(f"ClickHouse skipped: {e}"[:300], "warn")


def _screen(settings: Settings, db: Database, job: Job) -> None:
    from papertrail.screening.engine import ALL_RULES
    from papertrail.web.screening import _run
    ds = job.dataset
    job.log(f"running the {len(ALL_RULES)} ledger SQL rules in DuckDB (document rules run later, in 'Read documents and judge')")
    r = _run(settings, db, ds)
    for k, v in r.items():
        if isinstance(v, (int, float, str)):
            job.log(f"{k}: {v}")
    try:
        from papertrail.web.clickhouse import _ch
        from papertrail.clickhouse.runner import run_clickhouse_screening
        job.log("running the same rules on ClickHouse and checking they find the same hits")
        with _ch(settings) as ch:
            c = run_clickhouse_screening(settings, db, ds, load=True, ch=ch)
        job.log(f"ClickHouse parity: {c.get('parity_ok')}/{c.get('rules_ok')} rules identical")
    except Exception as e:
        job.log(f"ClickHouse skipped: {e}"[:300], "warn")


def _rank(settings: Settings, db: Database, job: Job) -> None:
    from papertrail.web.suspects import _compute
    r = _compute(settings, db, job.dataset)
    job.log(f"{len(r['suspects'])} suspects ranked, {r.get('cleared', 0) if not isinstance(r.get('cleared'), list) else len(r['cleared'])} cleared")
    for x in r["suspects"][:8]:
        job.log(f"#{x.get('rank', '?')} {x.get('name')} ({x.get('title') or ''}) score {x.get('score', 0):.2f}")


def _triage(settings: Settings, db: Database, job: Job) -> None:
    from papertrail.llm.triage import run_triage
    rows = run_triage(settings, db, job.dataset)
    for r in rows:
        job.log(f"{r['name']}: worth {r.get('worth')}, priority {r.get('priority')}{' · VETOED' if r.get('vetoed') else ''}")
    job.log(f"{len(rows)} suspects triaged, {sum(1 for r in rows if r.get('vetoed'))} vetoed")


def _judge(settings: Settings, db: Database, job: Job) -> None:
    from papertrail.cases.judge import build_cases
    from papertrail.llm.extract import extract_all
    ds, um = job.dataset, job.use_model
    job.log("reading every downloaded document once (HTML/CSV by code, scans by the cheapest model; cached)")
    ext = extract_all(settings, db, ds, use_model=um)
    job.log("read: " + ", ".join(f"{k} {v}" for k, v in ext.items() if isinstance(v, (int, float))))
    if um and settings.llm.extract_audit.enabled:
        from papertrail.llm.extract_audit import run_audit
        job.log("reading check: spot-checking extracted fields")
        run_audit(settings, db, ds, use_model=um)
    try:
        from papertrail.teamrules.service import run_engine
        job.log("team rule engine (66 document rules) on the same documents")
        r = run_engine(settings, db, ds)
        job.log("team engine: " + str({k: v for k, v in r.items() if isinstance(v, (int, float, str))})[:240])
    except Exception as e:
        job.log(f"team engine skipped: {e}"[:300], "warn")
    try:
        from papertrail.finalrules import service as finalrules
        finalrules.prepare(settings, ds)
        job.log(f"final rule set on the documents held (0 units): {finalrules.export_docs(settings, db, ds)}")
        res = finalrules.dry_run(settings, ds, skip_free=(finalrules.workspace(settings) / "analysis" / "out" / ds / "case_leads.csv").exists())
        job.log(f"final rule set: {finalrules.store(settings, db, ds)}; would still request {len(res['round1'])} round-1, {len(res['round2'])} round-2")
    except Exception as e:
        job.log(f"final rule set skipped: {e}"[:300], "warn")
    job.log("judging: the final rule set's gate decides; our 20 document rules and the team engine are shown as support")
    cases = build_cases(settings, db, ds, use_model=um)
    k = [c for c in cases if c["verdict"] == "knowing"]
    for c in sorted(k, key=lambda c: -c["confidence"]):
        job.log(f"proven: {c['name']} ({c['title']}) {c['confidence']:.2f}")
    job.log(f"{len(cases)} cases: {len(k)} proven, {sum(c['verdict'] == 'unclear' for c in cases)} open, "
            f"{sum(c['verdict'] == 'innocent' for c in cases)} cleared")
    job.summary = {"cases": len(cases), "proven": len(k)}


def _drafts(settings: Settings, db: Database, job: Job) -> None:
    from papertrail.accuse.service import draft_all
    d = draft_all(settings, db, job.dataset)
    for x in d:
        job.log(f"draft: {x.get('name')}: {len(x.get('transaction_ids', []))} entries, {len(x.get('document_ids', []))} documents, "
                f"{round(100 * (x.get('confidence') or 0))}%")
    job.log(f"{len(d)} drafts written; nothing sent")


STEPS: dict[str, tuple[str, Callable[[Settings, Database, Job], None]]] = {
    "load": ("Load the books", _load), "screen": ("Screen the ledger", _screen), "rank": ("Rank the suspects", _rank),
    "triage": ("Ask Gemini before spending", _triage), "judge": ("Read documents and judge", _judge),
    "drafts": ("Draft accusations", _drafts),
}


def start_step(settings: Settings, db: Database, dataset: str, step: str, use_model: bool = True) -> Job:
    label, body = STEPS[step]
    return start(settings, db, dataset, use_model=use_model, spend=False, runner=_step(label, body), label=label)


def start_finalrules(settings: Settings, db: Database, dataset: str, max_units: int, use_model: bool = True) -> Job:
    """The final rule set (papertrail.finalrules): its free rules pick round 1, its round 2 follows the documented acts;
    documents come through our PBC client, capped at max_units for this run. Writes drafts; never accuses."""
    def body(settings: Settings, db: Database, job: Job) -> None:
        from papertrail.finalrules.service import run
        from papertrail.finalrules.service import store
        r = run(settings, db, job.dataset, max_units=max_units, say=job.log, use_model=job.use_model)
        job.log(f"stored: {store(settings, db, job.dataset)}")
        for d in r["drafts"]:
            job.log(f"accusation-ready: {d['name']} ({d['employee_id']}): {len(d['transaction_ids'])} entries, "
                    f"{len(d['document_ids'])} documents")
        job.summary = {"proven": len(r["drafts"]), "units": r["units_total"], "units_this_run": r["units_this_run"]}
    label = "Final rule set"
    return start(settings, db, dataset, use_model=use_model, spend=True, runner=_step(label, body), label=label)
