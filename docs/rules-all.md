# All PaperTrail rules (102)

Generated from the code (`screening/`, `docs/service.py`, `cases/evidence.py`, `cases/judge.py`) and the team's `RULES.md`.

| # | Family | Count | Runs in | Needs |
|---|---|---|---|---|
| 1 | Ledger SQL screening rules | 24 | Screen the ledger | ledger only (0 units) |
| 2 | Document request planning (scheme sweep) | 6 | Request documents | ledger, picks which entries cost a unit |
| 3 | Our document rules (finding kinds) + AP-clerk trap | 20 + 1 | Read documents and judge | documents (0 units) |
| 4 | Team rule engine (`RULES.md`): 15 RED, 22 AMBER, 14 GREEN | 51 | Read documents and judge (second opinion) | documents (0 units) |
| | **Total** | **102** | | |

About 12 team rules were ported into family 3 (P1, P2, P3, W2, W5, S2, A1, E1, SA2, K1, C1 and related), so the same check can appear twice: once as our verdict rule and once as the team's second opinion. Counted once each, there are roughly 90 distinct checks.

Plus the verdict rules that combine them (not counted above): two independent signals, one document showing knowing involvement, innocence checks for nearby clerks and approvers.

## 1. Ledger SQL screening rules (24)

| Rule | What it flags | Severity |
|---|---|---|
| `SELF_APPROVAL` | Preparer approved their own entry | medium |
| `APPROVAL_OVER_LIMIT` | Entry amount above the approver's authority limit | high |
| `APPROVAL_WITHOUT_AUTHORITY` | Approved by a role with no approval authority, outside any delegation | medium |
| `APPROVER_NOT_MANAGER` | Approved by someone other than the preparer's manager, where the manager normally approves | low |
| `OFF_CYCLE_ENTRY` | Entry on a weekday its process almost never uses, or on a weekend | low |
| `REVERSAL_PATTERN` | Reversal whose original is missing or has a different amount | medium |
| `PERIOD_END_MANUAL` | Unusual share of manual entries in the last days of a month | low |
| `ROUND_AMOUNT` | Unusual share of round amounts on manual entries | low |
| `UNUSUAL_ACCOUNT` | Entry posted to an account its kind of entry almost never uses | medium |
| `DUP_INVOICE_REKEYED` | Invoice re-entered with a suffix (R, /2, -A) for the same party and amount | high |
| `DUP_INVOICE_EXACT` | Same invoice number for the same party posted more than once | medium |
| `JUST_BELOW_THRESHOLD` | Unusual share of a person's entries just under an approval or round threshold | medium |
| `PAY_AFTER_LEAVING` | Payroll paid to an employee after their final pay | high |
| `PAYEE_IS_EMPLOYEE` | Payment outside payroll/expenses to a payee whose name is an employee's | medium |
| `SURNAME_MATCH` | Payee name contains the preparer's or approver's surname | low |
| `PAYEE_NOT_IN_MASTER` | Manual payment to a payee that is not in the supplier, customer or staff lists | medium |
| `NEW_PARTY_QUICK_PAY` | New payee first booked and paid within days, both by the same person | medium |
| `RELATED_PARTY_PAYMENT` | Business with a party an employee declared an interest in | high |
| `LATE_DISCLOSURE` | Interest declared only after business with the party had started | medium |
| `SHARED_CONTACT_DETAILS` | Supplier and employee share a bank account, address, phone or email | high |
| `CREDIT_NOTE_LARGE` | Credit note far larger than usual | medium |
| `MANUAL_INVOICE_NO_FOLLOWUP` | Manually keyed invoice in an automated process, never referenced by any other process | medium |
| `PAYROLL_BANK_CHANGE` | Payroll bank details changed shortly before suspicious payments | high |
| `SUPPLIER_BANK_CHANGE` | Supplier bank details changed without a written notice | high |

## 2. Document request planning (6)

| Family | Picks entries where |
|---|---|
| `STOCK_COUNT_GAIN` | Count gains in inventory/variance accounts |
| `SERVICES_CAPITALISED` | Services posted into asset accounts |
| `PAYROLL_NEW_OUTLIER` | New payroll records paid ≥1.3× the norm |
| `SINGLE_PREPARER_PAYEE` | Non-supplier payees, ≥5 payments, one preparer |
| `DUP_SUPPLIER_UNREAD` | Duplicate-invoice suppliers with no documents yet |
| `ACTOR_PAYSLIP` | First payslip of each record creator (round 2) |

## 3. Our document rules (20 + 1)

| Kind | Strength | What it shows |
|---|---|---|
| `approval_as_other` | strong | A journal approval recorded in another person's name |
| `capex_admitted` | strong | Own reply admits the capitalisation had no project / was to beat the plan |
| `capitalised_for_bonus` | strong/medium | Services moved into fixed assets so the profit bonus target is met |
| `count_raised_own_figures` | strong | Stock count raised to the figure the person gave themself |
| `count_support_missing` | medium | Promised count sheet never supplied |
| `ghost_paid_to_creator` | strong | Record created with no hire, paid to the creator's own / household / home-address account |
| `overclaim` | strong | Expense claim line above the receipt total |
| `overclaim_confirmed` | strong | Told the receipt differs, insisted the amounts are as submitted |
| `own_account` | strong | Payment lands in the person's own bank account |
| `owns_party` | strong | Person owns or controls the paid party |
| `paid_to_insider` | strong | Payee account held by an insider or their household |
| `payee_into_own_account` | strong/medium | Outside payee paid into an employee's payroll account |
| `payroll_bank_by_other` | medium | Someone else changed a colleague's payroll account (lead) |
| `purchase_sod` | medium | Same person raised, received and approved a purchase |
| `record_created_no_hire` | medium | Payroll record created with no HR hire action (lead) |
| `redirected_payee` | strong | Supplier payment re-routed to an account the person keyed |
| `self_release` | strong | Rep released the billing hold on their own sales order |
| `shared_remittance` | strong | Two suppliers' bank details changed to the same account |
| `stock_bonus_depends` | strong/medium | Without the count gain the site misses its stock bonus |
| `unearned_payout` | strong | Incentive paid though booked minus later credits is below target |
| AP-clerk trap (A1) | clears | Duplicate-check overrides only, every payment to the genuine supplier: not knowing |

## 4. Team rule engine (51)

| Code | Level and rule |
|---|---|
| P1 | RED  A record created by an HR/payroll user with no HR hire action is paid into an account whose holder is in  |
| P2 | RED  Such a record is paid into the creator's own former payroll account (creator's bank-change history)  ✅ va |
| P3 | AMBER  Record created in-system with no HR hire action, no manager, or no timesheet hours (alone)  supporting |
| P4 | AMBER (free)  Pay above the outlier line of the title median and first paid after the ledger opens (new record |
| P5 | GREEN  Pay after a leave date with an HR action: rehire, resignation withdrawn, accrued-leave payout  ✅ 4 look |
| P6 | GREEN  Two genuine co-resident employees (same home, normal hire history) sharing an account  ✅ 5 look-alikes |
| P7 | GREEN  Own expense/payroll account in a household member's name, set by the employee  ✅ |
| W1 | RED  Payee address as keyed = home/household address of the employee who keyed it, ≠ the payee's registered ad |
| W2 | RED  A person records a journal approval "approved as" someone else  ✅ validated |
| W3 | GREEN  Self-approved / override wires to a payee whose keyed address = its registered address, owners unrelate |
| W4 | AMBER  Keyed payee address ≠ registered address → find whose address it is (one payslip)  method |
| W5 | RED  An outside payee is paid into an account that is or was the employee's own payroll account (personnel fil |
| W5g | GREEN  Same account link, but the interest is declared  rule |
| W5a | AMBER  Same account link, employee had no role in the payments  4 look-alikes |
| W6 | AMBER (free)  Recurring non-supplier payee prepared by one person only (normal recurring payees have several p |
| AUTH1 | AMBER (free)  Approval by a role whose authority-matrix limit is 0 (or below the amount) outside every delegat |
| S1 | RED  Supplier bank-change notice to an account held by a person in the filer's household; "reissued" invoices  |
| S2 | RED  Two suppliers redirected to the same account  ✅ |
| S3 | RED  Supplier's account on file has holder address = an employee's home (or registry names the employee/househ |
| S4 | GREEN  Interest declared in the disclosures register (supplier column or entity named in the free text)  ✅ 3 l |
| S5 | GREEN  Receivables assigned to a factor (notice names factoring/assignment; holder not linked to staff)  ✅ 3 l |
| S6 | AMBER  Undeclared household/address/ownership link, no role in the party's transactions  8 look-alikes (incl.  |
| S7 | AMBER  Undeclared link; employee only brought the supplier in  2 cases → not accusable |
| S8 | AMBER  Owner/officer has the same name as an employee, nothing else matches  2 look-alikes |
| A1 | AMBER → trap  Duplicate check overridden — the AP clerk is the trap unless money was diverted; accuse whoever  |
| A2 | GREEN  Override with correspondence (staged billing) · duplicate voided · refund received · "correction of key |
| A3 | AMBER  Requester signed the receipt and stores logged nothing (goods) → RED only with an S3 link  ✅ |
| A4 | AMBER (free)  Goods invoice below the auto-approval line that still needed an approver  ✅ |
| A5 | AMBER (free)  Same supplier + amount, altered invoice number, both paid (voided ones excluded)  ✅ |
| A6 | AMBER  "Please prioritise X" / "I signed the receipts myself" correspondence  supporting |
| A7 | AMBER (free)  ≥ 2 invoices, same supplier, within 7 days, each in the 10 % band below an authority limit → RED |
| A8 | AMBER  Same item, unit price rising across POs, same approver, price above the item master's standard cost → R |
| E1 | RED  Claim line > receipt total, repeated, never queried or repaid, while peers' receipts match to the cent  ✅ |
| E2 | AMBER (free)  Many claims just under the second-approval line with cents (receipted) — rank by count  ✅ culpri |
| E3 | GREEN  Whole-amount daily allowances under the line (no receipt required)  ✅ (teammate accusation was wrong) |
| E4 | GREEN  Mismatch queried and repaid  ✅ |
| E5 | GREEN  Executive self-approved claims whose receipts match  ✅ |
| E6 | RED  Same receipt number attached to two claims of the same person  implemented (EXP6); none in practice |
| SA1 | AMBER (free)  Goods billed before year end, shipped after (shipment's COGS relief dated later), or credited in |
| SA2 | RED  Rep's incentive statement: Booked − (own invoices shipped after year end + credited after the period) < T |
| SA3 | AMBER  Customer receipt paid from an account the company itself pays (round trip). Shared owner alone = GREEN  |
| SA4 | GREEN  "Service credit agreed" credit notes; "goods returned" credits with stock back  ✅ |
| SA5 | GREEN  Invoice with no shipment = service order (tested: 32/32 were services) — never evidence alone  ✅ tested |
| K1 | RED  Counted quantity amended after the tally without a reason on file, raising stock; same person counted/ame |
| K2 | RED  Count gain the movement records do not support (no receipt/transfer in), or customer-owned / third-party  |
| K3 | AMBER  Recount above tolerance missing, or the two tallies differ and the higher one was booked  final only |
| K4 | AMBER  Losses just under the write-off tolerance, repeatedly at one counter's sites → needs movements proof  p |
| C1 | RED  Journal moves services the policy says are expensed (contractor/professional, maintenance, freight, softw |
| C2 | RED  "Own labour" capitalised without an approved capital request and signed timesheets  final only |
| C3 | GREEN  "Equipment received not invoiced" accrual with an asset number; a transfer later moved back ("from prop |
| I3 | AMBER  Fixed-asset invoice whose PO items are services  practice: all genuine equipment |
