# Rules catalog

Every screening rule PaperTrail runs, the fraud it targets, the public standard behind it, and the
innocent explanations a reviewer should rule out. Rule IDs are stable: code, `rule_hits` rows and the
dashboard all use them.

A rule hit is a **lead, not a verdict**. An accusation needs at least two independent signals, one
document that confirms knowing involvement, and an explanation of why nearby people are not
responsible (see CLAUDE.md, "Accuracy rules").

## Frameworks we cite

| Short name | What it is | Why it matters here |
|---|---|---|
| **ISA 240** / **PCAOB AS 2401** | Auditor's responsibilities relating to fraud (international / US) | Requires journal-entry testing and lists characteristics of suspicious entries; treats management override of controls and revenue recognition as fraud risks |
| **ISA 315 / ISA 330** | Identify and assess risks, then respond to them | Profile first, test where the risk is |
| **ISA 500 / ISA 530** | Audit evidence; audit sampling | Pick the few documents that change the conclusion |
| **ACFE Fraud Tree** | Association of Certified Fraud Examiners' classification of occupational fraud | Names the schemes: billing, payroll, expense reimbursement, corruption, financial statement fraud |
| **COSO** | Internal control framework | Segregation of duties, authorisation limits, approvals |
| **Fraud triangle** | Pressure, opportunity, rationalisation | We look for opportunity (access rights) plus benefit (who received the money) |
| **Benford / digit tests** | Expected distribution of leading digits and round amounts | Population-level anomaly screen on large ledgers |

## Rules

Severity: **H** = can be one of the two signals for an accusation; **M** = supporting signal; **L** = context only.
"Practice" = what the rule found on dataset `practice` (from `docs/data-profile.md`).

### Billing and payments (ACFE asset misappropriation, billing schemes)

| ID | Rule | Standard | Sev | Who it points at | Innocent explanations | Practice |
|---|---|---|---|---|---|---|
| `DUP_INVOICE_REKEYED` | Invoice number with a suffix (`R`, `/2`, `-A`…) whose base invoice exists for the same supplier and amount | ACFE billing (duplicate payments); POL-PAY duplicate-check override | H | preparer who entered the re-keyed invoice; anyone who can override the duplicate check | genuine re-issue after a credit note; correction later voided | 23 pairs, 22 by one AP specialist |
| `DUP_INVOICE_EXACT` | Same supplier, same invoice number, or same amount + date within N days | ACFE billing | M | preparer | recurring fixed fees (cleaning, rent) | flat monthly fees = noise |
| `PAYEE_NOT_IN_MASTER` | Payment to a payee missing from supplier/customer master data | ACFE billing (shell company); POL-PROC | M | preparer and approver of the payment | landlords, tax authorities, advisors paid outside AP | ~140 payees: very noisy alone |
| `OFF_CYCLE_PAYMENT` | Payment outside the policy's payment-run days | POL-PAY; COSO | L | preparer | urgent payment with approval | 0 hits |
| `NEW_SUPPLIER_QUICK_PAY` | Supplier first paid shortly after first appearance, set up and paid by the same person | ACFE billing (shell company) | H | person who created and paid it | genuine new supplier | needs supplier-creation data (documents) |
| `SHARED_BANK_DETAILS` | Supplier bank account / address / phone equals an employee's | ACFE billing (shell company) | H | the employee | none usually | needs documents (no bank data in free records) |

### Payroll (ACFE payroll schemes)

| ID | Rule | Standard | Sev | Who it points at | Innocent explanations | Practice |
|---|---|---|---|---|---|---|
| `PAY_AFTER_LEAVING` | Payroll for an employee after their final-pay / leave date (excluding severance and split final pay) | ACFE ghost employee | H | whoever can change payroll status or bank details, **not** the leaver | final pay split over two runs; severance; rehire | 4 employees paid 3–6 months after final pay |
| `PAYROLL_BANK_CHANGE` | Payroll bank details changed shortly before payments continue / to an account shared with staff | ACFE payroll; POL-PAY (signed form required) | H | editor of the bank details | genuine employee request | needs documents |

### Expenses (ACFE expense reimbursement schemes)

| ID | Rule | Standard | Sev | Who it points at | Innocent explanations | Practice |
|---|---|---|---|---|---|---|
| `EXP_JUST_BELOW_LIMIT` | Claimant with an unusual share of claims just under the second-approval or receipt threshold | ACFE expense; threshold splitting | M | claimant | fixed per-diem near the threshold | one claimant: 73 of 103 claims in 450–499.99 |
| `EXP_APPROVER_NOT_MANAGER` | Claim approved by someone other than the claimant's manager | COSO authorisation | L | claimant and approver | acting manager, delegation | 363 claims |
| `EXP_SELF_APPROVED` | Claimant approved own claim | COSO segregation of duties | M | claimant | none for staff; executives may have a policy exception | 3 (CEO, CFO) |

### Journals and approvals (ISA 240 journal-entry testing, COSO, management override)

| ID | Rule | Standard | Sev | Who it points at | Innocent explanations | Practice |
|---|---|---|---|---|---|---|
| `SELF_APPROVAL` | Preparer = approver | COSO segregation of duties; ISA 240 | M | the person | period-end delegation lets the ledger team approve | 252 General entries |
| `APPROVAL_OVER_LIMIT` | Amount above the approver's limit in the authority matrix | COSO authorisation; ISA 240 override | H | approver | limit applies to a different document (invoice vs payment run) | 1 self-approved 100,964 wire; 30 payment runs > 250k |
| `APPROVAL_OUTSIDE_DELEGATION` | Approval by a role without authority and outside any delegation window | POL-DOA; ISA 240 override | M | approver | incomplete delegation register | 5 GL + 170 finance-manager approvals |
| `PERIOD_END_MANUAL` | Manual journal in the last days of a period, especially to unusual accounts | ISA 240 journal-entry characteristics | L | preparer | normal close | context only |
| `REVERSAL_PATTERN` | Entry reversed in the next period, or reversed without a matching original | ISA 240 (concealment) | M | preparer | routine accrual reversals | routine accruals only |
| `ROUND_AMOUNT` | Round amounts on manual entries / Benford deviation per preparer | ISA 240; Benford | L | preparer | rent, fees and dividends are often round | context only |

### Corruption and related parties (ACFE corruption, conflicts of interest)

| ID | Rule | Standard | Sev | Who it points at | Innocent explanations | Practice |
|---|---|---|---|---|---|---|
| `RELATED_PARTY_PAYMENT` | Payment to a firm or supplier in the disclosures register, or to an employee/relative by wire | ACFE conflicts of interest | H | preparer/approver of the payment; the disclosed employee if they influenced it | disclosed, approved, arm's length | 2 disclosed relatives' firms; 1 same-surname relocation wire |
| `LATE_DISCLOSURE` | Interest disclosed after trading with the supplier began | POL-PROC ("declare before"); ACFE | M | the disclosing employee | relationship began after onboarding | 3 suppliers |
| `SURNAME_MATCH` | Payee surname = preparer/approver surname | ACFE conflicts of interest | L | preparer | common surnames (noisy) | context only |

### Revenue (ACFE financial statement fraud; ISA 240 revenue presumption)

| ID | Rule | Standard | Sev | Who it points at | Innocent explanations | Practice |
|---|---|---|---|---|---|---|
| `MANUAL_INVOICE_NO_SHIPMENT` | Manually prepared sales invoice without approval and without a shipment record | POL-REV; ISA 240 revenue risk | M | preparer; whoever released a billing hold | services billed without shipment | 7 manual invoices without shipment |
| `CREDIT_NOTE_UNUSUAL` | Large credit notes vs approver limit, concentration by clerk/customer, credit shortly after year end | ACFE (fictitious refunds); ISA 240 | M | preparer and approver | genuine returns and disputes | 111 credit notes, 1 of 335,786 |

## Adding a rule

1. Give it an ID here first, with the standard, severity, who it points at and innocent explanations.
2. Implement it as a SQL template over SchemaProfile roles in `backend/.../screening/` (no hard-coded practice columns or names).
3. Record precision on practice in `docs/decisions.md` after calibration.
