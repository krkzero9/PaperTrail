# Decisions

Newest first. Calibration results on practice go here too (Prompt 6).

## 2026-11-28 – Prompt 1: skeleton and ingest

**Stack: Python + FastAPI + DuckDB (was Java + Spring Boot + ClickHouse).**
Faster to build in 24 h, one language with the ML engineer, no Docker dependency on Sunday morning.
Screening rules stay SQL either way. DuckDB file: `data/papertrail.duckdb`, schema per dataset, schema `app`
for application tables. Backend connections are short-lived because DuckDB allows one writing process.

**Every CSV is parsed by Python's strict csv module first, then loaded by DuckDB.**
Found during testing: DuckDB's CSV reader *silently drops all rows after an unterminated quote*, even with
`strict_mode`. A ledger missing rows without an error would corrupt every conclusion. Now a broken quote fails
the ingest with a line number, and the loaded row count must equal the parsed row count. Cost: ~22 s for a
1.08M-line ledger (measured on practice ×10), acceptable for a one-time load.

**Generic file handling, nothing practice-specific:**
- Header = first line after a metadata preamble (`Record,…` / blank line); preamble kept as metadata.
- Trailing short label/value rows ("Total debits,…") are a *footer*, stored as metadata, not data.
  Practice: every trial balance has 3. Loading them as rows would double-count totals.
- Delimiter detected (`,` `;` tab `|`); encoding UTF-8, else cp1252/latin-1 with a warning.
- Types inferred from all values: BIGINT, DECIMAL(38,s), DATE (ISO, D.M.Y, and M/D/Y vs D/M/Y decided by
  values > 12), TIMESTAMP, else text. Leading-zero values stay text (IDs). Decimal commas supported.
- If a slash date column never shows a part > 12, the order is taken from `config.yaml`
  (`ingest.ambiguous_slash_date_order`) and the ingest reports it as AMBIGUOUS. Check this on Sunday.
- Every loaded table has `_row` = data row number in the source file, for traceability.

**Ledger roles (SchemaProfile)** come from column names *and* value patterns, with per-dataset overrides in
`config.yaml`. Verified on practice (all 17 roles, all high confidence) and on a differently shaped test ledger
(semicolons, DD.MM.YYYY, decimal commas, "JE No", "Created By ID", "Vendor", signed amount).
Practice has no counterparty column: counterparties must be parsed from the memo (Prompt 2).

**Practice ingest result:** 107,930 ledger lines / 45,165 entries, debits = credits = 713,535,791.23,
0 unbalanced entries, 36 record tables, 52 PDF/HTML files catalogued, 2 downloads logged at 0 units.
