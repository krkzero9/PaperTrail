# Data profile – dataset `practice`

Source: free downloads from `/api/practice/downloads/{ledger,records}` (0 metered units).
Profiled 2026-11-28 with ad-hoc DuckDB queries. All numbers below are from the practice data.
**Everything flagged here is a lead, not a verdict.**

---

## 1. Ledger (`ledger.csv.gz` → `ledger.csv`)

- **107,930 lines**, **45,165 entries** (journal entries), one company: *Anron Manufacturing, Inc.* (code `AM10`).
- **Posting dates 2025-01-01 → 2026-01-30**, format **`MM/DD/YYYY`** (US). Do not assume DD/MM: `01/13/2025` exists.
- Every entry balances (sum debit = sum credit), status is always `posted`.
- No postings on Saturday/Sunday.

| Column | Type | Role | Notes |
|---|---|---|---|
| Entry number | string `GJ-2025-0000123` | **entry_id = PBC transaction ID** | 1–18 lines per entry (mostly 2) |
| Line | int | line no. | |
| Line ID / Parent line ID | string `JEL-…` | line key | Parent always = Line ID in practice |
| Posting date | date (MM/DD/YYYY) | **date** | |
| Source | enum (11) | sub-ledger / process | Sales, Payroll, Accounts Payable, Cash Disbursements, Cash Receipts, Inventory, Expense Claims, General, Bank, Treasury, Property |
| Document number | string | source document ref | invoice no., `PAYREF-…`, `BANK-YYYY-MM`, or "Not applicable - internal journal" |
| Memo | free text | **description, and it carries hidden keys** | supplier/customer name, invoice no., `employee <Employee no>`, `SR <Employee no>` (sales rep), `Reversal of GJ-…` |
| Account | string `Source account CASH 001 Cash` | **account** | 40 accounts; code is inside the text |
| Debit / Credit | decimal, one of them empty | **amount** | |
| Preparer / Preparer ID | name / `p-00159` | **preparer_id** | `SYSTEM` (no ID) for 67,569 automated lines |
| Approver / Approver ID | name / `p-00236` | **approver_id** | empty on 76k lines; 22 distinct approvers |
| Status, Company, Company code | constant | – | |

**Counterparty** is not its own column: it's parsed from the Memo (`<Supplier> inv <no>`, `AP pymt - <Supplier> inv <no>`, `Deposit - <Customer>`, `Wire payment - <payee> …`).

### Who does what (by Source)

| Source | Entries | Preparer | Approver |
|---|---|---|---|
| Sales | 7,468 | SYSTEM; 92 manual invoices + 111 credit notes by AR specialists | credit notes: sales mgr / sales dir / CEO |
| Payroll | 4,242 | SYSTEM | none |
| Accounts Payable | 7,336 | 2 AP specialists (Aisha V. Blackwick, Mei P. Hartson) | AP supervisor / finance mgr / controller / CFO (4,208 have none) |
| Cash Disbursements | 7,330 | same 2 AP specialists | Treasury manager (all) |
| Cash Receipts | 7,069 | SYSTEM | none |
| Inventory | 6,492 | SYSTEM; 24 stock-count adjustments by GL | finance mgr |
| Expense Claims | 2,069 | the claimant | claimant's manager (363 not their manager) |
| General | 2,200 | 2 GL accountants + finance manager | finance mgr / controller / CFO / GL (self) |
| Bank, Treasury, Property | 959 | SYSTEM / GL | finance mgr / controller / CFO |

All 312 person IDs in the ledger exist in the staff directory, and names match IDs exactly.

---

## 2. Records zip (89 files, listed in `index.csv`)

**Format quirk (applies to every CSV):** a metadata preamble (`Record,…` / `Source,…` / `Number,…` / sometimes `Filter`, `Page`, `Further pages`) then a **blank line**, then the real header. Loader rule: header = first line after the first blank line. `Further pages,no` means the list is complete.

| File | Content | Join key to ledger |
|---|---|---|
| `company/staff-directory.csv` (350) | Person ID, Employee no, Name, Title, Department, Site, Manager | `Person ID` = Preparer/Approver ID; `Employee no` = `employee N` / `SR N` in Memo; `Manager` → approver check |
| `company/supplier-list.csv` (254) | Supplier ID, Name, Category, City | supplier **name** in Memo (no ID in ledger) |
| `company/customer-list.csv` (670) | Customer ID, Name, City | customer name in Memo |
| `company/authority-matrix.csv` (= `authority_matrix/all.csv`) | Role code, Title, Approval limit, Scope | staff `Title` → limit |
| `company/access-rights.csv` (= `access_rights/all.csv`) | Role, Title, system Right | staff `Title` → what they can do |
| `delegations/all.csv` (48) | From, To, Valid from/to, Scope | `To` person ID + posting date → approval allowed? |
| `disclosures/all.csv` (20) | Filed on, Employee (ID), Supplier (ID), Nature | supplier name in Memo; employee ID |
| `opening_items/all.csv` (1,254) | open AR/AP at 1 Jan, `Settled by` entry | `Settled by` = Entry number |
| `tax_filings/all.csv` | tax payments | `Journal entry` = Entry number |
| `rent_schedule/*.csv`, `lease_agreement/*` | leases LS-01…04R, monthly rent | `Journal entry` = Entry number |
| `loan_agreement/*`, `loan_statement/*`, `covenant_certificate/*` | TL-01, RCF-01, covenants | `Journal entry` = Entry number |
| `insurance_policy/*` | 3 policies, premium schedule | `Journal entry` |
| `property_purchase_file/PT-01`, `property_title/*` | warehouse purchase SITE-07 | settlement journal `GJ-2025-0007992` |
| `board_resolution/*`, `capital_event/CE-2025-01` | warehouse purchase, 900k dividend | declared/paid journals |
| `meeting_minutes/*` (16) | agenda-only minutes | none (context) |
| `trial_balance/*.csv` (14) | monthly + annual TB | account code |
| `chart_of_accounts/all.csv` (44) | Account code, Name | account code |
| `item_master/list.csv` (705) | items, standard cost | Inventory memos |
| `share_register/all.csv` | 2 holdings | none |
| `company/organisation-manual.pdf` | org chart levels 1–3, sites, headcount 317 | names / titles |
| `policy/POL-*.html` = `company/policy-*.pdf` | 5 policies (see §3) | – |

**Not in the free records:** bank account numbers, home addresses and phone numbers for staff or suppliers, hire/termination dates, supplier creation dates/creator. Those can only come from PBC documents, so "shared bank account" style tests **can't run on free data here**. Note also: staff directory has 350 people vs headcount 317 in the org manual (leavers are still listed).

---

## 3. Policies that matter for fraud tests

| Policy | Rule | Test it enables |
|---|---|---|
| **Authority matrix** | limits per role: CEO/CFO unlimited; COO, controller, treasury, proc dir, sales dir 250k; finance mgr, payroll mgr 50k; sales mgr 25k; AP sup, dept mgr 10k; buyer, stores sup 5k; GL, AP, AR, payroll admin, HR, staff **0** | approval above limit; approval by a 0-limit role |
| **POL-DOA** | journals approved in workflow; outside it only under written delegation; at period end controller delegates to the ledger team | GL/finance-mgr approvals outside a delegation window; self-approval |
| **POL-EXP** | second approval from **USD 500**; receipt from USD 60; reimbursed to employee's registered account | claims split just under 500 / 60; approver not the claimant's manager |
| **POL-PAY** | supplier bank changes need written notice entered by supplier maintenance; **payment runs Tue & Thu**; payroll bank changes need signed employee form; duplicate-check override by AP **with reason** | off-cycle payments; re-keyed duplicate invoices; bank-change docs (PBC) |
| **POL-PROC** | PO required; 3-way match for goods; new supplier requested by business, set up by supplier maintenance; **declare interests before** a related supplier is taken on | late disclosures; payees not in supplier master |
| **POL-REV** | revenue on shipment; bill-and-hold only with signed agreement; billing/sales may lift a hold (logged) | invoices without shipment; manual invoices; large credit notes |
| **Access rights** | AP specialists can *edit payment bank details*, *override duplicate check* **and** *release payment runs*; payroll admin can *create employee record*, *edit payroll bank details* **and** *run payroll*; GL/finance mgr can *set journal approval outside workflow* | built-in segregation-of-duties conflicts: who *could* do it |

---

## 4. Candidate red-flag tests (15) – with what they hit on practice

Counts are entries unless stated. "Leads" = names that stand out; not conclusions.

| # | Test | Fraud it targets | SQL idea | Practice result | Likely innocent explanations |
|---|---|---|---|---|---|
| 1 | **Re-keyed duplicate invoice** | duplicate payment / skim via duplicate-check override | AP memo invoice no. ends in `R`, `/2`, `-A` and a base invoice with same supplier + same amount exists | **23 pairs; 22 entered by Mei P. Hartson**, 1 voided | genuine re-issue after a credit note; data-entry correction later voided |
| 2 | **Payroll after final pay** | ghost employee / leaver kept on payroll | per `employee N`: payroll entries dated after the "final pay" entry (excluding `severance`, second `final pay`) | **4 employees** paid 3–6 months after final pay (empno 158341, 700018, 942837, 166947; ≈ 76k) | final pay split over two runs; severance; rehire |
| 3 | **Approval by a 0-limit role / outside delegation** | journal bypassing control | approver's title limit = 0 or no delegation covering posting date | GL accountants approved 146 General entries (141 inside period-end windows, **5 outside – Clara N. Merwell**); finance mgr 170 outside standing delegation | delegation register incomplete; overlapping delegations |
| 4 | **Self-approval (preparer = approver)** | no second pair of eyes | `prep_id = appr_id` | **252 General** (Kofi D. Mercombe 106, Clara N. Merwell 78, Cyrus C. Halworth 68), 3 expense claims (CEO, CFO) | period-end delegation lets ledger team approve; system default |
| 5 | **Approval above limit** | override of authority matrix | entry amount > approver limit | finance mgr self-approved a 100,964 wire (limit 50k); treasury mgr 30 disbursements > 250k | payment run approval vs invoice approval (limit applies to invoice) |
| 6 | **Manual wire to payee not in supplier master** | fictitious vendor / disguised payment | `Wire payment - <payee>` where payee ∉ supplier/customer list | **~140 payees**; most prepared by Kofi D. Mercombe, several self-approved (Ostside Realty, Lormont Planning, Cambar Agency) | landlords, tax authorities, advisors legitimately paid outside AP (very noisy) |
| 7 | **Payment to an employee or relative by wire** | self-dealing | payee text contains a staff full name; surname of payee = surname of preparer/approver | **"Quinn D. Halworth relocation allowance" 27,352 prepared by Cyrus C. Halworth**; 2 other relocation allowances | genuine relocation; common surnames (surname-only matches are noisy) |
| 8 | **Payments to disclosed related-party firms** | conflict of interest | payee matches a firm named in disclosures (`Nevley Agency`, `Campoint Planning`) or disclosed supplier | Nevley Agency 159k + Campoint Planning 97k, wires prepared by Kofi D. Mercombe; 12 disclosed suppliers paid via AP | disclosure filed and approved, arm's length |
| 9 | **Late disclosure** | hiding an interest until after trading started | disclosure `Filed on` > first ledger entry with that supplier | Ternport (filed Jul, trading from Jan), Dellport Staffing (Oct vs Jan), Jundale (Apr vs Jan) | relationship started after onboarding (marriage, investment) |
| 10 | **Expense claims just under the 500 second-approval threshold** | splitting claims | claimant with many claims in 450–499.99 | **Leslie K. Dunman: 73 of 103 claims** in 450–499.99 (next highest 19) | travel-heavy role with a fixed per-diem |
| 11 | **Expense approver ≠ claimant's manager** | collusion / approval shopping | `appr_id <> staff.manager` of claimant | 363 claims | acting manager, delegation, matrix org |
| 12 | **AP invoice splitting below approval limits** | avoid supervisor/finance approval | same supplier, same preparer, several invoices just under 5k/10k within N days | 9–10k band: Aisha 97, Mei 77 (needs per-supplier window to separate signal) | many normal invoices in that range |
| 13 | **Credit notes: size vs approver, and preparer** | revenue reversal / kickback to customer | credit note amount vs approver limit; credit notes per AR clerk/customer | 111 credit notes; one 335,786 approved by CEO; 18 > 25k approved by sales director | genuine returns / pricing disputes |
| 14 | **Manual sales invoice without shipment / approval** | fake revenue, bill-and-hold abuse | AR-prepared Sales entries with no approver; invoice no. not in any COGS-relief memo | 92 manual invoices (Laura E. Winwood 65, Dev K. Mercombe 27); 7 without shipment | services billed without shipment; system invoices also lack shipments (882) so weak alone |
| 15 | **Off-cycle / period-end manual journals and reversals** | earnings management, hiding entries | disbursement not on Tue/Thu; General entries in last 3 days of month; `Reversal of GJ-…` whose original is in the previous period | **0 off-cycle payments**, 0 weekend postings; reversals look like routine accrual reversals | normal close process |

**Tests from the brief that don't fit this data (no free fields):** supplier/employee shared bank account, address or phone; supplier created shortly before by the same person; payments after termination by date (no termination date field; test 2 uses the payroll "final pay" memo instead). These move to the **document stage**: documents from PBC (bank-change notices, invoices, payroll forms) are where bank accounts and signatures will show up.

### Early leads (for planning PBC requests later, not accusations)

- **Mei P. Hartson** (AP specialist): re-keyed duplicate invoices (#1). Has rights to override duplicates *and* edit bank details *and* release payments.
- **Kofi D. Mercombe** (finance manager): self-approved wires to non-master payees (#4, #6), over-limit self-approval (#5), approvals outside delegation (#3), wires to related-party firms (#8).
- **Cyrus C. Halworth** (GL accountant): wire to a same-surname employee (#7), self-approvals (#4).
- **Leslie K. Dunman** (account executive): claim splitting (#10).
- **Payroll leavers** (#2): the benefit goes to whoever controls the payee bank account. The suspect is someone with payroll rights (HR/payroll admin), and only payroll documents can identify them.
- People to clear: the 2 AP specialists' approvers, treasury manager (approves every payment run), sales managers approving small credit notes.

---

## 5. What this means for a generic engine (final dataset)

- Detect the CSV preamble (header after first blank line), don't hard-code skip counts.
- Detect date format from values (a day > 12 tells MM/DD vs DD/MM).
- Parse keys out of Memo with configurable patterns (`employee N`, `SR N`, `inv X`, `Reversal of <entry_id>`, `- <counterparty>`).
- Map staff `Title` → authority-matrix limit and access rights by title, not by role code.
- Join suppliers/customers by **name** (no IDs in ledger); normalise case/whitespace.
- `SYSTEM` preparers have no ID: never accuse "SYSTEM", attribute to whoever has the access right.
