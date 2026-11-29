"""Client for the metered PBC endpoint and document downloads.

Safety rules (CLAUDE.md):
- every POST carries an Idempotency-Key = hash of dataset + canonical body, so a retry replays for free;
- client-side rate limit (50 requests/min, 4 concurrent) before the server limits us;
- 429 waits for Retry-After, 503 retries with the same key, other errors are not retried;
- a hard unit budget per dataset: a request that would exceed it is refused before it is sent;
- every call is logged to app.api_calls (endpoint, IDs, units, status).
The cache (docs/store.py) guarantees no transaction ID is requested twice; this client only sends.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from collections import deque
from dataclasses import dataclass, field

import httpx

from papertrail.config import Settings, require_dataset
from papertrail.db import APP_SCHEMA, Database
from papertrail.metering.api_calls import ApiCall, record_api_call

log = logging.getLogger(__name__)


class BudgetExceeded(RuntimeError):
    pass


class PbcError(RuntimeError):
    def __init__(self, status: int, code: str, message: str, reason: str | None = None):
        super().__init__(f"{status} {code}: {message}")
        self.status, self.code, self.message, self.reason = status, code, message, reason


class RateLimiter:
    """Sliding window of `per_minute` starts plus a concurrency semaphore. Shared per process."""

    def __init__(self, per_minute: int = 50, concurrent: int = 4, clock=time.monotonic, sleep=time.sleep):
        self.per_minute, self._clock, self._sleep = per_minute, clock, sleep
        self._starts: deque[float] = deque()
        self._lock = threading.Lock()
        self.sem = threading.BoundedSemaphore(concurrent)

    def acquire(self) -> None:
        while True:
            with self._lock:
                now = self._clock()
                while self._starts and now - self._starts[0] >= 60:
                    self._starts.popleft()
                if len(self._starts) < self.per_minute:
                    self._starts.append(now)
                    return
                wait = 60 - (now - self._starts[0])
            self._sleep(max(wait, 0.05))


_LIMITER = RateLimiter()


def idempotency_key(dataset: str, body: dict) -> str:
    canon = json.dumps(body, sort_keys=True, separators=(",", ":"))
    return "pt-" + hashlib.sha256(f"{dataset}|{canon}".encode()).hexdigest()[:60]


def token_fingerprint(settings) -> str:
    """First 8 hex chars of sha256(AUDIT_TOKEN): tells tokens apart in the log without storing the secret."""
    tok = settings.secrets.audit_token.get_secret_value()
    return hashlib.sha256(tok.encode()).hexdigest()[:8] if tok else ""


def units_spent(db: Database, dataset: str, token_fp: str | None = None) -> int:
    """Units our own successful PBC calls cost (logged locally), for the CURRENT token when token_fp is given:
    a new token is a new meter, calls made with an earlier token must not eat its budget."""
    q = f"""SELECT coalesce(sum(units), 0) FROM {APP_SCHEMA}.api_calls
            WHERE dataset = ? AND endpoint LIKE '%/pbc' AND status = 200"""
    args = [dataset]
    if token_fp:
        q += " AND token_fp = ?"
        args.append(token_fp)
    with db.connect() as con:
        return con.execute(q, args).fetchone()[0]


@dataclass
class PbcClient:
    settings: Settings
    db: Database
    dataset: str
    client: httpx.Client | None = None
    limiter: RateLimiter = field(default_factory=lambda: _LIMITER)
    sleep: object = time.sleep
    max_retries: int = 5

    def __post_init__(self) -> None:
        require_dataset(self.dataset)
        self._own = self.client is None
        if self._own:
            self.client = httpx.Client(base_url=self.settings.api.base_url, timeout=self.settings.api.timeout_seconds,
                                       follow_redirects=False)

    def close(self) -> None:
        if self._own and self.client:
            self.client.close()

    # -- helpers ---------------------------------------------------------------------------------
    def _headers(self, key: str | None = None) -> dict[str, str]:
        tok = self.settings.secrets.audit_token.get_secret_value()
        if not tok:
            raise PbcError(0, "NO_TOKEN", "AUDIT_TOKEN is not set in .env")
        h = {"Authorization": f"Bearer {tok}", "Accept": "application/json"}
        if key:
            h["Idempotency-Key"] = key
        return h

    def budget(self) -> int:
        return int(self.settings.pbc.budgets.get(self.dataset, self.settings.pbc.default_budget))

    def scope(self) -> str:
        return self.settings.pbc.budget_scope.get(self.dataset, "team")   # unknown dataset: strict

    def check_budget(self, n_ids: int, server_units: int | None = None) -> None:
        own = units_spent(self.db, self.dataset, token_fingerprint(self.settings))
        spent = own if self.scope() == "own" else max(own, server_units or 0)
        if spent + n_ids > self.budget():
            who = "by PaperTrail" if self.scope() == "own" else "by the team (server count)"
            msg = (f"PBC request for {n_ids} ID(s) refused: {spent} units already spent {who}, budget {self.budget()} "
                   f"for {self.dataset} (raise pbc.budgets.{self.dataset} in config.yaml)")
            log.warning(msg)
            raise BudgetExceeded(msg)

    def _send(self, method: str, path: str, *, json_body: dict | None = None, key: str | None = None,
              ids: list[str] | None = None, units_on_200: int = 0, stream_to=None) -> httpx.Response:
        attempt = 0
        while True:
            attempt += 1
            self.limiter.acquire()
            t0 = time.monotonic()
            status, err, nbytes, resp = 0, "", 0, None
            with self.limiter.sem:
                try:
                    resp = self.client.request(method, path, json=json_body, headers=self._headers(key))
                    status, nbytes = resp.status_code, len(resp.content)
                except httpx.HTTPError as e:
                    err = f"{type(e).__name__}: {e}"
                finally:
                    if resp is not None and status != 200:
                        try:
                            err = json.dumps(resp.json())[:500]
                        except ValueError:
                            err = resp.text[:200]
                    record_api_call(self.db, ApiCall(token_fp=token_fingerprint(self.settings), 
                        dataset=self.dataset, method=method, endpoint=path, status=status,
                        duration_ms=int((time.monotonic() - t0) * 1000), transaction_ids=ids or [],
                        units=units_on_200 if status == 200 else 0, bytes=nbytes, idempotency_key=key or "", error=err))
            if resp is None:   # network error: same key is safe to retry
                if attempt <= self.max_retries:
                    self.sleep(min(2 ** attempt, 30))
                    continue
                raise PbcError(0, "NETWORK", err)
            if status == 429 and attempt <= self.max_retries:
                self.sleep(float(resp.headers.get("Retry-After", "5") or 5))
                continue
            if status == 503 and attempt <= self.max_retries:
                self.sleep(min(2 ** attempt, 30))
                continue
            return resp

    @staticmethod
    def _error(resp: httpx.Response) -> PbcError:
        try:
            b = resp.json()
        except ValueError:
            b = {}
        return PbcError(resp.status_code, b.get("code", "HTTP_ERROR"), b.get("message", resp.text[:200]), b.get("reason"))

    # -- API -------------------------------------------------------------------------------------
    def request_documents(self, ids: list[str], server_units: int | None = None) -> dict:
        """POST /pbc for these IDs. Costs len(ids) units if documents come back."""
        if not 1 <= len(ids) <= 100:
            raise ValueError("1 to 100 IDs per request")
        self.check_budget(len(ids), server_units)
        body = {"transaction_ids": list(ids)}
        key = idempotency_key(self.dataset, body)
        resp = self._send("POST", f"/api/{self.dataset}/pbc", json_body=body, key=key, ids=list(ids),
                          units_on_200=len(ids))
        if resp.status_code != 200:
            raise self._error(resp)
        return resp.json()

    def download(self, download_path: str) -> tuple[bytes, str | None, str]:
        """GET a granted document. Returns (content, X-Content-SHA256 header, content type)."""
        if not download_path.startswith(f"/api/{self.dataset}/documents/"):
            raise ValueError(f"unexpected download path {download_path!r}")
        resp = self._send("GET", download_path)
        if resp.status_code != 200:
            raise self._error(resp)
        return resp.content, resp.headers.get("X-Content-SHA256"), resp.headers.get("Content-Type", "")

    def usage(self) -> dict:
        resp = self._send("GET", f"/api/{self.dataset}/usage")
        if resp.status_code != 200:
            raise self._error(resp)
        return resp.json()
