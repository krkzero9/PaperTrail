"""Free downloads: GET /api/{dataset}/downloads/{ledger|records}. Costs no metered units, but is logged."""

from __future__ import annotations

import re
import time
from pathlib import Path

import httpx

from papertrail.config import Settings, require_dataset
from papertrail.db import Database
from papertrail.metering.api_calls import ApiCall, record_api_call

DOWNLOAD_IDS = ("ledger", "records")


class DownloadError(RuntimeError):
    pass


def _auth_headers(settings: Settings) -> dict[str, str]:
    token = settings.secrets.audit_token.get_secret_value()
    return {"Authorization": f"Bearer {token}"} if token else {}


def _filename_from_disposition(value: str | None) -> str | None:
    if not value:
        return None
    m = re.search(r'filename\*?=(?:UTF-8\'\')?"?([^";]+)"?', value)
    if not m:
        return None
    name = Path(m.group(1)).name  # never trust a path from the server
    return name if re.fullmatch(r"[A-Za-z0-9._-]{1,128}", name) else None


def download(settings: Settings, db: Database, dataset: str, file_id: str, dest_dir: Path,
             client: httpx.Client | None = None) -> Path:
    """Stream one download to dest_dir and return the saved path."""
    require_dataset(dataset)
    if file_id not in DOWNLOAD_IDS:
        raise ValueError(f"Unknown download id {file_id!r}")
    dest_dir.mkdir(parents=True, exist_ok=True)
    endpoint = f"/api/{dataset}/downloads/{file_id}"
    url = settings.api.base_url.rstrip("/") + endpoint

    own_client = client is None
    client = client or httpx.Client(timeout=settings.api.timeout_seconds, follow_redirects=False)
    started = time.monotonic()
    status, size, error = 0, 0, ""
    tmp = dest_dir / f".{file_id}.part"
    try:
        with client.stream("GET", url, headers=_auth_headers(settings)) as resp:
            status = resp.status_code
            if status != 200:
                resp.read()
                error = f"HTTP {status}"
                raise DownloadError(f"Download {endpoint} failed: HTTP {status}")
            name = _filename_from_disposition(resp.headers.get("content-disposition")) or file_id
            with tmp.open("wb") as fh:
                for chunk in resp.iter_bytes():
                    fh.write(chunk)
                    size += len(chunk)
        target = dest_dir / name
        tmp.replace(target)
        return target
    except httpx.HTTPError as e:
        error = type(e).__name__
        raise DownloadError(f"Download {endpoint} failed: {e}") from e
    finally:
        tmp.unlink(missing_ok=True)
        if own_client:
            client.close()
        record_api_call(db, ApiCall(dataset=dataset, method="GET", endpoint=endpoint, status=status,
                                    duration_ms=int((time.monotonic() - started) * 1000), bytes=size, error=error))
