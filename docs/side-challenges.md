# Side challenges – where each partner technology lives in PaperTrail

## ClickHouse – the screening engine at ledger scale

**What it does.** Runs every screening rule (segregation of duties, approval limits, duplicates, payees not in the
supplier master, pay after leaving, ...) as SQL over the full ledger, next to DuckDB. Each rule is written once (DuckDB SQL)
and translated to ClickHouse SQL automatically, and every rule is checked for parity: same hits on both engines.

**Where.**
- `docker-compose.yml` (ClickHouse, localhost only).
- `backend/papertrail/clickhouse/`:
  - `loader.py`: DuckDB → Parquet → MergeTree. `ORDER BY (date, entry_id)`; text columns with few distinct values become `LowCardinality`, detected from the data.
  - `translate.py`: DuckDB → ClickHouse SQL.
  - `runner.py`: timed run plus the parity check.
- Endpoints:
  - `POST /clickhouse/{dataset}/screen`: full screening in one call.
  - `GET /metrics/screening`.
- Dashboard: the Overview header shows the line and has a **Run on ClickHouse** button.

**Metric to show.** "21 rules on 107,930 ledger rows in 1.76 s (clickhouse)":
- parity 21/21 rules identical to DuckDB;
- 48 tables loaded in about 2 s;
- per-rule timings in `GET /metrics/screening`.

The final ledger (~1M rows) is where ClickHouse earns its place. Run it there and quote that number.

## Gemini – the right model for each step, and the token bill per case

**What it does.**
- Tier 0 is code, with no model: rules, scoring and the verdict rules.
- Tier 1, Flash-Lite:
  - reads scans and images with vision;
  - spot-checks the code parser for each document type.
- Tier 2, Flash:
  - decides who is worth buying documents for (triage);
  - judges one suspect from a compact evidence summary.
- Tier 3, Pro: only when tier 2's confidence is below 0.7, and for the accusation reasoning text.
- How it's called: structured JSON output with a schema, temperature 0, short fixed prompts. No raw ledger rows or whole files are ever sent. Results are cached by document ID + checksum.

**Where.**
- `backend/papertrail/llm/`:
  - `models.py`: `ModelRouter`, the token ledger, `app.llm_calls`;
  - `extract*.py`: document reading;
  - `triage.py`: who gets documents.
- `backend/papertrail/cases/judge.py`: the judge.
- Model names only in `backend/config.yaml` (`llm.models`).
- Endpoint: `POST /cases/{dataset}/{person}/judge`.
- Dashboard:
  - Overview: **Model per step** and **Tokens per case** tables;
  - case page: per-step model and tokens, plus a **Judge with rules + Gemini** button.

**Metric to show.** One case, Clara N. Merwell:

| | |
|---|---|
| Rules verdict | knowing |
| Gemini (gemini-3.5-flash, tier 2) | knowing |
| Final | knowing, confidence 0.98 |
| Tokens / cost | **34,466 tokens, $0.013** |

The 34,466 tokens split into:
- triage: 5.4k
- scan reading: 1.2k
- reading check: 26.2k
- judge: 1.6k

Whole practice run: about 84k tokens, about $0.03.

## Vonage – two-factor login for the people who approve accusations

**What it does.**
1. The auditor signs in with a name and password (scrypt hash in `.env`).
2. Vonage Verify v2 sends a 6-digit SMS code, which the auditor enters.
3. That gives a session cookie.

With login on, every API route and the dashboard need that session; only `/health` is public. Wrong passwords and wrong codes are rejected and rate-limited. `VONAGE_ENABLED=false` skips the SMS step for local development.

**Where.**
- `backend/papertrail/web/auth.py`:
  - `POST /auth/start` checks the password and starts Vonage Verify (`POST https://api.nexmo.com/v2/verify/`);
  - `POST /auth/check` checks the code.
- The login guard is in `backend/papertrail/web/app.py`.
- The sign-in screen is in `frontend/src/App.tsx` (`Login`).
- Accounts and keys live in `.env` only.

**Metric to show.** The live 2FA flow:
1. Sign in with name + password.
2. An SMS arrives.
3. A wrong code is rejected (401).
4. The right code opens the dashboard.

Any data route called without a session returns 401.

## Aikido – security scan and hardening

**What it does.** The repository was prepared for a clean scan:
- no secrets in code or git history;
- dependencies current and audited.

Basic hardening added:
- input validation;
- parameterized SQL;
- security headers;
- CORS limited to the dashboard;
- login rate limits.

The scan itself runs in Aikido's web app. Each finding is fixed and logged.

**Where.** The checklist and the before/after table are in `docs/security.md`.

**Metric to show.** Aikido findings before / after (counts by severity in `docs/security.md`).
