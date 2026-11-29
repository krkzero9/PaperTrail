"""Settings: non-secret values from backend/config.yaml, secrets from the repo-root .env.

Secrets are SecretStr so they never show up in logs, reprs or API responses.
"""

from __future__ import annotations

import os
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
    clickhouse_password: SecretStr = SecretStr("")   # local docker-compose ClickHouse
    vonage_enabled: bool = True     # VONAGE_ENABLED=false: DEV only, password login without the SMS code
    papertrail_reviewers: SecretStr = SecretStr("")   # "Name:+49...,Name2:+44..." (2FA phones, personal data)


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


class PbcConfig(BaseModel):
    budgets: dict[str, int] = Field(default_factory=dict)   # hard cap of metered units per dataset
    default_budget: int = 30
    # what the budget counts: "team" = the server's metered_units for the whole team (strict, used on final),
    # "own" = only units PaperTrail itself spent (practice, where teammates already spent units)
    budget_scope: dict[str, str] = Field(default_factory=dict)
    entries_per_candidate: int = 3
    entries_per_lead: int = 1
    lead_min_score: float = 0.4          # leads below this get no documents
    min_signals: int = 2                 # accuracy rule (a): fewer independent signals can never be accused -> no units
    batch_size: int = 1                  # 1 ID per request: each document maps to exactly one entry
    download_documents: bool = True
    scheme_sweep: dict = Field(default_factory=dict)   # overrides of docs.service.SCHEME_DEFAULTS (account/memo wording)


class ScoringConfig(BaseModel):
    """Overrides for papertrail/scoring/weights.py; empty = use the defaults there."""
    role_weights: dict[str, dict[str, float]] = Field(default_factory=dict)
    severity_base: dict[str, float] = Field(default_factory=dict)
    benefit_bonus: dict[str, float] = Field(default_factory=dict)
    scale: float | None = None
    ml_weight: float | None = None
    list_min_score: float | None = None


class TriageConfig(BaseModel):
    # pre-PBC: Gemini reads the SQL signals of each document-eligible suspect and votes on spending units
    enabled: bool = True
    tier: int = 2                  # mid model; prompt is a compact signal summary (~400-700 tokens)
    weight: float = 0.4            # combined = (1 - weight) * sql_score + weight * model priority
    veto_below: float = 0.25       # model says not worth it AND priority below this ...
    sql_override: float = 0.8      # ... and the SQL score is below this -> no units for that person
    entry_bonus: float = 0.5       # VOI added to an entry the model picked to settle the case


class ExtractAuditConfig(BaseModel):
    # catches layouts the code parser does not understand (a silent miss looks like a complete document)
    enabled: bool = True
    min_coverage: float = 0.7      # share of non-letterhead visible text captured in fields/tables; below -> model fill
    boilerplate_share: float = 0.1 # text in >= this share of documents (ids/numbers masked) is letterhead
    spot_check: bool = True        # tier 1 reads ONE document per type and is compared with the code facts
    min_agreement: float = 0.8     # model values found in the code facts; below -> every document of that type gets a model fill


class LlmConfig(BaseModel):
    # model names per tier live here (config.yaml llm.models), never in code
    models: dict[str, str] = Field(default_factory=dict)
    prices_per_million: dict[str, dict[str, float]] = Field(default_factory=dict)   # USD estimate {model: {in, out}}
    max_output_tokens: dict[str, int] = Field(default_factory=dict)
    timeout_seconds: float = 60
    thinking_level: dict[str, str] = Field(default_factory=dict)   # per tier: minimal|low|medium|high ('' = model default)
    judge_escalate_below: float = 0.7      # tier 2 confidence below this gets a second opinion
    escalation_tier: int = 3               # which tier gives the second opinion (config: tier 2b = flash + more thinking)
    escalate_on_disagreement: bool = False   # spec: tier 3 only when tier 2 confidence is low
    max_doc_chars: int = 6000              # text sent to tier 1 for a document parsed only partly in code
    triage: TriageConfig = Field(default_factory=TriageConfig)
    extract_audit: ExtractAuditConfig = Field(default_factory=ExtractAuditConfig)


class AccuseConfig(BaseModel):
    # only 'knowing' cases at/above this confidence get drafts; final value is calibrated on practice
    min_confidence: dict[str, float] = Field(default_factory=dict)
    default_min_confidence: float = 0.8
    max_entries: int = 25          # entries cited per accusation: focused beats exhaustive (entries_matched/cited)
    # browser origins of the dashboard: final submissions must come from one of these with X-PaperTrail-UI
    ui_origins: list[str] = Field(default_factory=lambda: ["http://localhost:5173", "http://127.0.0.1:5173"])


class AuthConfig(BaseModel):
    enabled: bool = False            # turn on once VONAGE_* and PAPERTRAIL_REVIEWERS are in .env
    brand: str = "PaperTrail"
    secure_cookie: bool = False      # true when served over https


class ClickHouseConfig(BaseModel):
    """ClickHouse runs ALONGSIDE DuckDB (docker-compose). DuckDB stays the default engine for the pipeline."""
    enabled: bool = False
    url: str = "http://127.0.0.1:8123"
    user: str = "papertrail"
    timeout_seconds: float = 120
    low_cardinality_max_share: float = 0.1     # a text column with distinct/rows below this becomes LowCardinality
    low_cardinality_max_distinct: int = 100_000
    stage_dir: str = "data/clickhouse_stage"    # Parquet hand-off DuckDB -> ClickHouse (git-ignored with data/)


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
    scoring: ScoringConfig = Field(default_factory=ScoringConfig)
    pbc: PbcConfig = Field(default_factory=PbcConfig)
    profile: ProfileConfig = Field(default_factory=ProfileConfig)
    llm: LlmConfig = Field(default_factory=LlmConfig)
    accuse: AccuseConfig = Field(default_factory=AccuseConfig)
    auth: AuthConfig = Field(default_factory=AuthConfig)
    clickhouse: ClickHouseConfig = Field(default_factory=ClickHouseConfig)
    secrets: Secrets = Field(default_factory=Secrets)

    def resolved(self) -> "Settings":
        def fix(p: Path) -> Path:
            return p if p.is_absolute() else (REPO_ROOT / p)

        return self.model_copy(update={"data_dir": fix(self.data_dir), "duckdb_path": fix(self.duckdb_path)})

    def dataset_dir(self, dataset: str) -> Path:
        return self.data_dir / require_dataset(dataset)


def _merge(base: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in extra.items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def load_settings(config_path: Path | None = None, **overrides: Any) -> Settings:
    path = config_path or (BACKEND_DIR / "config.yaml")
    raw: dict[str, Any] = {}
    if path.exists():
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    # deployment overlay (e.g. deploy/config.prod.yaml): only the keys that differ from config.yaml
    overlay = os.environ.get("PAPERTRAIL_CONFIG_OVERLAY")
    if overlay and config_path is None and Path(overlay).exists():
        raw = _merge(raw, yaml.safe_load(Path(overlay).read_text(encoding="utf-8")) or {})
    raw.update(overrides)
    return Settings(**raw).resolved()


@lru_cache
def get_settings() -> Settings:
    return load_settings()
