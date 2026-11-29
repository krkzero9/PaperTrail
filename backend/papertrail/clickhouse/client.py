"""Minimal ClickHouse HTTP client (httpx). Credentials in headers, never in the URL; never logged."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx

from papertrail.config import Settings


class ClickHouseError(RuntimeError):
    pass


class ClickHouse:
    # NULL semantics like DuckDB / standard SQL for LEFT JOINs (ClickHouse default fills type defaults)
    QUERY_SETTINGS = {"join_use_nulls": "1", "date_time_output_format": "iso"}

    def __init__(self, settings: Settings, client: httpx.Client | None = None):
        cfg = settings.clickhouse
        self.url = cfg.url.rstrip("/")
        self._headers = {"X-ClickHouse-User": cfg.user,
                         "X-ClickHouse-Key": settings.secrets.clickhouse_password.get_secret_value()}
        self._http = client or httpx.Client(timeout=cfg.timeout_seconds)

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "ClickHouse":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def _post(self, query: str, content: Any = None, params: dict | None = None) -> httpx.Response:
        p = {**self.QUERY_SETTINGS, **(params or {})}
        if content is None:
            r = self._http.post(self.url, params=p, content=query.encode(), headers=self._headers)
        else:
            r = self._http.post(self.url, params={**p, "query": query}, content=content, headers=self._headers)
        if r.status_code != 200:
            raise ClickHouseError(r.text.strip().splitlines()[0][:500] if r.text else f"HTTP {r.status_code}")
        return r

    def ping(self) -> bool:
        try:
            return self._http.get(f"{self.url}/ping", timeout=3).text.strip() == "Ok."
        except httpx.HTTPError:
            return False

    def command(self, sql: str) -> None:
        self._post(sql)

    def rows(self, sql: str) -> list[dict]:
        text = self._post(sql.rstrip().rstrip(";") + "\nFORMAT JSONEachRow").text
        return [json.loads(line) for line in text.splitlines() if line.strip()]

    def scalar(self, sql: str) -> Any:
        r = self.rows(sql)
        return next(iter(r[0].values())) if r else None

    def insert_parquet(self, table: str, path: Path) -> None:
        """Stream a Parquet file into a table: the file is never read into Python memory."""
        def chunks():
            with open(path, "rb") as f:
                while b := f.read(1 << 20):
                    yield b
        self._post(f"INSERT INTO {table} FORMAT Parquet", content=chunks())
