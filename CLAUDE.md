# PaperTrail – Cortea's fraud agent

Hackathon project: Big Berlin Hack, Cortea track "Audit Clue: Who Cooked the Books?"
Challenge site: https://audit-clue.exe.xyz (API spec: /openapi.json, saved in docs/openapi.json)

## Goal
Find the employees who knowingly committed fraud in a company's ledger, prove each case with
specific ledger entries and documents, and do it with as few metered document requests and as few
LLM tokens as possible. Pitch: PaperTrail is a new Audit Quality Agent inside Cortea's existing
review workflow, not a separate tool.

## How we are judged (never forget)
1. Who did it: correct accusations, each citing entries + documents. Unsupported accusations count against us.
2. Efficiency: fewer metered units on the Final. Also show LLM token use and model choice per step.
3. Usability: an auditor can trace every conclusion back to the source records.
Key rule: a suspicious transaction is a lead, not a verdict. Separate knowing involvement from an
innocent employee who just processed the entry.

## Timeline
- Saturday: build and calibrate on dataset `practice` (6 people, accuse returns correct true/false; wrong ones still counted).
- Sunday 09:00–14:00: dataset `final` (~1M ledger lines, 20 people, different company and problem,
  NO feedback, wrong accusations count). The engine must be generic: no hard-coded practice names,
  accounts or column positions.
- Sunday afternoon: live demo.

## API facts (source: challenge API page)
- Base URL https://audit-clue.exe.xyz, header `Authorization: Bearer $AUDIT_TOKEN` on every call.
- Free downloads (no token): /api/{dataset}/downloads/ledger and /api/{dataset}/downloads/records (zip with index.csv).
- POST /api/{dataset}/pbc {"transaction_ids":[...]} -> documents with download_path. 1 metered unit PER ID.
  Max 100 IDs/request, max 50 docs/response (422 CLARIFICATION_REQUIRED too_broad if more).
- GET {download_path} -> PDF / image / HTML / CSV, checksum in X-Content-SHA256.
- POST /api/{dataset}/accuse {name, employee_id, transaction_ids(1-100), document_ids(1-20, only ones we received), reasoning(50-4000 chars)}.
- GET /api/final/accuse (list), DELETE /api/final/accuse/{id} (withdraw), GET /api/{dataset}/usage (metered_units).
- Every POST must carry an `Idempotency-Key` (we derive it from a hash of the body) so retries are free.
- Limits: 60 requests/min per team (rejected ones count), max 4 concurrent. 429 -> obey Retry-After. 503 -> retry same key.
- Do not probe the service or try anything security-related against it.

## Architecture
```
downloads ─► ingest ─► DuckDB (ledger, staff, suppliers, customers, policies...)
                         │
             schema profiler (auto-detect columns, preparer/approver IDs, amounts, dates, counterparties)
                         │
             screening rules (SQL, zero tokens) ─► entity graph (people ↔ suppliers ↔ bank accounts ↔ entries)
                         │
             suspect scoring (rules + anomaly model) ─► innocence checks (who only processed vs who benefits)
                         │
             document planner (value of information + unit budget) ─► PBC client (cache, idempotency)
                         │
             model router: tier 1 extract ─► tier 2 judge ─► tier 3 hard cases + reasoning writer
                         │
             case store (evidence chain) ─► accusation manager (human approval) ─► dashboard
```

## Model routing (token efficiency)
- Tier 0, no model: joins, rules, scoring, graph. Default for everything possible.
- Tier 1, small/fast Gemini (Flash-Lite class): extract fixed JSON fields from each document ONCE
  (amounts, dates, bank accounts, names, signatures, approvals, anomalies). Cache result by document ID + checksum.
- Tier 2, mid Gemini (Flash class): judge one suspect from a compact evidence summary (< ~1.5k tokens).
- Tier 3, strongest Gemini (Pro class): only when tier 2 confidence is low, plus writing final reasoning text.
- Model names live in config (`backend/config.yaml`), never in code. Use a billing-enabled key (paid tier) so data
  isn't used for training.
- Log per call: step, model, input/output tokens, latency, cost estimate. Show totals per case in the UI.
- Never send raw ledger rows or whole files to a model. Structured JSON in, structured JSON out, short fixed prompts.

## Accuracy rules
- An accusation needs: (a) at least two independent data signals pointing at the person, (b) at least one
  document that confirms knowing involvement (benefit, approval bypass, concealment, altered document),
  (c) an explanation of why nearby people (clerks, approvers who followed policy) are NOT responsible.
- Signals of KNOWING involvement: the person or a related party benefits (bank account, address, relative),
  segregation-of-duties breaches, approval-limit splitting, backdating, edited/duplicate documents,
  overrides of policy, entries hidden at period end or reversed.
- Expect noise: honest mistakes, unusual but legitimate transactions, missing paperwork. Missing paperwork alone is not fraud.
- Confidence score per suspect (0–1). Final: only propose accusations above the threshold calibrated on practice.
- The fraudsters did not all act together: cluster cases, don't assume one ring.

## Hard safety rules for this codebase
- NEVER call POST /api/final/accuse automatically. Final accusations are only sent after a human clicks Approve in the UI.
- NEVER request the same transaction ID twice: check the document cache first. Every POST carries an Idempotency-Key.
- Unit budget: configurable hard cap per dataset; the PBC client refuses requests above it and logs a warning.
- Rate limiter: max 50 requests/min and 4 concurrent, client-side, before the server limits us.
- Secrets only from `.env` (AUDIT_TOKEN, GEMINI_API_KEY, VONAGE_*). Never print, log or commit them.
- Every external call is logged (endpoint, IDs, units, status) into the `api_calls` table for the demo.

## Tech stack
- Backend: Python 3.11+ with FastAPI + uvicorn, package `papertrail` in `backend/`. httpx for external calls,
  pydantic-settings for config. Type hints everywhere.
- Analytics: DuckDB, one file `data/papertrail.duckdb` (no Docker). One schema per dataset (`practice`, `final`)
  holding the loaded tables, plus schema `app` for api_calls, ingest catalog, rule_hits, cases. Screening rules are SQL.
- DuckDB allows one writing process at a time: the backend opens short-lived connections per operation, so a
  notebook can open the file while the backend is idle. Never keep a connection open across requests.
- ML/analysis: notebooks and scoring experiments in `analysis/` (pandas, scikit-learn), owned by the ML engineer.
  Shares the `papertrail` package and the DuckDB file; results go into DuckDB tables (e.g. `app.ml_scores`), never ad-hoc files.
- LLM: Gemini REST via httpx behind protocols `ExtractionModel`, `JudgeModel`, `ReasoningModel`.
- Frontend: React + Vite + TypeScript in `frontend/`, styled as a findings panel that could live inside Cortea.
- Auth: login with Vonage Verify 2FA. Security scan: Aikido on the repo.
- Tests: pytest; respx to mock the challenge API and Gemini; DuckDB in a temp file for integration tests.

## Repo layout
```
backend/papertrail/
  ingest/      downloads, unzip, load into DuckDB
  profile/     schema detection for unknown ledgers
  screening/   SQL rule library (one class or .sql file per rule, each returns hits with entry IDs)
  graph/       entity links people/suppliers/accounts/entries
  scoring/     suspect scores, innocence checks
  docs/        document planner, PBC client, cache, downloads
  llm/         model router, prompts, token ledger
  cases/       evidence chain, case store, confidence
  accuse/      accusation drafts, approval, submission, withdrawal
  metering/    api_calls + usage tracking
  web/         FastAPI routes for the frontend and admin
backend/config.yaml  non-secret settings: model names, budgets, rule weights, profile overrides
backend/tests/       pytest, fixtures
analysis/      Python notebooks and scoring experiments (imports papertrail)
frontend/      React dashboard
docs/          openapi.json, practice brief, decisions.md, rules-catalog.md
data/          downloaded files (git-ignored)
```

## Commands
- Setup once: `cd backend && python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"`
- Backend: `cd backend && .venv/bin/uvicorn papertrail.web.app:app --reload` (http://127.0.0.1:8000/docs)
- Tests: `cd backend && .venv/bin/pytest`
- Frontend: `cd frontend && npm run dev`
- Download practice data: `./scripts/download.sh practice`

## Working conventions
- Plan first for any change touching more than one package. Keep commits small: `feat(screening): ...`.
- Every screening rule documents: what fraud it targets, why it's suspicious, common innocent explanations.
- Write findings and calibration results to `docs/decisions.md` (thresholds, which rules worked on practice).
- Prefer simple, readable code. This is a ~24-hour build; correctness and traceability beat cleverness.
