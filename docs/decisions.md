# Decisions

Newest first. Calibration results on practice go here too (Prompt 6).

## 2026-11-28 — Prompts 6–8: accusations, dashboard, 2FA, runbook, rehearsal

**Gemini:** connected (key from the hackathon project). The 2.5 models are closed to new users; now tier 1
`gemini-3.5-flash-lite` (documents), tier 2 `gemini-3.5-flash` (judge), tier 3 `gemini-3.1-pro-preview`
(accusation reasoning only), tier 4 `gemini-3.5-flash` + high thinking (second opinion when tier 2 is unsure or
disagrees with the rules). Thinking capped per tier (tier 1/2 trivial call: 142 -> 9 output tokens).
Bug found: high thinking hit the 1,024-token limit and truncated the JSON in 27 of 31 escalations, silently keeping
the tier 2 answer; limit raised to 8,192 and failures are now recorded on the case. Identical model requests are
cached (`app.llm_cache`).

**Documents:** 2nd practice plan (14 units, human-authorised) -> 297 documents total for 40 entries, all verified;
PaperTrail practice budget now fully used (40/40). 287/297 read in code, 10 images/scanned PDFs by Flash-Lite
(owner tables included). New generic finding: *concealment*: two vouchers for the same order and amount whose
invoice numbers differ by an added suffix (duplicate check "clear"). It moved Mei P. Hartson to knowing.

**Verdicts on practice (rules + model agree on all 8):** Kofi D. Mercombe, Clara N. Merwell, Robert E. Langman,
Kenji D. Oakley, Mateo Y. Thornley, Mei P. Hartson, Leslie K. Dunman, Mateo D. Garwick. The model says knowing for
Cyrus C. Halworth, Laura E. Winwood and three payees, but the documents do not show benefit or a payee the person set
up, so they stay unclear (the model weighs evidence, it cannot create it). Practice has 6 culprits, so at least 2 of
the 8 are expected to be wrong; weakest: Robert E. Langman / Mateo Y. Thornley (2 small self-approved own expense
claims) and Mateo D. Garwick (splitting, 41 %). **Not yet calibrated against accuse feedback: no practice accusation
has been sent** (needs a human Approve in the dashboard; run the calibration report afterwards:
`POST /accuse/practice/calibration/write`).

**Drafts:** cite <= 25 focused entries (key-finding entries first) and <= 20 held documents; reasoning by Pro
(~1,400 chars), template fallback without a model.

**Safety gate:** approval = one-time token from the dashboard + typed full name + (final) dashboard Origin and
`X-PaperTrail-UI` header + 2FA session when `auth.enabled`. PBC plan execution also needs the 2FA session.

**Security pass (local, Aikido still to be connected on its platform):** npm audit 0, pip-audit 0 after upgrading
pip (only pip itself had advisories), no secrets in git history, `.env` ignored, no eval/shell/pickle/unsafe HTML;
document previews: HTML in a sandboxed iframe with `CSP: sandbox`, PDFs/images with `default-src 'none'`.

**Rehearsal (practice, reset with document cache kept):** pipeline 9 s, investigation 148 s, total under 3 min
(target 30 min). Model cost for a full practice investigation from scratch ~$0.25 (judge $0.04 + reasoning $0.20);
total Gemini spend today ~$1.37 including all experiments.

## 2026-11-28 — Prompts 4–5: documents, reading, verdicts

**PBC spend (practice):** PaperTrail spent 26 units (plan `plan-bd7b741ad668b746`, approved by a human, one ID
per request) and got 221 documents for 26 entries (avg 8.5 per entry), all SHA-256 verified. The team had already
spent 1,926 units on practice outside PaperTrail (a bulk script), so the budget scope is now per dataset:
`practice: own` (count only PaperTrail's spend), `final: team` (strict server count).

**Planner:** value of information per entry = signal contribution (hit key entry x1.5), +1 for benefit entries,
+0.5 per other suspect sharing it; one entry per rule; floor max(1.0, 40% of the suspect's best). The first plan
fetched Mei's *original* invoice, not the re-keyed copy; fixed (hit key first). Next plan for her: GJ-2025-0015666.

**Reading documents:** 213/221 parsed in code (tier 0, zero tokens): HTML key-value tables, `lb`/`vl` divs,
e-mail blocks, CSV preamble + table. 8 images/scans need tier 1 (no Gemini key yet: marked `unread`).

**Tier 0 verdict rules (calibrated by inspection, not yet by accuse feedback):**
- knowing = enough signals AND (bypass on an entry where money went to a payee the person keyed / a shell or
  duplicate payee, or an edit of their own bank record) OR (money to self/relative on an entry they handled actively).
- bypass alone (self-approval via override on routine accruals) -> unclear: "may be a process failure".
- payee-only roles (received money, did not handle) never count as knowing.
- a personnel file with no leave date contradicts only "paid after leaving" signals.
Result: knowing Clara N. Merwell, Kofi D. Mercombe, Robert E. Langman, Kenji D. Oakley, Mateo Y. Thornley,
Leslie K. Dunman, Mateo D. Garwick; unclear Cyrus C. Halworth, Dev K. Mercombe, Laura E. Winwood, Mei P. Hartson...;
innocent Clara Y. Whitson, Callum E. Northwood. Open doubts: CEO/CFO self-approved small own expense claims
(2 entries, 1,971) may be noise; Mei needs the copy-invoice documents.

## 2026-11-28 – Prompt 3: suspect scoring and innocence checks

**Score = how strongly the person's *role* shows knowing involvement, not how many hits mention them.**
Each hit gives every person on it `severity base (H 3 / M 1.5 / L 0.5) × role weight × volume`. Role weights
(`scoring/weights.py`, overridable in config.yaml) separate doing from processing: re-keying an invoice 1.0,
approving it within your limit 0.15, being the declarant of a supplier you never touched 0.1.
Independent signals = distinct rule *families* (approval, duplicate, splitting, payroll, related party, shell payee,
revenue, timing) where the contribution ≥ 0.75 and the role weight ≥ 0.5. Inside a family: strongest hit + 0.3 × rest,
capped at 2 × strongest (first version let 100 small approver-not-manager hits score 0.78 with zero signals).
Score = 1 − exp(−raw / 6), blended 80/20 with `app.ml_scores` when the ML engineer has written rows.

**Benefit from ledger data:** paid directly (payee name = employee), entries under their own employee number
(claims, payroll), a party they declared an interest in *and* handled, a payee sharing their surname.

**Innocence check per flagged entry** (entries of H/M hits): preparer, approver and beneficiaries are classified
benefited > bypassed_controls (self-approval, over limit, no authority, owning a re-key/override) > initiated_anomaly >
approved_within_limits > processed_per_policy. People with only the last two, no own signal and no benefit are
**cleared with a reason** and removed from the list. A suspect's `cleared_nearby` is scoped to that suspect's entries;
someone who is a candidate in their own right is never shown as cleared (first version showed the finance manager as
"cleared" around the AP specialist).

**Status:** `candidate` = ≥ 2 signals and (benefit or bypass), or 1 strong owned signal (≥ 1.5) plus benefit →
worth PBC documents (Prompt 4). Everything else above 0.15 = `lead`.

**Practice (not yet calibrated):** 12 candidates, 13 leads, 2 cleared, 0.2 s. Top: Mei P. Hartson (re-keyed invoices +
quick-paid declared supplier), Kofi D. Mercombe (over-limit self-approved wire, self-approvals, wires to staff),
the two GL accountants (self-approvals, approvals outside delegation), then credit-note and expense-splitting cases.
Cleared: AP supervisor (approved 106 flagged entries within 10,000) and a department manager.
Open for Prompt 6: practice has 6 fraudsters, so 12 candidates is too many; the GL team's self-approval may be
policy (period-end delegation), and the CEO/CFO expense self-approvals may be allowed exceptions.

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
