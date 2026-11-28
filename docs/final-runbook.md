# Final-day runbook (Sunday 09:00–14:00, dataset `final`)

Rules that never change: **no PBC request without a human approving the plan**, **no accusation without a human
clicking Approve in the dashboard**, a transaction ID is never requested twice, secrets only in `.env`.
Rehearsed on practice from a reset database: pipeline 9 s, investigation ~150 s (documents cached).
On final add the PBC fetch: ~2 s per entry at one ID per request, plus downloads (~3 s per document).

## 0. Before 09:00 (once)
1. `.env` (repo root) has `AUDIT_TOKEN`, `GEMINI_API_KEY` and, for 2FA, `VONAGE_API_KEY`, `VONAGE_API_SECRET`,
   `PAPERTRAIL_REVIEWERS="Your Name:+49…"`. Then set `auth.enabled: true` in `backend/config.yaml`.
2. Tell the team: **nobody runs bulk document scripts on `final`** (1 unit per ID; the practice team total is
   2,030 units, only 40 of them PaperTrail's). The final budget counts the whole team (`budget_scope.final: team`).
3. Check `backend/config.yaml`: `pbc.budgets.final` (default 40) and `accuse.min_confidence.final` (0.9).
4. Start: `cd backend && .venv/bin/uvicorn papertrail.web.app:app` and `cd frontend && npm run dev`;
   open http://127.0.0.1:5173, switch to **final**, log in with the SMS code.
5. `curl -s http://127.0.0.1:8000/llm/check` → `"ok": true` (one tiny logged Gemini call).

## 1. Ingest, profile, screen, score, plan (free, ~1–3 min for ~1M lines)
```
cd backend && .venv/bin/python -m papertrail.pipeline run final
```
Read the output before going on:
- `profile_roles`: every role should be `(high)`/`(medium)`. Missing preparer/approver/date/amount → stop and add
  an override in `config.yaml` → `profile.overrides.final`, then rerun.
- `profile_warnings`, `warnings`: date order, counterparty coverage (< 30 % → memo patterns need a look).
- `candidates` / `leads`, then the **plan**: `plan_id`, `units`, `budget`.
Optionally narrow it: `GET /docs/final/plan?max_units=20` (dry run, free).

## 2. Approve the document plan (spends units: human decision)
Review the plan (`GET /docs/final/plan` lists every entry and why). Then, logged in:
```
curl -s -X POST "http://127.0.0.1:8000/docs/final/plans/<plan_id>/execute?confirm=true" -b <session cookie>
```
or execute from the API docs page. The client refuses anything above the budget, logs every call in
`app.api_calls`, never sends an ID already held, and verifies every document's SHA-256.

## 3. Investigate (no units, Gemini tokens only, ~2–4 min)
```
.venv/bin/python -m papertrail.pipeline investigate final
```
Reads documents (code first; images and scans via Flash-Lite), judges each suspect (Flash, second opinion Flash
with high thinking), writes drafts for `knowing` cases ≥ threshold (reasoning by Pro). Identical model requests
are cached: rerunning costs ~0. Optional second plan for `unclear` people with remaining budget → back to step 2.

## 4. Review and approve (human, dashboard)
For each draft: open the finding → check the deciding document findings (red rows), click an entry chip (exact
ledger lines with file + row numbers) and a document (sandboxed preview), read "People cleared and why".
Approve only when the evidence shows benefit, a bypassed control on a payment the person set up, or concealment.
Approve → type the full name → Approve and send. Reject anything doubtful (wrong accusations count).
Withdraw a final accusation from its draft if needed. `GET /accuse/final/remote` shows what the server holds.

## 5. Demo numbers
The efficiency bar: units / budget, tokens, cost, model per step; per case in the detail header.
`GET /efficiency/final`, `GET /tokens/final`.

## Reset
```
.venv/bin/python -m papertrail.pipeline reset final          # analysis only; document cache + sent accusations kept
.venv/bin/python -m papertrail.pipeline reset final --all    # also drops paid documents (asks to type the name)
```
Never use `--all` on final: re-fetching documents costs units again. A backup of the database is one
`cp data/papertrail.duckdb data/papertrail.backup.duckdb` (with the backend stopped).

## If something breaks
- 429 from the challenge API: the client waits for Retry-After; do not rerun in a loop.
- `DATASET_FROZEN`: final is not released yet.
- Gemini errors: `GET /llm/check`; the pipeline falls back to tier 0 verdicts and template reasoning.
- DuckDB "Could not set lock": a second process has the file open (stop the backend or the notebook).
