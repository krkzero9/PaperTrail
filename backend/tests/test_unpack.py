import io
import zipfile
from pathlib import Path

import pytest

from papertrail.ingest.unpack import UnsafeArchiveError, gunzip, safe_unzip, sniff

from conftest import FIXTURES, gzipped, zipped_dir


def test_sniff_by_content_not_name(tmp_path: Path):
    gz = tmp_path / "ledger"          # no extension on purpose
    gz.write_bytes(gzipped(FIXTURES / "ledger_small.csv"))
    zp = tmp_path / "records.bin"
    zp.write_bytes(zipped_dir(FIXTURES / "records"))
    assert sniff(gz) == "gzip" and sniff(zp) == "zip"


def test_gunzip_and_unzip_roundtrip(tmp_path: Path):
    gz = tmp_path / "l.csv.gz"
    gz.write_bytes(gzipped(FIXTURES / "ledger_small.csv"))
    out = gunzip(gz, tmp_path / "out" / "l.csv")
    assert out.read_text() == (FIXTURES / "ledger_small.csv").read_text()
    zp = tmp_path / "r.zip"
    zp.write_bytes(zipped_dir(FIXTURES / "records"))
    files = safe_unzip(zp, tmp_path / "rec")
    assert (tmp_path / "rec" / "company" / "staff-directory.csv") in files


@pytest.mark.parametrize("evil", ["../escape.txt", "/abs.txt", "a/../../escape.txt"])
def test_zip_slip_is_refused(tmp_path: Path, evil: str):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(evil, "x")
    zp = tmp_path / "evil.zip"
    zp.write_bytes(buf.getvalue())
    with pytest.raises(UnsafeArchiveError):
        safe_unzip(zp, tmp_path / "target")
    assert not (tmp_path / "escape.txt").exists()
