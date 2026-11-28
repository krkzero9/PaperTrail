"""Settings: non-secret values from backend/config.yaml, secrets from the repo-root .env.

Secrets are SecretStr so they never show up in logs, reprs or API responses.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = BACKEND_DIR.parent

_DATASET_RE = re.compile(r"^[a-z0-9_]{1,32}$")


def require_dataset(name: str) -> str:
    """Dataset names end up in URLs, file paths and SQL schema names, so they are validated strictly."""
    if not isinstance(name, str) or not _DATASET_RE.match(name):
        raise ValueError(f"Invalid dataset name {name!r}: must match {_DATASET_RE.pattern}")
    return name


class Secrets(BaseSettings):
    model_config = SettingsConfigDict(env_file=REPO_ROOT / ".env", env_file_encoding="utf-8", extra="ignore")

    audit_token: SecretStr = SecretStr("")
    gemini_api_key: SecretStr = SecretStr("")
    vonage_api_key: SecretStr = SecretStr("")
    vonage_api_secret: SecretStr = SecretStr("")


class ApiConfig(BaseModel):
    base_url: str = "https://audit-clue.exe.xyz"
    timeout_seconds: float = 300


class IngestConfig(BaseModel):
    ambiguous_slash_date_order: str = "MDY"


class ScreeningConfig(BaseModel):
    memo_patterns: dict[str, list[str]] = Field(default_factory=dict)
    markers: dict[str, str] = Field(default_factory=dict)
    rekey_suffix: str = r"(R|/[0-9]+|-[A-Z])$"
    thresholds: list[float] = Field(default_factory=lambda: [500, 1000, 5000, 10000, 25000, 50000])
    below_threshold_band: float = 0.10
    min_hits_per_person: int = 8
    rare_weekday_share: float = 0.01
    max_entry_ids_per_hit: int = 100
    cash_account_pattern: str = r"(?i)\b(cash|bank)\b"
    period_end_days: int = 3
    round_unit: float = 1000
    new_party_days: int = 14
    records: dict[str, dict[str, str]] = Field(default_factory=dict)   # force record-table columns per kind


class ProfileConfig(BaseModel):
    sample_rows: int = 20000
    overrides: dict[str, dict[str, str]] = Field(default_factory=dict)

    def overrides_for(self, dataset: str) -> dict[str, str]:
        return dict(self.overrides.get(dataset) or {})


class Settings(BaseModel):
    api: ApiConfig = Field(default_factory=ApiConfig)
    data_dir: Path = Path("data")
    duckdb_path: Path = Path("data/papertrail.duckdb")
    ingest: IngestConfig = Field(default_factory=IngestConfig)
    screening: ScreeningConfig = Field(default_factory=ScreeningConfig)
    profile: ProfileConfig = Field(default_factory=ProfileConfig)
    secrets: Secrets = Field(default_factory=Secrets)

    def resolved(self) -> "Settings":
        def fix(p: Path) -> Path:
            return p if p.is_absolute() else (REPO_ROOT / p)

        return self.model_copy(update={"data_dir": fix(self.data_dir), "duckdb_path": fix(self.duckdb_path)})

    def dataset_dir(self, dataset: str) -> Path:
        return self.data_dir / require_dataset(dataset)


def load_settings(config_path: Path | None = None, **overrides: Any) -> Settings:
    path = config_path or (BACKEND_DIR / "config.yaml")
    raw: dict[str, Any] = {}
    if path.exists():
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    raw.update(overrides)
    return Settings(**raw).resolved()


@lru_cache
def get_settings() -> Settings:
    return load_settings()
