# PaperTrail – prompts for Claude Code (IntelliJ)

Setup once:
1. Create the repo, put `CLAUDE.md` in the root, open the folder in IntelliJ.
2. Create `.env` (git-ignored): AUDIT_TOKEN=..., GEMINI_API_KEY=..., VONAGE_API_KEY=..., VONAGE_API_SECRET=...
3. Download into the repo: `docs/openapi.json` from https://audit-clue.exe.xyz/openapi.json,
   and the practice files into `data/practice/` (ledger + records zip).
4. Add `.claude/settings.json` so Claude can't read secrets:
   {"permissions":{"deny":["Read(./.env)","Read(./.env.*)","Bash(git push --force:*)"]}}
5. Open IntelliJ's terminal and run `claude`. Start each step in plan mode (Shift+Tab), approve the plan, then build.
   Run `/clear` between steps.

---

## Prompt 0 – kickoff (paste first)

Read CLAUDE.md, docs/openapi.json and everything in data/practice/ (unzip the records into
data/practice/records/). Do not write application code yet.

Produce docs/data-profile.md with:
1. The ledger's columns, types, row count, date range, and which columns identify the entry number
   (transaction ID), preparer, approver, account, counterparty, amount and description.
2. Every file in the records zip (use index.csv): what it contains and how it joins to the ledger
   (keys like employee IDs, supplier IDs, bank accounts, addresses).
3. Policies that matter for fraud tests (approval limits, segregation of duties, payment rules).
4. A first list of 15 candidate red-flag tests for THIS data, each with: fraud it targets, SQL idea,
   likely innocent explanations.
Then propose the build plan for the steps below and wait for my approval.

## Prompt 1 – skeleton + ingest (1.5 h)

Create the project skeleton from CLAUDE.md (backend Python package with FastAPI, DuckDB file,
frontend Vite app, scripts/download.sh, .gitignore with data/ and .env). Implement ingest/: download
ledger and records for a given dataset name, unzip, and load every CSV into DuckDB with a generic
loader that infers column types (no hard-coded practice columns). Add profile/: a SchemaProfile that maps
roles (entry_id, preparer_id, approver_id, amount, date, account, counterparty, description) using
column names + value patterns, overridable in config. Tests with a small fixture ledger.
Done when: `POST /admin/ingest/practice` loads all tables and GET /admin/profile shows the detected roles.

## Prompt 2 – screening rules + entity graph (3 h)

Implement screening/ as a library of independent rules. Each rule is a SQL template using the
SchemaProfile roles and returns hits (rule_id, entry_ids, person_ids, severity, explanation).
Start with the tests in docs/data-profile.md, including: supplier/employee shared bank account,
address or phone; preparer = approver; approval-limit splitting; duplicate invoices; round amounts;
weekend/holiday or period-end manual entries; reversals; payments to suppliers created shortly before
by the same person; payments after termination; customer refunds/credit notes to unusual accounts;
expenses outside policy. Build graph/: links between people, suppliers, customers, bank accounts and entries.
Store hits in a `rule_hits` table. Zero LLM calls in this step.
Done when: GET /screening/practice lists hits per rule and per person, with entry IDs.

## Prompt 3 – suspect scoring + innocence checks (2 h)

Implement scoring/: per person, combine rule hits into a score with configurable weights; count
independent signals; detect "benefit" links (person or related party receives money). Implement
innocence checks: for each flagged entry, list everyone who touched it and classify their role
(processed per policy / approved within limits / benefited / bypassed controls). Output a ranked
suspect list with score, signals, entries and the people cleared and why.
Coordinate with analysis/ (Python): read an optional `ml_scores` table and blend it in if present.
Done when: GET /suspects/practice returns the ranked list with innocence explanations.

## Prompt 4 – document planner, PBC client, cache (2 h)

Implement docs/: PbcClient with Idempotency-Key (hash of body), client-side rate limiting (50/min,
4 concurrent), 429/503 handling, unit budget cap, logging to api_calls. DocumentCache keyed by transaction
ID: never request an ID twice, store document metadata, files under data/{dataset}/docs/ and SHA256.
DocumentPlanner: for each top suspect pick the 1-3 entries whose documents would most change the
decision (value of information), skip suspects already clearly cleared or proven by data, batch IDs
but respect the 50-documents-per-response limit. Dry-run mode prints the plan and the unit cost
without calling the API.
Done when: a dry run shows the plan; a real run on practice fetches only planned IDs and logs units.

## Prompt 5 – model router + document reading (2.5 h)

Implement llm/: ModelRouter with tiers from CLAUDE.md, model names in backend/config.yaml. Tier 1
extracts fixed JSON fields from each document once (PDF text extraction / image -> Gemini vision /
HTML / CSV parsed in code where possible, model only when needed), cached by document ID + checksum.
Tier 2 judges a suspect from a compact evidence summary and returns {verdict: guilty|innocent|unsure,
confidence, knowing_involvement_signals, cited_entry_ids, cited_document_ids}. Escalate to tier 3 only
if confidence < threshold. TokenLedger records model, tokens in/out, cost per call and per case.
Done when: running a case shows the verdict plus tokens and model per step.

## Prompt 6 – cases, accusations, calibration on practice (2 h)

Implement cases/ (evidence chain per suspect: rule hits -> entries -> documents -> verdict) and
accuse/: drafts with reasoning written by tier 3 (what happened, which entries, which documents,
why it's knowing involvement, why nearby people are not responsible; 50-4000 chars, plain text).
Practice: allow submission after human approval and record the correct/incorrect result. Final:
submission ONLY via the UI approve button, plus list and withdraw. Build a calibration report on
practice: precision per rule, confidence threshold that gives zero wrong accusations, units and
tokens per correct accusation. Write results to docs/decisions.md.
Done when: practice accusations are calibrated and the report exists.

## Prompt 7 – dashboard (frontend teammate, can start after Prompt 2 with mock data) (3 h)

Build the React dashboard styled as a findings panel inside Cortea: review list of findings
(person, amount, confidence, status), finding detail with the evidence chain (rule hits -> ledger
entries -> documents with preview -> reasoning), "people cleared and why", Approve / Reject buttons,
and an efficiency bar always visible: metered units used / budget, LLM tokens, model per step,
cost per case. Every number links back to its source record.
Done when: an auditor can go from a finding to the exact ledger entry and document in two clicks.

## Prompt 8 – 2FA, security, final-day runbook (1.5 h)

Add login with Vonage Verify 2FA. Run through Aikido findings and fix them (dependencies, secrets,
code issues). Write docs/final-runbook.md: exact steps for Sunday 09:00 (download final, ingest,
profile check, screening, scoring, dry-run plan, budget, investigation, review, approve) and a reset
command. Do a full end-to-end rehearsal on practice from an empty database, timed.
Done when: the rehearsal runs end to end in under 30 minutes.

---

## Sunday 09:00 prompt (final dataset)

Dataset is now `final`. Follow docs/final-runbook.md. Ingest final, show the detected SchemaProfile
and flag anything that differs from practice before continuing. Run screening and scoring, then a
DRY-RUN document plan with total units. Wait for my approval before any PBC request. Never submit an
accusation yourself; prepare drafts for review in the UI.

## Reviewer subagent

Saved at `.claude/agents/reviewer.md`.
