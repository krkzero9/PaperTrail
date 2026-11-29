# PaperTrail rule catalog — company-agnostic, deterministic

Every rule is written in terms of **document fields, roles, policies and relationships**, never names, IDs or amounts
of a particular company. Every threshold is read from the company's own records or data at run time
(`scripts/params.py`), so the same rules run unchanged on a company of a different size:

| Parameter | Where it comes from |
|---|---|
| Expense second-approval line, receipt-required line | expenses policy (`policy/POL-EXP`) |
| Payment-run weekdays | payments policy (`policy/POL-PAY`) |
| Approval limits per title, "own function" scope | authority matrix |
| Who may approve when (period-end close, absence) | delegations register |
| Goods auto-approval line | observed: the largest goods invoice approved by nobody, rounded up |
| Capitalisation rules (capital request, asset number, services expensed) | capital expenditure policy (`POL-CAP`) |
| Count tolerance, recount, amendments, third-party stock | stock counts policy (`POL-STK`) |
| Fiscal year end, control accounts (AP, cash, wages, revenue, AR, inventory) | inferred from the ledger (amount-weighted) |
| Pay outlier line | default 1.3× the title median; check `S4b` that it sits in the natural gap of the distribution |

**Levels:** **RED** = accusation-grade fact about one person · **AMBER** = lead (request the one entry that settles it)
· **GREEN** = known innocent look-alike or trap (clears that person for that pattern).

## Validation on practice (known answers)

| Check | Result |
|---|---|
| Practice culprits | **6 of 6 found by the team**; Cortea closed the case (`CASE_CLOSED`). Team record: 6 correct, 2 wrong (early pattern-only) |
| First-pass request plan (`screens.py` → `plan.csv`) reaches each confirmed culprit | **6 / 6**, for **46 units**, with no company-specific value in the code |
| `rules.py` RED output | exactly the **6** confirmed culprits, **nobody else**, also after ~1,300 extra entries were fetched to try to break it |
| Teammate accusations on patterns only | 2, both wrong → GREEN rules W3, E3 |
| Hypotheses tested and **rejected** (kept as GREEN/look-alike) | related supplier with no transaction role (S6); "invoices that never shipped" (all were service orders, SA5); stock-count variances under the tolerance (K4) |
| 6th practice culprit | a GL accountant paid a no-address payee into **her own former payroll account** and approved it herself: rule **W5** (adopted from a teammate's rule bundle) |

---

## A. Cortea's documented patterns → our rules

From the challenge docs ("Other patterns"), plus the worked example. Standards in brackets are where an auditor finds
the same test (ISA = International Standards on Auditing / ISA [DE]; IDW PS = German auditing standards; GoBD = German
principles for electronic books; ISO 27001 = access control).

| Pattern (Cortea) | Free screen | Request | RED when | Look-alike / trap | Standard |
|---|---|---|---|---|---|
| Supplier that belongs to an employee (worked example) | S8, S1b | one fast-paid small goods invoice | S3 + A3 | declared interest (S4); buyer signing for a real supplier | ISA 550, 240 |
| Invoice paid twice, sometimes to another account | S1 | the later (altered-number) invoice | S1, S2 | voided duplicate, refund, keying-error correction (A2); AP clerk (A1) | ISA 240 ¶A44 |
| Expense claim above the receipt / same receipt twice | S6, S6c | 2 claims per claimant (+ OCR) | E1, E6 | whole-amount allowances (E3); repaid (E4) | ISA 240, 500 |
| Supplier nobody can find / bank details of an employee | S3, S11b | one wire per payee, then the preparer's payslip | W1, W2, **W5** | real firm, address = registry (W3) | ISA 505, 550 |
| Someone on payroll who isn't there | S4, S5 | one payslip per outlier | P1, P2 | rehire, leave payout (P5); co-resident staff (P6) | ISA 240, 500 |
| Purchases split to stay under a limit | S14 | 1 invoice of the cluster | A7 | high-volume supplier with natural amounts near a limit | ISA 240 ¶A45 |
| Prices that drift up for one supplier | — (needs PO lines) | first and last PO of the item | A8 | contract price index, larger quantities | ISA 520 |
| Sales booked in the wrong period | S9a, S9 | 1 invoice per flagged rep | SA1, SA2 | service orders (no shipment, SA5); real returns | ISA 560, 240 ¶A30 |
| Stock or assets that quietly disappear | S12 (losses) | count sheet | K4 | variance inside tolerance, spread across counters | ISA 501 |
| Stock counted but isn't there | S12 (gains) | count sheet | K1, K2, K3 | correction with reason on file; third-party stock with confirmation | ISA 501 |
| Costs recorded as assets | S15 | 1 journal per flagged preparer | C1, C2 | equipment received not invoiced; transfers moved back (C3) | ISA 240, 540; IDW PS 330 |
| Sales that aren't real (round trip) | — | customer receipt + bank statement | SA3 | shared owner alone | ISA 550 |
| (any) approval without authority | S11b | the entry | AUTH1 | inside a delegation window | ISO 27001 A.5.3/A.5.15; GoBD (traceability) |

"In some of these nobody takes money: the books are made to look better, usually to reach a target" → for C, K and
SA rules the **benefit** is a bonus, a target or a covenant, and the **link** is the person's own act (prepared,
approved, amended, counted, released), not a household or bank link. See §9.

---

## 0. Where the facts live — one PBC unit returns the whole chain

| Request this entry | You get | Key fields |
|---|---|---|
| **supplier invoice** (never the payment) | PO, invoice, AP voucher, goods receipt, payment instruction, payee setup, account holder, vendor master, registry extract, contract, vendor bank-change history, approval record, correspondence, change log, bank statement | PO *Requested by, terms*; voucher *duplicate check / overridden by*; receipt *signed by, stores log*; payment *beneficiary account, keyed by*; payee *address as keyed, set up from*; holder *holder address*; vendor master *remittance account, registered address, onboarded on*; registry *owners, officers*; change log *onboarded by* |
| **payroll payslip** | payslip, payee setup, account holder, personnel file, bank-change history, timesheet, change log | *paid to account*; personnel *home, household, hire/leave, HR actions*; change log *record created by*; timesheet *hours* |
| **expense claim** | claim form, receipts (HTML / scanned PDF / JPG → `ocr.py`), reimbursement account + holder, personnel file, **full claims list** | claim lines *(merchant, date, claimed)*; receipt *receipt no., total* |
| **manual wire / journal** | journal voucher, wire instruction, payee setup, registry extract, approval record, correspondence, change log | voucher *reason, approval route, approval recorded by*; change log *"approved as p-…"* |
| **sales invoice** | sales order (release record), invoice, dispatch record, receipt advice, customer master, registry, contract, **rep's bonus plan + incentive statement** | *order type, billing release overridden by*; dispatch *shipped on*; contract *type, term*; incentive *target, booked, payout, credited after period, clawback* |
| **stock count adjustment** | count sheet, movements | *counted by*, book vs counted, (final) tallies / amendments |
| **capitalisation journal** | journal voucher (+ whatever support exists: capital request, asset record, invoices) | *reason, capital request ref, asset number, approved by* |

## 1. People / payroll

| ID | Level | Rule | Practice |
|---|---|---|---|
| P1 | RED | A record **created by an HR/payroll user with no HR hire action** is paid into an account whose holder is in **that creator's household / at the creator's home** | ✅ validated |
| P2 | RED | Such a record is paid into the **creator's own former payroll account** (creator's bank-change history) | ✅ validated |
| P3 | AMBER | Record created in-system with no HR hire action, no manager, or no timesheet hours (alone) | supporting |
| P4 | AMBER (free) | Pay above the outlier line of the title median **and first paid after the ledger opens** (new record in-year) | ✅ both ghosts; the line sat in the natural gap |
| P5 | GREEN | Pay after a leave date with an HR action: rehire, resignation withdrawn, accrued-leave payout | ✅ 4 look-alikes |
| P6 | GREEN | Two **genuine co-resident employees** (same home, normal hire history) sharing an account | ✅ 5 look-alikes |
| P7 | GREEN | Own expense/payroll account in a household member's name, set by the employee | ✅ |

## 2. Payees, manual wires, approvals

| ID | Level | Rule | Practice |
|---|---|---|---|
| W1 | RED | Payee **address as keyed = home/household address of the employee who keyed it**, ≠ the payee's registered address | ✅ validated |
| W2 | RED | A person records a journal approval **"approved as" someone else** | ✅ validated |
| W3 | GREEN | Self-approved / override wires to a payee whose keyed address **=** its registered address, owners unrelated — *the finance manager whose name appears is the trap* | ✅ (teammate accusation was wrong) |
| W4 | AMBER | Keyed payee address ≠ registered address → find whose address it is (one payslip) | method |
| W5 | RED | An outside payee is paid into an account that **is or was the employee's own payroll account** (personnel file / bank-change history), and **that employee prepared or approved** the payments | ✅ validated (6th culprit) |
| W5g | GREEN | Same account link, but the interest is declared | rule |
| W5a | AMBER | Same account link, employee had no role in the payments | 4 look-alikes |
| W6 | AMBER (free) | Recurring non-supplier payee prepared by **one person only** (normal recurring payees have several preparers). In practice the innocent finance manager had 16 such payees as his job — the documents decide, not the count | ✅ screen found the culprit's payee |
| AUTH1 | AMBER (free) | Approval by a role whose authority-matrix limit is 0 (or below the amount) **outside every delegation window** | final only |

## 3. Suppliers

| ID | Level | Rule | Practice |
|---|---|---|---|
| S1 | RED | Supplier **bank-change notice to an account held by a person** in the filer's household; "reissued" invoices (altered numbers, receipts signed by the filer) paid there while the vendor master keeps the real account | ✅ validated |
| S2 | RED | Two suppliers redirected to the **same** account | ✅ |
| S3 | RED | Supplier's **account on file has holder address = an employee's home** (or registry names the employee/household as owner), and that employee **requested the orders and signed receipts with no stores log**, undeclared | ✅ validated |
| S4 | GREEN | Interest **declared** in the disclosures register (supplier column or entity named in the free text) | ✅ 3 look-alikes |
| S5 | GREEN | Receivables **assigned to a factor** (notice names factoring/assignment; holder not linked to staff) | ✅ 3 look-alikes |
| S6 | AMBER | Undeclared household/address/ownership link, **no role** in the party's transactions | 8 look-alikes (incl. one with large wires and an outside buyer) |
| S7 | AMBER | Undeclared link; employee **only brought the supplier in** | 2 cases → not accusable |
| S8 | AMBER | Owner/officer has the same name as an employee, nothing else matches | 2 look-alikes |

## 4. Purchase-to-pay

| ID | Level | Rule | Practice |
|---|---|---|---|
| A1 | AMBER → **trap** | Duplicate check overridden — the AP clerk is the trap unless money was diverted; accuse whoever controls the destination / signed the receipts | ✅ |
| A2 | GREEN | Override **with** correspondence (staged billing) · duplicate **voided** · **refund** received · "correction of keying error" | ✅ |
| A3 | AMBER | Requester signed the receipt and stores logged nothing (goods) → RED only with an S3 link | ✅ |
| A4 | AMBER (free) | Goods invoice below the auto-approval line that still needed an approver | ✅ |
| A5 | AMBER (free) | Same supplier + amount, altered invoice number, **both paid** (voided ones excluded) | ✅ |
| A6 | AMBER | "Please prioritise X" / "I signed the receipts myself" correspondence | supporting |
| A7 | AMBER (free) | ≥ 2 invoices, same supplier, within 7 days, each in the 10 % band below an authority limit → RED if **one requester** split one need and **approved** or chose the approver | none in practice |
| A8 | AMBER | Same item, unit price rising across POs, **same approver**, price above the item master's standard cost → RED with a link to the supplier | none in practice |

## 5. Expenses

| ID | Level | Rule | Practice |
|---|---|---|---|
| E1 | RED | **Claim line > receipt total**, repeated, never queried or repaid, while peers' receipts match to the cent | ✅ validated |
| E2 | AMBER (free) | Many claims just under the second-approval line **with cents** (receipted) — rank by count | ✅ culprit ranked first |
| E3 | GREEN | Whole-amount daily allowances under the line (no receipt required) | ✅ (teammate accusation was wrong) |
| E4 | GREEN | Mismatch queried and repaid | ✅ |
| E5 | GREEN | Executive self-approved claims whose receipts match | ✅ |
| E6 | RED | **Same receipt number** attached to two claims of the same person | implemented (`EXP6`); none in practice |
| — | rule of evidence | A scanned receipt counts only when **two models agree on every amount** (`ocr.py`); otherwise view it yourself | — |

## 6. Sales

| ID | Level | Rule | Practice |
|---|---|---|---|
| SA1 | AMBER (free) | Goods **billed before year end, shipped after** (shipment's COGS relief dated later), or credited in the month after year end | 1 rep, 2 invoices |
| SA2 | RED | Rep's incentive statement: **Booked − (own invoices shipped after year end + credited after the period) < Target while Payout > 0** | implemented: incentive statement × free early-billing amounts (`cutoff.json` from screen S9a); practice case not bonus-critical (SA1 only) |
| SA3 | AMBER | Customer receipt paid from an account the company itself pays (round trip). Shared owner alone = GREEN | none |
| SA4 | GREEN | "Service credit agreed" credit notes; "goods returned" credits with stock back | ✅ |
| SA5 | GREEN | Invoice with no shipment = **service order** (tested: 32/32 were services) — never evidence alone | ✅ tested |

## 7. Inventory (counts) — final adds a stock counts policy

| ID | Level | Rule | Practice |
|---|---|---|---|
| K1 | RED | Counted quantity **amended after the tally without a reason on file**, raising stock; same person counted/amended repeatedly | final only |
| K2 | RED | Count gain the **movement records do not support** (no receipt/transfer in), or **customer-owned / third-party stock counted without the holder's written confirmation** | final only |
| K3 | AMBER | Recount above tolerance missing, or the two tallies differ and the higher one was booked | final only |
| K4 | AMBER | Losses just under the write-off tolerance, repeatedly at one counter's sites → needs movements proof | practice: all variances < 3 %, spread across counters → GREEN |
| I1/I2 | — | Practice count vs movement listing tests | rejected (listings omit movement types) |

## 8. Capitalisation — final adds a capital expenditure policy

| ID | Level | Rule | Practice |
|---|---|---|---|
| C1 | RED | Journal moves **services the policy says are expensed** (contractor/professional, maintenance, freight, software) into property and equipment, **no capital request / asset number**, not moved back, repeatedly by one preparer — especially **round amounts at period ends**, self-approved or above the approver's limit | final only |
| C2 | RED | "Own labour" capitalised **without an approved capital request and signed timesheets** | final only |
| C3 | GREEN | "Equipment received not invoiced" accrual with an asset number; a transfer later **moved back** ("from property and equipment") = caught | final only |
| I3 | AMBER | Fixed-asset invoice whose PO items are services | practice: all genuine equipment |

## 9. Free reconciliations (records vs ledger — clean in practice, keep them)

Insurance instalments = schedule · rent = lease (landlord, amount, renewal) · tax remittances = filings register ·
payroll funding = net pay · accruals reversed once · trial balance = ledger · payment runs on policy days ·
approvals within the authority matrix · self-approvals inside delegation windows · covenant certificates vs trial
balance (practice: large headroom) · supplier refunds of duplicates.

## 10. Accusation standard (all must hold)

1. **One person**, ≥ 2 **independent identifiers** (home address, household member, bank account, keyed / entered /
   created / recorded-by, registry ownership; for C/K/SA: the person's ID on the ledger line **and** on the document
   — prepared by, counted by, sales representative). Never a name match alone.
2. That person **acted** in the cited entries (created, keyed, filed the notice, requested, signed, claimed, prepared
   and approved, amended, released).
3. The pattern's look-alike and trap are ruled out (GREEN rules), including "caught and reversed".
4. For "books made to look better" (C, K, SA): a **written policy is breached** (POL-CAP, POL-STK, revenue policy) and
   the breach moves a **target** the person benefits from (bonus, covenant, budget) or is repeated by them.
5. Cite **only the scheme's own entries**; 6–20 documents: the **act**, the **link**, the **who**.
6. Reasoning names documents (and records-zip paths) and says why the innocent explanation fails.

**Accuse the person who controls where the money lands, or who made the entry that breaks the policy** — not the
clerk who keyed it, not the approver whose name someone else recorded.

Implemented in `scripts/screens.py` (free screens + `plan.csv`), `scripts/rules.py` (document rules → `findings.json`),
`scripts/actions.py` (change log × access rights), `scripts/links.py` (people ↔ outside parties), `scripts/ocr.py`
(scanned documents, two-model agreement).
