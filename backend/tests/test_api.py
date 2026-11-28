"""End to end: POST /admin/ingest/{dataset} downloads (mocked), loads everything; GET /admin/profile shows roles."""

import httpx
import respx
from fastapi.testclient import TestClient

from conftest import FIXTURES, gzipped, zipped_dir

from papertrail.web.app import app
from papertrail.web.deps import db_dep, settings_dep


def _client(settings, db) -> TestClient:
    app.dependency_overrides[settings_dep] = lambda: settings
    app.dependency_overrides[db_dep] = lambda: db
    return TestClient(app)


@respx.mock
def test_ingest_then_profile(settings, db):
    base = settings.api.base_url
    ledger = respx.get(f"{base}/api/practice/downloads/ledger").mock(return_value=httpx.Response(
        200, content=gzipped(FIXTURES / "ledger_small.csv"),
        headers={"content-disposition": 'attachment; filename="ledger.csv.gz"'}))
    records = respx.get(f"{base}/api/practice/downloads/records").mock(return_value=httpx.Response(
        200, content=zipped_dir(FIXTURES / "records"),
        headers={"content-disposition": 'attachment; filename="../../records.zip"'}))  # hostile name
    client = _client(settings, db)
    try:
        r = client.post("/admin/ingest/practice")
        assert r.status_code == 200, r.text
        body = r.json()
        tables = {t["table"]: t["rows"] for t in body["tables"]}
        assert tables["ledger"] == 8
        assert tables["rec_company_staff_directory"] == 4
        assert tables["rec_index"] == 2
        assert body["files"] == 1                          # the PDF is catalogued, not loaded
        assert ledger.called and records.called
        assert ledger.calls[0].request.headers["Authorization"] == "Bearer test-token"
        # the hostile filename was not used as a path
        assert not (settings.data_dir.parent / "records.zip").exists()

        p = client.get("/admin/profile")
        assert p.status_code == 200, p.text
        prof = p.json()
        assert prof["dataset"] == "practice"
        assert prof["roles"]["entry_id"]["column"] == "Entry number"
        assert prof["roles"]["preparer_id"]["column"] == "Preparer ID"
        assert {t["table"] for t in prof["tables"]} >= {"ledger", "rec_company_staff_directory"}

        # downloads were logged as external calls, with no units
        with db.connect() as con:
            rows = con.execute("SELECT endpoint, status, units FROM app.api_calls ORDER BY endpoint").fetchall()
        assert rows == [("/api/practice/downloads/ledger", 200, 0), ("/api/practice/downloads/records", 200, 0)]

        # second ingest re-uses the files: no new download
        assert client.post("/admin/ingest/practice").json()["downloaded"] == []
        assert ledger.call_count == 1
    finally:
        app.dependency_overrides.clear()


def test_invalid_dataset_name_is_rejected(settings, db):
    client = _client(settings, db)
    try:
        assert client.post("/admin/ingest/..%2Fetc").status_code in (400, 404)
        assert client.post("/admin/ingest/Bad-Name").status_code == 400
        assert client.get("/admin/profile", params={"dataset": "x;drop"}).status_code == 400
    finally:
        app.dependency_overrides.clear()


@respx.mock
def test_download_failure_is_reported_and_logged(settings, db):
    respx.get(f"{settings.api.base_url}/api/nope/downloads/ledger").mock(return_value=httpx.Response(404))
    client = _client(settings, db)
    try:
        r = client.post("/admin/ingest/nope")
        assert r.status_code == 502
        with db.connect() as con:
            assert con.execute("SELECT status, error FROM app.api_calls").fetchall() == [(404, "HTTP 404")]
    finally:
        app.dependency_overrides.clear()
