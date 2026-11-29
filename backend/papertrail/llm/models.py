"""Model layer: Gemini REST behind small protocols, a router by tier, and a token ledger.

Tiers (CLAUDE.md): 0 = no model (code); 1 = small model extracts fixed JSON from a document once;
2 = mid model judges one suspect from a compact summary; 3 = strongest model only when tier 2 is unsure,
and for the final reasoning text. Model names come from config.yaml (llm.models), never from code.
Every call is logged to app.llm_calls with step, model, tokens in/out, latency and cost estimate.
Structured JSON in, structured JSON out; never raw ledger rows or whole files.
"""

from __future__ import annotations

import base64
import json
import logging
import time
from dataclasses import dataclass
from typing import Protocol

import httpx

from papertrail.config import Settings
from papertrail.db import APP_SCHEMA, Database

log = logging.getLogger(__name__)

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


class ModelUnavailable(RuntimeError):
    """No API key, or the model call failed: callers fall back to tier 0 and say so."""


@dataclass
class ModelReply:
    data: dict
    model: str
    tokens_in: int
    tokens_out: int
    latency_ms: int
    cost_usd: float


class JsonModel(Protocol):
    def generate_json(self, *, tier: int, step: str, system: str, prompt: str, schema: dict,
                      attachment: tuple[bytes, str] | None = None, case: str = "") -> ModelReply: ...


def _ddl(db: Database) -> None:
    with db.write() as con:
        con.execute(f"""CREATE TABLE IF NOT EXISTS {APP_SCHEMA}.llm_cache (
            key VARCHAR PRIMARY KEY, model VARCHAR, step VARCHAR, data_json VARCHAR, tokens_in INTEGER,
            tokens_out INTEGER, created_at TIMESTAMP DEFAULT current_timestamp)""")
        con.execute(f"""CREATE TABLE IF NOT EXISTS {APP_SCHEMA}.llm_calls (
            ts TIMESTAMP DEFAULT current_timestamp, dataset VARCHAR, step VARCHAR, tier INTEGER, model VARCHAR,
            case_id VARCHAR, tokens_in INTEGER, tokens_out INTEGER, latency_ms INTEGER, cost_usd DOUBLE,
            status VARCHAR, error VARCHAR)""")


def record_llm_call(db: Database, dataset: str, step: str, tier: int, model: str, case: str, tin: int, tout: int,
                    ms: int, cost: float, status: str = "ok", error: str = "") -> None:
    try:
        _ddl(db)
        with db.write() as con:
            con.execute(f"INSERT INTO {APP_SCHEMA}.llm_calls VALUES (current_timestamp, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        [dataset, step, tier, model, case, tin, tout, ms, cost, status, error[:300]])
    except Exception:   # logging must never break the pipeline
        log.exception("could not record llm call")


class GeminiModel:
    """Gemini generateContent with JSON output (responseSchema). Key only from .env (GEMINI_API_KEY)."""

    def __init__(self, settings: Settings, db: Database, dataset: str, client: httpx.Client | None = None):
        self.s, self.db, self.dataset = settings, db, dataset
        self.client = client or httpx.Client(timeout=settings.llm.timeout_seconds)

    def model_for(self, tier: int) -> str:
        name = self.s.llm.models.get(f"tier{tier}")
        if not name:
            raise ModelUnavailable(f"no model configured for tier {tier} (llm.models.tier{tier})")
        return name

    def _cost(self, model: str, tin: int, tout: int) -> float:
        p = self.s.llm.prices_per_million.get(model, {})
        return round(tin / 1e6 * p.get("in", 0.0) + tout / 1e6 * p.get("out", 0.0), 6)

    def generate_json(self, *, tier: int, step: str, system: str, prompt: str, schema: dict,
                      attachment: tuple[bytes, str] | None = None, case: str = "") -> ModelReply:
        key = self.s.secrets.gemini_api_key.get_secret_value()
        if not key:
            raise ModelUnavailable("GEMINI_API_KEY is not set in .env")
        model = self.model_for(tier)
        # identical request (model + prompt + schema + attachment) -> cached reply, 0 tokens, logged as cached
        import hashlib
        ck = hashlib.sha256(json.dumps([model, system, prompt, schema, self.s.llm.thinking_level.get(f"tier{tier}"),
                                        hashlib.sha256(attachment[0]).hexdigest() if attachment else None],
                                       sort_keys=True).encode()).hexdigest()
        _ddl(self.db)
        with self.db.connect() as con:
            hit = con.execute(f"SELECT data_json FROM {APP_SCHEMA}.llm_cache WHERE key = ?", [ck]).fetchone()
        if hit:
            record_llm_call(self.db, self.dataset, step, tier, model, case, 0, 0, 0, 0.0, "cached")
            return ModelReply(json.loads(hit[0]), model, 0, 0, 0, 0.0)
        parts: list[dict] = [{"text": prompt}]
        if attachment:
            data, mime = attachment
            parts.append({"inline_data": {"mime_type": mime, "data": base64.b64encode(data).decode()}})
        body = {"systemInstruction": {"parts": [{"text": system}]},
                "contents": [{"role": "user", "parts": parts}],
                "generationConfig": {"responseMimeType": "application/json", "responseSchema": schema,
                                     "temperature": 0, "maxOutputTokens": self.s.llm.max_output_tokens.get(f"tier{tier}", 1024)}}
        level = self.s.llm.thinking_level.get(f"tier{tier}")
        if level:
            body["generationConfig"]["thinkingConfig"] = {"thinkingLevel": level}
        t0 = time.monotonic()
        tin = tout = 0
        try:
            r = None
            for attempt in range(3):
                r = self.client.post(GEMINI_URL.format(model=model), json=body, headers={"x-goog-api-key": key})
                if r.status_code in (429, 500, 503) and attempt < 2:
                    time.sleep(float(r.headers.get("Retry-After", 2 ** attempt)))
                    continue
                break
            if r.status_code != 200:
                raise ModelUnavailable(f"Gemini {model} returned {r.status_code}: {r.text[:200]}")
            out = r.json()
            usage = out.get("usageMetadata", {})
            tin, tout = usage.get("promptTokenCount", 0), usage.get("candidatesTokenCount", 0) + usage.get("thoughtsTokenCount", 0)
            text = "".join(p.get("text", "") for p in out["candidates"][0]["content"]["parts"])
            data = json.loads(text)
        except (httpx.HTTPError, KeyError, IndexError, ValueError) as e:
            ms = int((time.monotonic() - t0) * 1000)
            record_llm_call(self.db, self.dataset, step, tier, model, case, tin, tout, ms, self._cost(model, tin, tout),
                            "error", str(e))
            raise ModelUnavailable(f"{model}: {type(e).__name__}: {e}") from e
        except ModelUnavailable as e:
            record_llm_call(self.db, self.dataset, step, tier, model, case, 0, 0, int((time.monotonic() - t0) * 1000), 0,
                            "error", str(e))
            raise
        ms = int((time.monotonic() - t0) * 1000)
        cost = self._cost(model, tin, tout)
        record_llm_call(self.db, self.dataset, step, tier, model, case, tin, tout, ms, cost)
        with self.db.write() as con:
            con.execute(f"INSERT OR REPLACE INTO {APP_SCHEMA}.llm_cache VALUES (?, ?, ?, ?, ?, ?, current_timestamp)",
                        [ck, model, step, json.dumps(data), tin, tout])
        return ModelReply(data, model, tin, tout, ms, cost)


def token_totals(db: Database, dataset: str, case: str | None = None, also: list[str] | None = None) -> dict:
    """Per step / tier / model totals. With `case`: that person's calls plus `also` (the IDs the per-document
    steps log as case: the case's document IDs and entry IDs), so a case's tokens include reading its documents."""
    _ddl(db)
    q = f"""SELECT step, tier, model, count(*), sum(tokens_in), sum(tokens_out), sum(cost_usd), sum(latency_ms),
                   count(*) FILTER (WHERE status <> 'ok')
            FROM {APP_SCHEMA}.llm_calls WHERE dataset = ?"""
    args: list = [dataset]
    if case:
        ids = [case, *sorted(set(also or []) - {case})]
        q += f" AND case_id IN ({', '.join('?' * len(ids))})"
        args += ids
    with db.connect() as con:
        rows = con.execute(q + " GROUP BY 1, 2, 3 ORDER BY 2, 1", args).fetchall()
    steps = [{"step": r[0], "tier": r[1], "model": r[2], "calls": r[3], "tokens_in": r[4] or 0, "tokens_out": r[5] or 0,
              "cost_usd": round(r[6] or 0, 6), "latency_ms": r[7] or 0, "errors": r[8]} for r in rows]
    # cached replies are logged with status 'cached' and 0 tokens; they are not errors
    with db.connect() as con:
        cached = con.execute(f"SELECT step, tier, count(*) FROM {APP_SCHEMA}.llm_calls WHERE dataset = ? AND status = 'cached'"
                             + (f" AND case_id IN ({', '.join('?' * (len(args) - 1))})" if case else "") + " GROUP BY 1, 2",
                             args).fetchall()
    for st in steps:
        n = next((c[2] for c in cached if c[0] == st["step"] and c[1] == st["tier"]), 0)
        st["cached"], st["errors"] = n, max(0, st["errors"] - n)
    return {"steps": steps, "tokens_in": sum(s["tokens_in"] for s in steps), "tokens_out": sum(s["tokens_out"] for s in steps),
            "cost_usd": round(sum(s["cost_usd"] for s in steps), 6), "calls": sum(s["calls"] for s in steps)}


# All model calls go through the router: it picks the model for a tier from config.yaml (llm.models), applies the
# JSON schema / temperature 0 / token limits, caches by prompt (documents: by document ID + checksum), and writes the
# token ledger (app.llm_calls). The Gemini REST client is the router's only backend.
ModelRouter = GeminiModel


def check_connection(settings: Settings, db: Database, client: httpx.Client | None = None) -> dict:
    """Is Gemini reachable with our key, and do the configured tier models exist? One tiny logged call."""
    key = settings.secrets.gemini_api_key.get_secret_value()
    out: dict = {"key_set": bool(key), "models": dict(settings.llm.models)}
    if not key:
        out["ok"] = False
        out["error"] = "GEMINI_API_KEY is not set in .env (repo root); restart the backend after adding it"
        return out
    c = client or httpx.Client(timeout=settings.llm.timeout_seconds)
    try:
        r = c.get("https://generativelanguage.googleapis.com/v1beta/models", params={"pageSize": 1000},
                  headers={"x-goog-api-key": key})
        if r.status_code != 200:
            out["ok"] = False
            out["error"] = f"Gemini rejected the key: HTTP {r.status_code} {r.json().get('error', {}).get('message', '')[:200]}"
            return out
        available = {m["name"].split("/", 1)[-1] for m in r.json().get("models", [])}
        out["tier_models_available"] = {t: (m in available) for t, m in settings.llm.models.items()}
        try:
            reply = GeminiModel(settings, db, "app", client=c).generate_json(
                tier=1, step="connection_check", system="Return JSON only.", prompt='Reply {"ok": true}',
                schema={"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]})
            out["test_call"] = {"model": reply.model, "tokens_in": reply.tokens_in, "tokens_out": reply.tokens_out,
                                "latency_ms": reply.latency_ms, "reply": reply.data}
            out["ok"] = all(out["tier_models_available"].values())
        except ModelUnavailable as e:
            out["ok"] = False
            out["error"] = str(e)[:300]
        return out
    finally:
        if client is None:
            c.close()
