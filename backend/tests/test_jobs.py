"""The pipeline job: runs in a thread, logs live, refuses a second run, stops between stages."""
import time

from papertrail import jobs


def _wait(job, timeout=5):
    t = time.time()
    while job.status == "running" and time.time() - t < timeout:
        time.sleep(0.02)


def test_job_logs_and_refuses_a_second_run(monkeypatch):
    monkeypatch.setattr(jobs, "_JOBS", {})
    gate = {"go": False}

    def runner(settings, db, job):
        job.stage = "Screen the ledger"
        job.log("working")
        while not gate["go"]:
            time.sleep(0.01)
        job.done_stages.append(job.stage)
        job.status = "done"

    job = jobs.start(None, None, "practice", use_model=False, spend=False, runner=runner)
    try:
        jobs.start(None, None, "final", use_model=False, spend=False, runner=runner)
        raise AssertionError("second run should be refused")
    except RuntimeError:
        pass
    assert [l["text"] for l in job.view()["lines"]] == ["working"]
    gate["go"] = True
    _wait(job)
    assert job.status == "done" and job.view()["done_stages"] == ["Screen the ledger"]
    assert jobs.current("practice") is job


def test_stop_between_stages(monkeypatch):
    monkeypatch.setattr(jobs, "_JOBS", {})

    def runner(settings, db, job):
        try:
            for name in jobs.STAGES:
                if job.stop.is_set():
                    raise jobs.Stopped
                job.stage = name
                time.sleep(0.05)
            job.status = "done"
        except jobs.Stopped:
            job.status = "stopped"

    job = jobs.start(None, None, "practice", use_model=False, spend=False, runner=runner)
    job.stop.set()
    _wait(job)
    assert job.status == "stopped"


def test_fresh_reset_keeps_paid_documents_logs_and_sent_accusations(settings, db):
    from papertrail.accuse.service import _ddl as accuse_ddl
    from papertrail.db import APP_SCHEMA
    from papertrail.finalrules.service import _ddl as rules_ddl
    accuse_ddl(db); rules_ddl(db)
    with db.write() as con:
        con.execute(f"INSERT INTO {APP_SCHEMA}.documents (dataset, document_id) VALUES ('final', 'doc-1'), ('practice', 'doc-2')")
        con.execute(f"INSERT INTO {APP_SCHEMA}.api_calls (dataset, method, endpoint, units, status) VALUES ('final', 'POST', '/api/final/pbc', 1, 200)")
        for i, st in enumerate(("draft", "superseded", "submitted", "withdrawn")):
            con.execute(f"""INSERT INTO {APP_SCHEMA}.accusation_drafts (draft_id, dataset, person_id, name, status)
                            VALUES (?, 'final', ?, 'X', ?)""", [f"d{i}", f"p-{i}", st])
        con.execute(f"INSERT INTO {APP_SCHEMA}.accusation_drafts (draft_id, dataset, person_id, name, status) VALUES ('dp', 'practice', 'p-9', 'Y', 'draft')")
        con.execute(f"INSERT INTO {APP_SCHEMA}.ruleset_ready (dataset, person, person_id) VALUES ('final', 'X', 'p-0')")
    out = jobs.reset_results(settings, db, "final")
    assert out == {"drafts not sent": 2, "rule set ready list": 1}
    with db.connect() as con:
        assert con.execute(f"SELECT count(*) FROM {APP_SCHEMA}.documents").fetchone()[0] == 2            # paid documents stay
        assert con.execute(f"SELECT coalesce(sum(units), 0) FROM {APP_SCHEMA}.api_calls").fetchone()[0] == 1   # units stay true
        left = sorted(r[0] for r in con.execute(f"SELECT status FROM {APP_SCHEMA}.accusation_drafts WHERE dataset = 'final'").fetchall())
        assert left == ["submitted", "withdrawn"]                                                        # history stays
        assert con.execute(f"SELECT count(*) FROM {APP_SCHEMA}.accusation_drafts WHERE dataset = 'practice'").fetchone()[0] == 1
