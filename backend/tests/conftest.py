from __future__ import annotations

import gzip
import io
import shutil
import zipfile
from pathlib import Path

import pytest

from papertrail.config import Settings, load_settings
from papertrail.db import Database

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    s = load_settings(data_dir=str(tmp_path / "data"), duckdb_path=str(tmp_path / "data" / "test.duckdb"))
    # never use a real token in tests
    s.secrets.audit_token = type(s.secrets.audit_token)("test-token")
    s.auth.enabled = False            # login off unless a test turns it on (config.yaml may have it on)
    s.secrets.vonage_enabled = True
    return s


@pytest.fixture
def db(settings: Settings) -> Database:
    return Database(settings.duckdb_path)


def gzipped(path: Path) -> bytes:
    return gzip.compress(path.read_bytes())


def zipped_dir(root: Path) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for p in sorted(root.rglob("*")):
            if p.is_file():
                zf.write(p, p.relative_to(root).as_posix())
    return buf.getvalue()


def place_dataset(settings: Settings, dataset: str, ledger: Path) -> None:
    """Put fixture files where fetch() would have unpacked them (so no download happens)."""
    base = settings.dataset_dir(dataset)
    (base / "ledger").mkdir(parents=True)
    shutil.copy(ledger, base / "ledger" / "ledger.csv")
    shutil.copytree(FIXTURES / "records", base / "records")
