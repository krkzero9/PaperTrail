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

STAGES = ["Workspace reset", "Ledger ingestion", "Ledger screening", "Risk ranking", "Evidence requests",
          "Independent rule check", "Evidence gate", "Accusation drafts"]
RULESET_CAP = 130          # units one run of the final rule set may spend (round 1 + round 2); the dataset budget still caps


class Stopped(Exception):
    pass


@dataclass
class Job:
    dataset: str
    use_model: bool
    spend: bool
    fresh: bool = True                       # clear earlier results first (paid documents are always kept)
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
                "done_stages": self.done_stages, "skipped": self.skipped, "use_model": self.use_model, "spend": self.spend, "fresh": self.fresh,
                "started": self.started.isoformat(timespec="seconds"),
                "finished": self.finished.isoformat(timespec="seconds") if self.finished else None,
                "lines": self.lines[-200:], "summary": self.summary}


def _has(db: Database, schema: str, table: str) -> bool:
    with db.connect() as con:
        return bool(con.execute("SELECT 1 FROM information_schema.tables WHERE table_schema = ? AND table_name = ?",
                                [schema, table]).fetchone())


def reset_results(settings: Settings, db: Database, dataset: str) -> dict:
    """A fresh run: drop everything DERIVED for the dataset so every rule runs from scratch.

    Kept on purpose: the documents we paid for and their readings (requesting an entry again is billed again), the call
    logs api_calls / llm_calls (units and tokens really spent; the server's meter cannot be reset either), executed
    document plans, and accusations that were sent or withdrawn (history)."""
    import shutil
    from papertrail.db import APP_SCHEMA
    from papertrail.finalrules.service import workspace
    cleared: dict[str, int] = {}
    stmts = {
        "cases": "DELETE FROM {a}.cases WHERE dataset = ?",
        "drafts not sent": "DELETE FROM {a}.accusation_drafts WHERE dataset = ? AND status IN ('draft', 'superseded', 'rejected')",
        "rule set findings": "DELETE FROM {a}.ruleset_findings WHERE dataset = ?",
        "rule set ready list": "DELETE FROM {a}.ruleset_ready WHERE dataset = ?",
        "team findings": "DELETE FROM {a}.team_findings WHERE dataset = ?",
        "ledger rule hits": "DELETE FROM {a}.rule_hits WHERE dataset = ?",
        "rule runs": "DELETE FROM {a}.rule_runs WHERE dataset = ?",
        "screening runs": "DELETE FROM {a}.screening_runs WHERE dataset = ?",
        "suspects": "DELETE FROM {a}.suspects WHERE dataset = ?",
        "triage": "DELETE FROM {a}.triage WHERE dataset = ?",
        "plans not executed": "DELETE FROM {a}.doc_plans WHERE dataset = ? AND executed_at IS NULL",
    }
    for name, sql in stmts.items():
        try:
            with db.write() as con:
                cleared[name] = len(con.execute(sql.format(a=APP_SCHEMA) + " RETURNING 1", [dataset]).fetchall())
        except Exception:            # table not created yet: nothing to clear
            cleared[name] = 0
    shutil.rmtree(workspace(settings) / "analysis" / "out" / dataset, ignore_errors=True)   # the rule set's free stage reruns
    return {k: v for k, v in cleared.items() if v}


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
        log("Started.")

    try:
        stage("Workspace reset")
        paid = units_spent(db, ds, fp)
        if job.fresh:
            done = reset_results(settings, db, ds)
            log("Cleared " + (", ".join(f"{v:,} {k}" for k, v in done.items()) if done else "nothing: the workspace was already empty") + ".")
            log(f"Kept the evidence already paid for ({paid} units on this token) and the audit logs. Entries on file are never "
                f"requested again, so this run pays only for new ones.")
        else:
            log("Skipped: earlier results are kept.")
            job.skipped.append("Workspace reset")

        stage("Ledger ingestion")
        if _has(db, ds, "ledger"):
            log("Ledger and company records are already loaded (free downloads).")
        else:
            r = ingest(settings, db, ds, refresh=False)
            log(f"Loaded {len(r.tables)} tables from the free downloads.")

        stage("Ledger screening")
        t = time.time()
        r = screen(settings, db, ds)
        log(f"Ran the 24 ledger rules over {int(r.get('entries') or 0):,} journal entries in {time.time() - t:.0f} s.")

        stage("Risk ranking")
        r = rank(settings, db, ds)
        log(f"Ranked {len(r['suspects'])} people by rule hits and role.")

        stage("Evidence requests")
        if job.spend:
            cap = min(RULESET_CAP, max(0, (budget or 0) - units_spent(db, ds, fp)))
            log(f"Round 1: one entry per lead from the free rules. Round 2: follow each documented act to the money. "
                f"Limit for this run: {cap} units.")
            res = finalrules.run(settings, db, ds, max_units=cap, say=log, use_model=job.use_model, stop=job.stop.is_set)
        else:                                    # no spending: re-apply the rules to the documents already held (0 units)
            log("Requests are off: applying the evidence rules to the documents on file (0 units).")
            finalrules.prepare(settings, ds)
            extract_all(settings, db, ds, use_model=job.use_model)
            e = finalrules.export_docs(settings, db, ds)
            log(f"On file: {e['documents']:,} documents for {e['entries']:,} entries.")
            res = finalrules.dry_run(settings, ds, say=log, stop=job.stop.is_set)
            log(f"Still to request: {len(res['round1'])} round-1 and {len(res['round2'])} round-2 entries.")
        st = finalrules.store(settings, db, ds)
        log(f"Evidence rules: {st['findings']:,} findings, {st['ready']} people pass the evidence gate.")

        stage("Independent rule check")
        try:
            r = run_engine(settings, db, ds)
            log(f"Independent check: {int(r.get('findings') or 0):,} findings from {int(r.get('documents') or 0):,} documents.")
        except Exception as e:      # the cross-check never blocks judging
            log(f"Independent check skipped: {e}"[:300], "warn")

        stage("Evidence gate")
        t = time.time()
        cases = build_cases(settings, db, ds, use_model=job.use_model)
        knowing = [c for c in cases if c["verdict"] == "knowing"]
        log(f"{len(cases)} cases reviewed in {time.time() - t:.0f} s: {len(knowing)} accusation-ready, "
            f"{sum(c['verdict'] == 'unclear' for c in cases)} open, {sum(c['verdict'] == 'innocent' for c in cases)} cleared.")
        for c in knowing:
            log(f"Accusation-ready: {c['name']}, {c['title']} (rule {', '.join((c.get('ruleset') or {}).get('money_rules', []))})")
        for c in cases:
            rs = c.get("ruleset") or {}
            if rs.get("our_verdict") == "knowing" and not rs.get("ready"):
                why = "an innocent explanation is on file" if rs.get("green") else \
                      "they keyed, overrode or posted the entries, but the money did not reach them (clerk trap)"
                log(f"Not accused, by design: {c['name']}: {why}.")

        stage("Accusation drafts")
        d = draft_all(settings, db, ds)
        log(f"{len(d)} drafts ready for sign-off. Nothing has been sent.")
        job.done_stages.append(job.stage)
        job.summary = {"cases": len(cases), "proven": len(knowing), "drafts": len(d), "units": units_spent(db, ds, fp),
                       "units_before": paid, "units_this_run": units_spent(db, ds, fp) - paid, "budget": budget}
        job.status = "done"
    except Stopped:
        job.log("Stopped on request before this stage.", "warn")
        job.status = "stopped"
    except finalrules.StopRequested:
        job.log("Stopped on request. Nothing was sent.", "warn")
        job.status = "stopped"
    except Exception as e:
        job.log(f"Failed: {type(e).__name__}: {e}"[:500], "error")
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
          runner: Callable[[Settings, Database, Job], None] = run_pipeline, label: str = "Run the whole pipeline",
          fresh: bool = True) -> Job:
    """Start a job in a background thread; one job at a time across datasets (DuckDB has one writer)."""
    with _LOCK:
        if any(j.status == "running" for j in _JOBS.values()):
            busy = next(j for j in _JOBS.values() if j.status == "running")
            raise RuntimeError(f"'{busy.label}' is still running on {busy.dataset}")
        job = Job(dataset=dataset, use_model=use_model, spend=spend, label=label, fresh=fresh)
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
            job.log(f"Finished in {time.time() - t:.1f} s.")
            job.status = "done"
        except Exception as e:
            job.log(f"Failed: {type(e).__name__}: {str(e).splitlines()[0] if str(e) else ''}"[:400], "error")
            job.status = "failed"
    return runner


def _load(settings: Settings, db: Database, job: Job) -> None:
    from papertrail.ingest.service import ingest
    ds = job.dataset
    job.log("Downloading the ledger and company records if missing (free), then loading every file into DuckDB.")
    r = ingest(settings, db, ds, refresh=False)
    for t in r.tables:
        job.log(f"Loaded {t['table']}: {t['rows']:,} rows, {t['columns']} columns.")
    job.log(f"{len(r.tables)} tables loaded. Copying them to ClickHouse.")
    try:
        from papertrail.web.clickhouse import _ch
        from papertrail.clickhouse.loader import load_dataset
        with _ch(settings) as ch:
            c = load_dataset(settings, db, ds, ch)
        job.log(f"ClickHouse: {len(c.get('tables', []))} tables copied in {(c.get('ms') or 0) / 1000:.2f} s.")
    except Exception as e:
        job.log(f"ClickHouse skipped: {e}"[:300], "warn")


def _screen(settings: Settings, db: Database, job: Job) -> None:
    from papertrail.screening.engine import ALL_RULES
    from papertrail.web.screening import _run
    ds = job.dataset
    job.log(f"Running the {len(ALL_RULES)} ledger rules. Evidence rules run later, once documents are on file.")
    r = _run(settings, db, ds)
    job.log(f"Screened {int(r.get('entries') or 0):,} journal entries in {(r.get('duration_ms') or 0) / 1000:.1f} s.")
    try:
        from papertrail.web.clickhouse import _ch
        from papertrail.clickhouse.runner import run_clickhouse_screening
        job.log("Running the same rules on ClickHouse to confirm identical hits.")
        with _ch(settings) as ch:
            c = run_clickhouse_screening(settings, db, ds, load=True, ch=ch)
        job.log(f"ClickHouse: {c.get('parity_ok')} of {c.get('rules_ok')} rules give identical hits.")
    except Exception as e:
        job.log(f"ClickHouse skipped: {e}"[:300], "warn")


def _rank(settings: Settings, db: Database, job: Job) -> None:
    from papertrail.web.suspects import _compute
    r = _compute(settings, db, job.dataset)
    job.log(f"Ranked {len(r['suspects'])} people; {r.get('cleared', 0) if not isinstance(r.get('cleared'), list) else len(r['cleared'])} cleared")
    for x in r["suspects"][:8]:
        job.log(f"{x.get('rank', '?')}. {x.get('name')}, {x.get('title') or 'no title'}: risk score {x.get('score', 0):.2f}")


def _triage(settings: Settings, db: Database, job: Job) -> None:
    from papertrail.llm.triage import run_triage
    rows = run_triage(settings, db, job.dataset)
    for r in rows:
        job.log(f"{r['name']}: value {r.get('worth')}, priority {r.get('priority')}{' (vetoed)' if r.get('vetoed') else ''}")
    job.log(f"{len(rows)} people triaged, {sum(1 for r in rows if r.get('vetoed'))} vetoed.")


def _judge(settings: Settings, db: Database, job: Job) -> None:
    from papertrail.cases.judge import build_cases
    from papertrail.llm.extract import extract_all
    ds, um = job.dataset, job.use_model
    job.log("Reading each document once: HTML, CSV and text PDFs by code, scans by the smallest model. Readings are cached.")
    ext = extract_all(settings, db, ds, use_model=um)
    job.log(f"{int(ext.get('documents') or 0):,} documents read.")
    if um and settings.llm.extract_audit.enabled:
        from papertrail.llm.extract_audit import run_audit
        job.log("Reading check: spot-checking the extracted fields.")
        run_audit(settings, db, ds, use_model=um)
    try:
        from papertrail.teamrules.service import run_engine
        job.log("Independent rule check on the same documents.")
        r = run_engine(settings, db, ds)
        job.log(f"Independent check: {int(r.get('findings') or 0):,} findings from {int(r.get('documents') or 0):,} documents.")
    except Exception as e:
        job.log(f"Independent check skipped: {e}"[:300], "warn")
    try:
        from papertrail.finalrules import service as finalrules
        finalrules.prepare(settings, ds)
        e = finalrules.export_docs(settings, db, ds)
        job.log(f"Evidence rules on the {e['documents']:,} documents on file (0 units).")
        res = finalrules.dry_run(settings, ds, say=job.log,
                                 skip_free=(finalrules.workspace(settings) / "analysis" / "out" / ds / "case_leads.csv").exists())
        st = finalrules.store(settings, db, ds)
        job.log(f"Evidence rules: {st['findings']:,} findings, {st['ready']} people pass the gate; still to request: "
                f"{len(res['round1'])} round-1, {len(res['round2'])} round-2 entries.")
    except Exception as e:
        job.log(f"Evidence rules skipped: {e}"[:300], "warn")
    job.log("Applying the evidence gate. Supporting findings and the independent rule check are shown with each case.")
    cases = build_cases(settings, db, ds, use_model=um)
    k = [c for c in cases if c["verdict"] == "knowing"]
    for c in sorted(k, key=lambda c: -c["confidence"]):
        job.log(f"Accusation-ready: {c['name']}, {c['title']}")
    job.log(f"{len(cases)} cases reviewed: {len(k)} accusation-ready, {sum(c['verdict'] == 'unclear' for c in cases)} open, "
            f"{sum(c['verdict'] == 'innocent' for c in cases)} cleared")
    job.summary = {"cases": len(cases), "proven": len(k)}


def _drafts(settings: Settings, db: Database, job: Job) -> None:
    from papertrail.accuse.service import draft_all
    d = draft_all(settings, db, job.dataset)
    for x in d:
        job.log(f"Draft for {x.get('name')}: {len(x.get('transaction_ids', []))} entries, {len(x.get('document_ids', []))} documents, "
                f"{round(100 * (x.get('confidence') or 0))}%")
    job.log(f"{len(d)} drafts ready for sign-off. Nothing has been sent.")


STEPS: dict[str, tuple[str, Callable[[Settings, Database, Job], None]]] = {
    "load": ("Ledger ingestion", _load), "screen": ("Ledger screening", _screen), "rank": ("Risk ranking", _rank),
    "triage": ("Pre-request triage", _triage), "judge": ("Evidence review and gate", _judge),
    "drafts": ("Accusation drafts", _drafts),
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
        st = store(settings, db, job.dataset)
        job.log(f"Evidence rules: {st['findings']:,} findings, {st['ready']} people pass the evidence gate.")
        for d in r["drafts"]:
            job.log(f"Accusation-ready: {d['name']} ({d['employee_id']}): {len(d['transaction_ids'])} entries, "
                    f"{len(d['document_ids'])} documents")
        job.summary = {"proven": len(r["drafts"]), "units": r["units_total"], "units_this_run": r["units_this_run"]}
    label = "Evidence requests"
    return start(settings, db, dataset, use_model=use_model, spend=True, runner=_step(label, body), label=label)
