# Decisions

Newest first. Calibration results on practice go here too (Prompt 6).

## 2026-11-28 – Prompt 2: screening rules and entity graph

**Nothing is tied to the practice ledger.** Three layers, each generic:
1. Ledger columns come from the SchemaProfile (Prompt 1). No process column → one stream called `ledger`.
2. Record tables are recognised by content: staff = the *unique* column containing the most ledger preparer/approver
   IDs (first version picked `Manager` because it measured overlap the wrong way round); manager = another column
   whose values are mostly staff IDs; suppliers/customers = "<party> ID/code" + name; limits = title + limit column
   ("unlimited" → no limit); delegations = from/to/validity; disclosures = employee + supplier; free-text person
   references ("Name (p-001)") resolve by ID or name. Overrides: `screening.records` in config.yaml.
3. Keys hidden in memos (counterparty, invoice no., employee no., reversal-of, final-pay markers) are
   case-insensitive regexes in `config.yaml`. Each run reports how many entries each pattern matched and warns when
   counterparty coverage < 30% or a key matches nothing, so a differently worded ledger shows up immediately.

Test `tests/test_screening.py` plants six frauds in a ledger with other column names, semicolons, decimal commas,
DD.MM.YYYY, a signed amount column, a vendor column and differently named record files; all six are found.

**Hits point at people with a role** (preparer, approver, payee, declared_interest, paid_after_leaving...). The
per-person view still counts every role, so an approver who only signed off (e.g. the AP supervisor on re-keyed
invoices) looks heavy. Separating knowing involvement from processing is Prompt 3 (innocence checks).

**Practice:** 22 rules ran, 3 skipped (need fields only PBC documents have), 1.1 s for all rules + graph, 0 model calls,
0 metered units. Graph: 1,387 nodes, 2,563 edges, every edge with entry IDs. Strongest leads match Prompt 0:
Mei P. Hartson (23 re-keyed invoices, quick-paid a supplier an employee had declared an interest in),
Kofi D. Mercombe (self-approved 100,964 wire over his limit, 106 self-approved journals, wires to staff),
Leslie K. Dunman (73/103 claims just under 500), Clara N. Merwell (5 approvals outside delegation),
payroll paid after final pay for 2 employees.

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
