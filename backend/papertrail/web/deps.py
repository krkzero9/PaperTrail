from __future__ import annotations

from functools import lru_cache

from papertrail.config import Settings, get_settings
from papertrail.db import Database


def settings_dep() -> Settings:
    return get_settings()


@lru_cache
def _db(path: str) -> Database:
    return Database(path)


def db_dep() -> Database:
    return _db(str(get_settings().duckdb_path))
