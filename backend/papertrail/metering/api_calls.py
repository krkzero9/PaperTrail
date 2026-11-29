"""Every call to an external service is recorded in app.api_calls. Never put secrets in any field."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from papertrail.db import APP_SCHEMA, Database

log = logging.getLogger(__name__)


@dataclass
class ApiCall:
    dataset: str
    method: str
    endpoint: str
    status: int
    duration_ms: int
    transaction_ids: list[str] = field(default_factory=list)
    units: int = 0
    bytes: int = 0
    idempotency_key: str = ""
    error: str = ""
    token_fp: str = ""


def record_api_call(db: Database, call: ApiCall) -> None:
    log.info(
        "api_call dataset=%s %s %s status=%s units=%s ids=%s bytes=%s %sms%s",
        call.dataset, call.method, call.endpoint, call.status, call.units, len(call.transaction_ids),
        call.bytes, call.duration_ms, f" error={call.error}" if call.error else "",
    )
    try:
        with db.write() as con:
            con.execute(
                f"INSERT INTO {APP_SCHEMA}.api_calls (dataset, method, endpoint, transaction_ids, units, status, "
                "bytes, duration_ms, idempotency_key, error, token_fp) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [call.dataset, call.method, call.endpoint, call.transaction_ids, call.units, call.status,
                 call.bytes, call.duration_ms, call.idempotency_key, call.error, call.token_fp or None],
            )
    except Exception as e:  # logging must never break the call itself
        log.warning("Could not write api_calls row: %s", e)
