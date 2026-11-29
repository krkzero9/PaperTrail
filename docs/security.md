# Security – PaperTrail

Scope: the FastAPI backend (`backend/`), the React dashboard (`frontend/`), local ClickHouse (`docker-compose.yml`).
The Aikido scan is run by the team in Aikido's web app. Findings are fixed one by one and listed below.

## Aikido findings

| Scan | Date | Critical | High | Medium | Low | Notes |
|---|---|---|---|---|---|---|
| Before | – | – | – | – | – | paste the first scan's counts here |
| After  | – | – | – | – | – | |

| # | Finding (Aikido) | Fix (one line) | Status |
|---|---|---|---|
| 1 | SQL injection: `insert_parquet` builds `INSERT INTO {table}` from a string (`clickhouse/client.py`) | Table references are now built only by `table_ref(database, table)`: each part must match `^[A-Za-z0-9_]{1,128}$` (else `ValueError("Invalid input")`) and is double-quoted; also used for the loader's DROP / CREATE / COUNT. Aikido's AI patch was NOT applied as-is: it validated the already-quoted `"db"."table"` string and would have rejected every load | fixed |
| 2 | Critical – SQL injection: `SHARED_CONTACT_DETAILS` rule put CSV column names into SQL inside raw `"..."` (`screening/rules_parties.py:344`) | Column names come from downloaded record headers (untrusted): now only through `ident()` (double quotes escaped); the field label goes in via `ctx.lit()`. Same hits before/after (339) | fixed |
| 3 | High – SQL injection: ledger-entry route put the ledger table name into SQL inside raw `"..."` (`web/cases.py:158`) | Table reference built with `qualified()` (quoted, escaped) and the catalog name must match `^[a-z0-9_]{1,128}$` (ingest only writes those); `_entries` lookup quoted the same way | fixed |

## Repo prepared for the scan (2026-11-29)

| Check | Result |
|---|---|
| `.env`, `.env.*`, `data/`, `*.duckdb`, `.venv/`, `node_modules/` in `.gitignore` | yes (data/ also holds the ClickHouse volume and Parquet staging) |
| Secrets tracked in git | none: `git ls-files` has no `.env`, keys or data files |
| Secrets in git history (`git log -p --all`) | none: 0 Google API keys, 0 bearer tokens; the only `PAPERTRAIL_REVIEWERS=` lines are doc placeholders (`"Name:+49..."`) |
| Python dependencies | all at their latest release; `pip-audit`: no known vulnerabilities |
| npm dependencies (production) | `npm audit --omit=dev`: 0 vulnerabilities |
| Unused dependencies | none: every backend dependency is imported (`uvicorn` runs the server); `sqlglot` is an optional `clickhouse` extra |
| Package name | a different public PyPI package is also called `papertrail`: install ours only with `pip install -e backend` (never `pip install papertrail`) |

## Hardening

| Area | What is in place | Where |
|---|---|---|
| Login | Password (scrypt hash, constant-time compare, same answer and timing for an unknown user and a wrong password), then a one-time SMS code via Vonage Verify v2 | `web/auth.py` |
| Session | Random 256-bit token in an httpOnly, SameSite=Strict cookie, 12 h; `secure` cookie flag via `auth.secure_cookie` when served over https | `web/auth.py` |
| Every route needs a session | When `auth.enabled`, a middleware answers 401 for everything except `/health` and `/auth/*` | `web/app.py` |
| Login rate limits | 3 code requests per name per 10 min; 10 login / code attempts per client IP per 10 min; a code request is dropped after 3 wrong codes | `web/auth.py` |
| DEV flag | `VONAGE_ENABLED=false` skips the SMS step (password only) and `/auth/status` warns; default true | `web/auth.py`, `.env` |
| Input validation | Dataset names `^[a-z0-9_]{1,32}$` everywhere (`require_dataset`); request bodies are pydantic models with lengths / patterns; path values over 200 chars or with control characters, `..`, `\`, `<`, `>` or an encoded `/` are rejected with 400; numeric query values are bounded | `config.py`, `web/*.py`, `web/app.py` |
| SQL (DuckDB) | Request values only as bound parameters (`?`); identifiers only through `ident()` (double-quoted, quotes escaped) | `db.py`, all queries |
| SQL (ClickHouse) | No request value reaches ClickHouse: the only input is the dataset name (validated, then `ident()`); rule SQL comes from code and config (literals via `RuleContext.lit`, quotes escaped) | `clickhouse/` |
| Security headers | `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Permissions-Policy`, `Cross-Origin-Opener-Policy`, `Content-Security-Policy: default-src 'none'` on the API; `Cache-Control: no-store` on `/auth/*` | `web/app.py` |
| Untrusted documents | Served with `CSP: sandbox` (HTML) or a no-network CSP (PDF / images), `nosniff`, framing only by our own origin; the dashboard iframe for HTML has `sandbox=""`; paths are checked to stay inside the dataset's docs folder | `web/docs.py`, `frontend/src/App.tsx` |
| CORS | Only the dashboard origins from `accuse.ui_origins`; methods GET/POST/DELETE; headers Content-Type, X-PaperTrail-UI | `web/app.py`, `config.yaml` |
| State-changing UI actions | Approve / withdraw also check the `Origin` header and the `X-PaperTrail-UI` header; final accusations only through the dashboard Approve button with a one-time approval token and the typed name | `web/accuse.py`, `accuse/service.py` |
| Secrets | Only from `.env` (`AUDIT_TOKEN`, `GEMINI_API_KEY`, `VONAGE_API_KEY`, `VONAGE_API_SECRET`, `CLICKHOUSE_PASSWORD`, `PAPERTRAIL_REVIEWERS`); `SecretStr` in settings; never logged or returned; Gemini key in a header, never in the URL | `config.py` |
| Outbound calls | Every challenge-API call logged (endpoint, IDs, units, status) without the token; client-side rate limit 50/min, 4 concurrent; idempotency keys on every POST | `docs/pbc_client.py`, `metering/` |
| ClickHouse | Bound to 127.0.0.1 only; password from `.env`; credentials in headers, not URLs | `docker-compose.yml`, `clickhouse/client.py` |

## Known limits (accepted for the hackathon)

- Sessions and rate-limit counters live in memory: a backend restart logs everyone out and resets the counters.
- The backend is served over http on localhost; set `auth.secure_cookie: true` behind https.
- Swagger UI (`/docs`) is behind the login when auth is on; it loads its assets from cdn.jsdelivr.net (allowed in its CSP only).
