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
