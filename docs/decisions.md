# Decisions

Newest first. Calibration results on practice go here too (Prompt 6).

## 2026-11-29 — Max-budget run (70 units, gate relaxed to 1 signal for practice only)

Rounds 3-5 spent the remaining 50 units on 20+ people (515 documents, 24 cases). No new person reached the evidence
bar. Mei P. Hartson flipped to "knowing" on a re-keyed invoice (suffix R, duplicate check clear) that the documents
show was VOIDED (GJ-2025-0017141, "void duplicate") before payment; only the original was paid. New general rule:
a duplicate/altered document later voided/reversed/cancelled is a corrected error, not concealment -> Mei unclear.
Final: knowing = Clara only (accused, correct). Accusations on this token: 2 (1 correct, 1 wrong = Cyrus).
Gemini this run: 223 calls, ~84k tokens, ~$0.027. Lesson: more units on the same ledger-driven suspects did not find
the other 5 culprits; their schemes are not reached by the current leads (see entity-first gap).

## 2026-11-29 — Fresh token rerun from zero (fingerprint 059f46a8): real metrics and 4 fixes

All local caches wiped (documents, facts, Gemini cache, triage, audit, cases, drafts). Pipeline: free downloads ->
24 rules (339 hits) -> 12 candidates + 13 leads -> Gemini triage -> PBC round 1 (15 units, 7 people) -> round 2
(5 units) -> stop (round 2 changed no verdict) -> judge (tier 0) -> 2 practice accusations.
Server: 20 units; Clara N. Merwell CORRECT (5 of 25 cited entries matched); Cyrus C. Halworth WRONG ("not
established ... or none of the entries you cited is part of what they did"). Found 1 of 6, wrong 1.
Gemini: 76 calls (26 cached), ~46k tokens, ~$0.017; verdicts by rules (tier 0), reasoning by template.
Fixes (all general):
1. Units metered per token (api_calls.token_fp = sha256 prefix): the old token's 40 units were counted against the new
   one and would have refused 30 units of real budget.
2. Genuine payee: a payment to the party's own master-data account clears a control bypass on that entry
   (Mei P. Hartson, AP specialist, overrode a duplicate flag; money went to the real supplier) -> unclear, not knowing.
3. Planner stops buying for decided cases (proven or cleared): round 2 dropped from 9 to 5 units.
4. Surname-only payee is no longer "benefit" (Cyrus's only personal link was a machine operator with his surname),
   and accusations cite only entries the person prepared/approved or their documented scheme links to (Cyrus's draft
   had cited 10 entries prepared by Clara, because a rule hit groups entries by payee).
The "known 6" calibration list from the old token was wrong about Cyrus: never calibrate on unverified lists.
After the fixes the engine accuses only Clara. Callum (redirected Yarview account) is not reached on this run: the
Yarview documents were never planned (entity-first lead still missing). 50 units of the 70 cap unused.

## 2026-11-28 — Extraction audit: catching layouts the code parser misreads

Code reads HTML/CSV (0 tokens, exact copies); a layout it does not know fails silently. Two safeguards
(llm/extract_audit.py, config llm.extract_audit):
1. Coverage (free): share of each document's visible text captured in fields/tables. Letterhead is excluded:
   text (ids/numbers masked) seen in >= 3 document TYPES. A broken layout repeats only within one type, so it is
   never mistaken for letterhead. Practice: median 0.91; the old "Accepted by ....:" bug would score 0.48.
2. Spot check (tier 1, gemini-3.5-flash-lite): ONE document per type (the lowest-coverage one) re-read and compared:
   values the code missed (only if they sit in the document's real uncaptured text), label conflicts (same label,
   different value), whole tables missed. Agreement < 0.8 -> every document of that type gets a model fill.
   Fill adds only labels code lacks, values copied from the document text; code values always win; filled fields
   are marked (model_filled). A clean spot check on a type's worst document clears the whole type.
Found and fixed in the code parser (all general layouts):
- "Amount debited": headline value shown BEFORE its caption -> code had paired the wrong value (PAYREF-...).
  Regression from the dotted-leader fix earlier today; now <big> pairs with an open label first, else a caption after.
- "<span class=lb>Registration number</span> REG-...": value as plain text after the label (code took a "01" badge).
- "Employee number 416896", "· Pay date 2025-07-25": label + number/date in one text node.
- "Label <b>value</b>" inline; table headings ("Shareholders") kept on the table.
Diff against all held documents: 2 wrong values corrected, 3 fields gained, 0 lost.
Cost of a fresh audit on practice: 49 tier-1 calls, ~17.5k in / ~22.7k out tokens, ~$0.011; re-runs are cached (0).
Remaining model fills: contract files' counterparty (address-block layout, labels vary: Company/Counterparty/Partner).
Verdicts unchanged: knowing = Cyrus, Clara, Callum; 0 of 6 confirmed innocents accused. 92 tests pass.

## 2026-11-28 — Pre-PBC triage (SQL + Gemini) and entity-first document signals

Triage (llm/triage.py, config llm.triage): Gemini tier 2 (gemini-3.5-flash) reads only the SQL signal summary of
each document-eligible suspect and votes worth_documents + priority 0-10 + entries_to_check. combined =
0.6*SQL + 0.4*model; veto only if model says not worth it, priority < 2.5 and SQL < 0.8. The model can never add a
person or entry. Practice: 7 suspects, 7 calls, ~7.5k in / ~2k out tokens, ~$0.007. From-scratch plan 15 -> 14
units, same deciding entries for the culprits, no vetoes. The model alone does NOT separate innocents before
documents (Kofi, an innocent, got 10/10): it is a re-ranker, documents still decide.
Bug fixed: the model mixed 0-1 and 1-5 scales for priority -> schema is now an integer 0..10.

Entity-first, free half (evidence.party_control_findings, dataset-wide over all held documents):
- redirected_payee: person changed a party's bank/remittance account to an account whose holder is not that party
  (strong if the same person also ordered from / confirmed receipt for that party).
- purchase_sod: same person requested and confirmed receipt for one party (medium; never accuses alone).
- Each distinct document-signal kind counts as one independent signal next to the ledger ones.
- Look-alike check scoped: an explained payroll signal no longer clears an independent document scheme.
Practice result (rules only, 0 units): knowing = Cyrus, Clara, Callum (3 of 6 known culprits; was 2). None of
the 6 server-confirmed innocents is knowing. Lena T. Winley (requested + accepted services) gets only
purchase_sod and stays un-accused: the look-alike the rule is built to separate.
Still missed: Nora S. Keston, Emil K. Merwood, Lucas K. Fairmore. No free record or ledger field points at the
entity they used (the ledger has no payee bank account; disclosures list only declared interests), so finding
them needs documents per supplier/employee record with no precise lead yet. 30 practice units remain (cap 70).

## 2026-11-28 — Why 4 of the 6 practice culprits are invisible (calibration on the known 6)

Calibration target (old-token server list, used for analysis only): Clara N. Merwell, Cyrus C. Halworth (caught),
Callum E. Northwood, Nora S. Keston, Emil K. Merwood (department managers), Lucas K. Fairmore (HR business partner).
- The four have no distinctive ledger pattern: managers appear only on expense claims; the HR partner on no entry.
- Their rights (access_rights register) are document-only actions: managers "accept goods and services",
  "request supplier onboarding", "file supplier bank notice"; HR "create employee record", "change payroll status".
  The ledger never records who ordered, accepted, onboarded or created: only documents do.
- Fixed (free): extractor lost "Label ....:" + unclassed value layouts (goods receipts 3 -> 18 fields; 6 doc types
  gained fields). New medium finding: requester also accepted the goods (no independent receipt).
- Structural gap: suspects and documents are driven only by ledger signals on named people, so people who act
  only in documents are never planned. Needs an entity-first path (proposal in the session; needs units).

## 2026-11-28 — Hard-coding audit of the rules

- Verdict code: "paid after leaving" is now recognised by rule id (LEAVING_RULES), not by English words in the
  explanation; an override/exception field whose value is negated ("No exceptions", "Not applicable") is no
  longer an override finding (precision).
- Extractor labels: practice ID formats (p-#####, ACCT-, REG-, supplier-) replaced by generic ID shapes (IBAN,
  coded and bare account numbers); money parsing reads US and European formats. No verdict depends on these.
- Remaining dataset-dependent inputs are all in config.yaml and documented: memo_patterns (English defaults),
  markers, thresholds, profile overrides. Rule SQL contains no source names, accounts or columns.
- Re-score unchanged: knowing = Clara N. Merwell (server: correct), Cyrus C. Halworth (unverified); 83 tests pass.

## 2026-11-28 — Look-alike clearing, generic labels, PBC sizing

- New finding kind `explained`: an HR-action table row that undoes a leaving (withdrawn/rescinded resignation, rehire,
  reinstatement) clears a pay-after-final-pay signal for everyone on those entries.
- Last hard-coded labels in evidence.py ("Person ID", "Employee", "Name", "leave date") replaced by meaning patterns.
- Tested and rejected (would lower precision or catch no one): approver-side splitting, repeated identical claim
  amounts (only flags a server-confirmed innocent), 2 entries per candidate (loses the confirmed culprit).
- Result, rules only, 0 tokens: accuse Clara N. Merwell (server: correct) + Cyrus C. Halworth (unverified);
  0 of the 6 server-confirmed innocents; PBC from scratch 16 units (was 40).
- Recall limit: the other culprits show no distinctive ledger pattern our generic rules can see; their evidence sits
  in documents for entries we do not plan. Not forced: no rule was tuned to names.

## 2026-11-28 — Generic verdict fixes + PBC gate (re-scored, rules only, no new units)

Fixes (general control principles, no names/accounts/columns):
1. Own reimbursement is not benefit: on entries the ledger pays TO the person as an employee (their employee number
   on the entry: payroll, expense claims), their own name/account/address is the expected payee.
2. Documented delegation: override / self-approval findings dated inside a delegation-register row naming the person
   as delegate are authority, not a bypass.
3. Related-party payee: a payee sharing the person's surname counts as benefit when that payee should not be paid
   (shell / not-in-master / duplicate signal) on an entry the person handled.
4. A "had not left" record clears only the leaver, never the approver of the pay.
5. Accuracy rule (a) enforced strictly: knowing needs >= 2 independent data signals.
6. PBC gate pbc.min_signals = 2: people who can never be accused get no documents.
Tried and dropped: approver-side splitting rule (caught no one new, added noise).

Re-score against our own server answers (7 accusations on the fresh token): knowing >= 0.8 = Clara N. Merwell
(server: correct) and Cyrus C. Halworth (not yet asked). All 6 server-confirmed wrong accusations are no longer made.
Simulated from scratch: round 1 alone = 15 units gives the same two accusations (was 40).

## 2026-11-28 — Real metrics, fresh practice token, rules only (own calls only)

New team token (server: 0 units, 0 accusations before the run). All local state wiped (call logs, documents,
files, facts, model cache, cases, drafts). Rules only: 0 model calls (13 scanned documents left unread).
Run: 399 s. Calls: 2 free downloads, 40 PBC (40 units; server agrees: 40 units, 40 unique IDs), 304 document
downloads, 2 usage, 7 accuse. Verdicts: 8 knowing, 7 above the 0.8 draft threshold, all 7 sent.

| Accused | Conf. | Server |
|---|---|---|
| Clara N. Merwell | 0.95 | correct, 5/25 entries matched |
| Kofi D. Mercombe | 0.90 | wrong |
| Robert E. Langman | 0.90 | wrong |
| Kenji D. Oakley | 0.90 | wrong |
| Mateo Y. Thornley | 0.80 | wrong |
| Leslie K. Dunman | 0.80 | wrong |
| Mateo D. Garwick | 0.80 | wrong |

Precision 1/7 = 14.3 %, recall 1/6 = 16.7 % (server: found 1 of 6), F1 0.15, wrong 6. No confidence threshold
gives zero wrong except > 0.95 (only Clara). Conclusion: the current knowing rules must not be used on final as is.

## 2026-11-28 — Fresh no-cache rules-only rerun (practice)

Cleared every cache (documents, files, raw downloads, facts, model cache), re-downloaded, re-requested 40 IDs
(+40 units, user's explicit request; practice cap raised to 80), rules-only judging and drafts.
Calls: 40 PBC (40 units), 304 document downloads, 2 free downloads, 2 usage, 7 accuse (all 409: every culprit
already found by the team; nothing recorded), 2 accuse list. Gemini only for 13 scanned documents (14.7k tokens, $0.003).
Result: 9 knowing (new: Aisha V. Blackwick), precision 1/9 = 11.1 %, recall 1/6 = 16.7 %, F1 0.13; screening
recall 3/6. Same conclusion as the first calibration: the rules over-trust own-expense benefit and miss
payroll / HR / manager schemes.

## 2026-11-28 — Practice ground truth and rules-only metrics (first real calibration)

Ground truth (team's practice accusations, GET /api/practice/accuse; server: found 6/6): culprits are
Lucas K. Fairmore (HR business partner), Cyrus C. Halworth (GL accountant), Callum E. Northwood (department manager),
Nora S. Keston (department manager), Emil K. Merwood (department manager), Clara N. Merwell (GL accountant).
Teammates' wrong accusations: Kofi D. Mercombe, Leslie K. Dunman.

PaperTrail rules-only (tier 0, fresh run, 18 s, 0 tokens, 0 new units): 8 "knowing".
TP 1 (Clara N. Merwell, accusation sent: correct, 5/25 entries matched), FP 7, FN 5.
**Precision 12.5 %, recall 16.7 %, F1 0.14.** Screening recall (culprit among suspects): 3/6; candidates: 2/6.
After the 1st accusation the server answered 409 "every culprit found": the other 7 drafts could not be sent.

Lessons (to fix generically, not by name):
- FP pattern: people paid their own expenses (self-approved small claims, claims just under a limit, own bank
  account) were treated as benefit -> 5 of 7 FPs. Receiving your own reimbursement is not knowing benefit.
- Kofi D.: overrides were covered by a documented delegation e-mail; "a delegation never excuses self-approval"
  over-weighted. Mei P.: re-keyed duplicates were noise (honest errors) in this case.
- FN Cyrus C.: rules said "bypass without benefit"; the payee shared his surname (Quinn D. Halworth): medium
  surname benefit + self-approval should reach knowing.
- FN Callum E.: cleared by the "no leave date" contradiction; the approver of pay after a *final* payslip is the
  culprit; that contradiction must not clear the approver.
- FN Lucas K., Nora S., Emil K.: no screening rule fires (HR / department managers). Blind spot: payroll and master
  data schemes (ghost employees, pay changes approved by managers). Emil K. was even listed as cleared.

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

## 2026-11-29: final run, judge speed-up, document rules

- Final: 424 PBC units (round 1 133, party sweep 200, round 2 91), 3,936 documents (3,735 read by code, 201 by
  Flash-Lite). LLM ≈ $0.53. Units cap raised to 500 at the user's request.
- Judge speed: `PersonIndex.people_in` built a regex per staff name per call (3.6M compiles); now a substring test on
  normalised text plus a per-text cache. Same matches; 3 suspects 470 s -> 1.3 s, full final judge 33 min -> ~25 s.
- PBC batching kept at 1: the PBC response does not say which entry each document belongs to, so batching would tie
  every document to every entry in the batch (breaks traceability) and hits the 50-docs-per-response limit.
- Own account rule: an account a document shows is held by the employee themself is `own_account` (weak), never a
  benefit. Cleared practice false positives (Robert E. Langman, Mateo D. Garwick, Clara Y. Whitson).
- New document rules (evidence.document_rule_findings, judge.py): `overclaim` (claim line above the receipt total),
  `overclaim_confirmed` (claimant queried about the difference, replied "as submitted"), `approval_as_other`,
  `shared_remittance`, `payroll_bank_by_other` (lead only; cleared when the employee's correspondence says they asked).
  Declared interests in `_disclosures` turn `owns_party` / `paid_to_insider` into `declared` (weak).
  Practice unchanged (Clara N. Merwell, Mateo Y. Thornley). Final: 0 hits for approval_as_other / shared_remittance.
- Final verdicts (rules + Gemini): knowing 0.98 Emil T. Fairwood (duplicate invoices, overrides, payment re-routed to
  ACCT-269441400190), Quinn F. Halbrook and Ganthel the Destroyer (over-claimed expenses, confirmed after query).
  Drafts made; none sent (human sign-off only).
- 2026-11-29 (later): from the team's rules_ext.py, added `unearned_payout` (incentive paid although booked revenue minus
  invoices credited after the period is below target) and `self_release` (the sales rep released the billing hold on
  their own order by override = billed before shipment). Knowing only with both; unearned alone is a lead (genuine
  returns also credit invoices), self_release alone is a lead (Laura S. Fairley, Vera M. Aldley met target).
  Final: Chloe A. Marlstead, Sofia M. Thornton, Tomas L. Fairstead knowing 0.98 (clawback recorded later does not clear).
  Not ported: OWN1 (= our owns_party), DIV1/DIV2 (= genuine_payee / redirected_payee / paid_to_insider), doctext.py
  (our parser already reads the dotted-leader label/value layout), run_case.py round-2 payslip requests (costs units;
  only option left to resolve the payroll-administrator leads). Practice unchanged.

## 2026-11-29: the team's rule engine merged (UtkarshMidha/PaperTrail @ ab381ac)
- Vendored unchanged in `backend/papertrail/teamrules/vendor/` (rules.py, actions.py, links.py, doctext.py, RULES.md).
  `teamrules/service.py` builds the folder layout they read from our cache and stores rules.py's verdicts in
  `app.team_findings`; "Read documents and judge" runs it first (0 units, 0 tokens, ~5-12 s). Every case shows it as a
  "Second opinion" (agrees / differs); it is never counted as a new data signal (same documents).
  Not vendored: screens.py / followups.py (team's ClickHouse Cloud); reproduced in DuckDB as `scheme_sweep_plan`
  (S1 duplicate suppliers, S3 single-preparer wire payees, S4 in-year pay outliers, S12 count gains, S15 capitalisation).
- Ported into our judge (generic, tested in tests/test_scheme_rules.py): CAP1 `capitalised_for_bonus` (+ override
  approvals recorded by the person, vouchers citing a capital request excluded, `capex_admitted` reply), K1 split into
  `count_raised_own_figures` / `stock_bonus_depends` / `count_support_missing`, PAY1-3 `ghost_paid_to_creator` /
  `record_created_no_hire`, WIR5 `payee_into_own_account`, A1 AP-clerk trap (duplicate-check overrides with every
  payment to the genuine supplier = not knowing).
- Final: 71 + 3 units (scheme sweep + creators' payslips), 498 / 500 spent. 14 knowing at 0.98:
  Fairwood, Halbrook, Ganthel, Marlstead, Thornton, Fairstead (before) + Odile S. Blackby and Zara H. Elmson (CAP1),
  Nora K. Everwell (owns payee, approval as another), Cyrus D. Garworth, Jude L. Whitley, Zara A. Radman (ghost
  payroll), Tara S. Stanbrook, Ivan V. Blackford (stock counts). Team engine agrees on 13; differs on Fairwood (it has
  AMBER only: diverted payment, household not checked). Yuki R. Pemmore: AP-clerk trap, draft superseded.

## 2026-11-29 (late morning): the final rule set decides; live run logs; dashboard fixes
- `papertrail_final_rules` (F1-F13 free rules, document rules, section 7 gate) is vendored unchanged in
  `backend/papertrail/finalrules/vendor/` and run as a DRY RUN only (`finalrules/service.py`). Documents it asks for are
  requested by our PBC client (budget cap, idempotency, never twice, api_calls). Scans with no text layer are passed to it
  as our tier-1 reading. Results go to `app.ruleset_findings` / `app.ruleset_ready`.
- Verdict: when the rule set has run, ITS gate decides (money-trail rule on the person + own act, no innocent explanation
  on the same entries). Our judge's "knowing" without the gate becomes "unclear" (clerk trap: Fairwood, Pemmore; genuine
  returns: Fairstead). No Gemini judge or reasoning tokens; drafts use the rule set's entries, documents and findings.
- Pipeline: Load, Screen, Rank, Request documents (final rule set, round 1 + round 2), Team rule engine (second opinion),
  Apply the gate, Draft. Every step and the whole run are backend jobs with a live log (`jobs.py`, `web/jobs.py`).
- New token installed 29 Nov: documents are tied to the token, the earlier token's work is archived in
  `data/archive-059f46a8/`. Final under the new token: round 1 = 103 units (995 documents).
- All rules in one list: `docs/rules-all.md` (102).
