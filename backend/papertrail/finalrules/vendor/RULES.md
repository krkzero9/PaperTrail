# PaperTrail rule catalog: company-agnostic, deterministic

These rules apply to **any** client. They are written in terms of **ledger fields, document fields, roles, access rights and
relationships**: never names, IDs, amounts, accounts or results of a specific company. Every threshold is derived at run
time from the client's own records (authority matrix, policies, delegations, disclosures register, access rights) or from
the client's own data (peer medians, the observed auto-approval line).

**Levels:** **RED** = accusation-grade fact about one person · **AMBER** = lead (request the one entry that settles it) ·
**GREEN** = innocent explanation (clears that person for that pattern).

---

## 0. Principles

1. **No paper, no name.** A pattern is a lead, never evidence. Accuse only when documents tie the money to the person.
2. **The name on the ledger line is often not the culprit.** It can be the system, a clerk who keyed the entry, or an approver
   whose name someone else recorded. Accuse the person who **controls where the money lands** and **performed the act**.
3. **Free first.** Ledger and records are free. Every PBC request must be justified by a free rule (section 2) that survived
   free clearing (section 3).
4. **One entry per lead.** Request the entry whose document bundle answers the question (section 5), never the whole population.
   **Never request an entry twice:** asking again returns the same records and is charged again; keep a cache and reuse it.
   **Two rounds only as needed:** round 1 = one entry per lead; round 2 = the payslip of a person **only after round 1 shows
   that person's own act** (keyed, created, filed, requested / received, approved, claimed). The payslip brings the
   personnel file and bank-change history that prove or clear the money link.
5. **Relative, not absolute.** Compare against the client's own baselines (same job title, same counterparty, the client's
   own policy lines). Never carry an amount, name or count from one client to another.
6. **Self-check before trusting silence.** Every reader and rule reports how many items it found; zero for a kind that must
   exist means the reader needs adapting, not that the company is clean.

---

## 1. Reading the data (no client-specific wording)

| Element | Generic definition |
|---|---|
| Columns | Found by alias, case-insensitive: entry / journal no, date / posting date, memo / description, account, debit / dr, credit / cr, preparer / created by, approver / approved by, preparer and approver IDs, document reference. Column order is irrelevant. |
| Entry kind | From the **accounts the entry touches**: payroll = debits a wages/salary account · supplier invoice = credits trade payables, no cash · supplier payment = debits trade payables and credits cash · expense claim = cash out, the preparer's own employee number in the memo · manual payment = cash out by a person, outside payables and payroll |
| Counterparty | The proper-noun name in the memo, matched to the supplier list when possible |
| Employee | Any number in the memo that is an employee number in the staff directory |
| Invoice ↔ payment | The invoice reference appears in the payment memo for the same counterparty |
| Thresholds | Second-approval line read from the expense policy · approval limits from the authority matrix · auto-approval line = largest supplier invoice processed with no approver · peer baselines (same job title, same counterparty) |
| Document fields | Matched by meaning, not exact label: "address as keyed" = keyed address; "account holder" = holder name; "payroll account" = salary account; "home address" = residential address; separators `|`, `:`, tab or new line |

---

## 2. Free rules (F): ledger × records, 0 units

Each F-rule points at **one entry to request**, never at a person to accuse.

| ID | Rule | Free data | Request (1 unit) |
|---|---|---|---|
| **F1** | **Pay far above the peer group:** monthly gross ≥ 1.3 × the median of the same job title (peer group ≥ 5). Supporting: same pay every period, first paid in the audit period | Ledger payroll + staff directory | That employee's first payslip |
| **F2** | **Billed twice, paid twice:** same counterparty + same amount on 2–3 invoices with different references, at least 2 paid, and the pattern **repeats** for that counterparty | Ledger invoices and payments | The **later** invoice, one per counterparty |
| **F3** | **Manual approval where none is needed, then paid early:** invoice below the auto-approval line that still carries an approver, paid in ≤ 30 % of that counterparty's usual payment time, **repeated**. Only in supplier categories where an approver below the line is the **exception** (< 50 % of that category's invoices below the line, from the client's own ledger, e.g. goods under three-way match); where the client approves nearly every invoice of a category, an approver is the norm and F3 does not apply | Ledger invoices, payments, approvers | The earliest-paid such invoice, one per counterparty |
| **F4** | **Payee the records never mention, paid by one person without approval authority:** ≥ 2 manual payments, all by the same preparer, payee not on the supplier or staff list and not named in any record (leases, insurance, loans, board papers, tax filings), preparer's approval limit = 0 | Ledger manual payments + supplier list + authority matrix + all records | One payment per payee |
| F4b | Same as F4, but the preparer has a limit and exceeded it | as F4 | Reserve: only if budget allows |
| **F5** | **Receipted claims just under the second-approval line:** claims within 10 % below the policy line **with cents** (receipted, not an allowance), claimant among the top 3 by count | Ledger claims + expense policy | The claimant's earliest such claim |

---

## 3. Free clearing (G): before requesting, 0 units

| ID | Clears the lead or person when | Free record |
|---|---|---|
| G1 | The interest in that counterparty is **declared** | Disclosures register |
| G2 | A self- or outside-workflow approval falls **inside a delegation window** with matching scope | Delegations register, delegation policy |
| G3 | The payment is **authorised by a board resolution** (same counterparty, amount and purpose) | Board resolutions, minutes |
| G4 | The payee is a **landlord, insurer, lender or tax authority** named in the leases, insurance policies, loan agreements or tax filings, and amounts follow the schedule | Leases, rent schedules, insurance, loans, tax filings |
| G5 | The claim is a **whole-currency allowance** the policy pays without a receipt | Expense policy |
| G6 | The approver acted **within the authority matrix** | Authority matrix |

**Which records may clear (G3/G4):** only records that explain a payment: board resolutions and minutes, leases and rent
schedules, insurance policies, loan agreements and statements, tax filings, property files, capital events, covenant
certificates (use the records index to tell kinds apart). **Listings never clear:** being named in the supplier or customer
list, opening balances, the trial balance or the chart of accounts says nothing about whether a payment is genuine.

---

## 4. Candidate people (free, never accused at this stage)

Access rights say who **could** have done the act behind a lead; documents say who **did**.

| Lead | Rights that make someone a candidate |
|---|---|
| F1 | create employee record · edit payroll bank details |
| F2 | file supplier bank notice · maintain supplier master |
| F3 | request orders · sign goods receipts |
| F4 | post manual journals · set journal approval outside the workflow |
| F5 | submit expense claims (the claimant) |

---

## 5. What one PBC unit returns: request the entry with the richest bundle

PBC takes transaction IDs only and returns every document behind that entry. Supplier and person documents repeat across
entries, so **one entry per counterparty or person** is enough.

| Request this entry | You get | Key fields |
|---|---|---|
| **supplier invoice** (not the payment) | purchase order, invoice, AP voucher, goods receipt, payment instruction, payee setup, account holder, vendor master, registry extract, contract, vendor bank-change history, approval record, correspondence, change log, bank statement | order *requested by, terms*; voucher *duplicate check overridden by*; receipt *signed by, stores log*; payment *beneficiary account, keyed manually by*; payee *address as keyed, set up from, entered by*; holder *name, address*; vendor master *remittance account, registered address, onboarded on*; registry *owners, officers, address*; change log *supplier onboarded by* |
| **payroll payslip** | payslip, payee setup, account holder, personnel file, bank-change history, timesheet, change log | *paid to account*; personnel *home address, household (name, relationship, address), payroll / expense account, hire / leave date, HR actions*; change log *record created by* |
| **expense claim** | claim form, receipts (HTML / PDF / image), reimbursement account and holder, personnel file, claims list | claim lines *(merchant, date, claimed)*, *approved by*; receipt *number, total* |
| **manual payment / journal** | journal voucher, wire instruction, payee setup, account holder, registry extract, approval record, correspondence, change log | voucher *approval route, approval recorded by*; change log *approved as <person>* |
| **sales invoice** | sales order, invoice, dispatch record, customer master, registry, contract, rep's bonus plan and incentive statement | *billing release overridden by*; dispatch *shipped on*; incentive *target, booked, payout, credited after period* |
| **stock count adjustment** | count sheet, movements | *counted by*, book vs counted |

---

## 6. Document rules (after PBC)

### 6.1 People and payroll

| ID | Level | Rule |
|---|---|---|
| P1 | RED | A record **created by an HR/payroll user with no HR hire action** is paid into an account held by **that creator's household** or at the creator's home |
| P2 | RED | Such a record is paid into the **creator's own former payroll account** (creator's bank-change history) |
| P3 | AMBER | Record created in-system with no HR hire action, on its own |
| P4 | AMBER | Pay far above the peer group (F1) with no HR pay action explaining it |
| P5 | GREEN | Pay after a leave date explained by an HR action (rehire, resignation withdrawn, leave payout) |
| P6 | GREEN | Genuine co-resident employees (same home address, normal hire history) sharing an account |
| P7 | GREEN | An employee's own expense or payroll account held in a household member's name, set by the employee |

### 6.2 Payees and manual payments

| ID | Level | Rule |
|---|---|---|
| W1 | RED | Payee **address as keyed = home or household address of the employee who keyed the account**, and ≠ the payee's registered address |
| W2 | RED | A person records a journal approval **as someone else** (override route) |
| W3 | GREEN | Self-approved or override payments to a payee whose keyed address = its registered address and whose owners are unrelated to staff: the approver whose name appears is not the beneficiary |
| W4 | AMBER | Keyed payee address ≠ registered address: find whose address it is |
| W5 | RED | An outside payee is paid into an account that **is or was the employee's own payroll account**, and **that employee prepared or approved the payments** |
| W5g | GREEN | Same account link, but the interest is declared, or the employee had no role in the payments and the holder is the real company at its registered address |

### 6.3 Suppliers

| ID | Level | Rule |
|---|---|---|
| S1 | RED | Supplier **bank-change notice to an account held by someone in the filer's household**; reissued invoices paid there while the vendor master keeps the real account |
| S2 | RED | Two or more suppliers redirected to the **same** account |
| S3 | RED | Supplier's **account on file has the holder address of an employee's home**, that employee **requested the orders and signed receipts with no stores log**, and the interest is undeclared |
| S4 | GREEN | Interest declared in the disclosures register (supplier column or entity named in the free text) |
| S5 | GREEN | Receivables assigned to a factor (notice reason names factoring or assignment; holder not linked to staff) |
| S6 | AMBER | Undeclared household or address link with **no role** in the counterparty's transactions |
| S7 | AMBER | Undeclared link where the employee **only brought the supplier in**: a conflict of interest to report, not an accusation |
| S8 | AMBER | An owner or officer shares an employee's name and nothing else matches |

### 6.4 Purchase-to-pay

| ID | Level | Rule |
|---|---|---|
| A1 | AMBER | Duplicate check overridden without a documented reason. The clerk who overrode it is not the culprit unless the money reached them; follow the destination account |
| A2 | GREEN | Override with correspondence explaining it · duplicate voided before payment · supplier refund received · keying-error correction |
| A3 | AMBER | Requester signed the receipt and stores logged nothing (goods). RED only together with an S3-type account or ownership link |
| A4 | AMBER | Goods invoice below the auto-approval line that still needed an approver (F3) |
| A5 | AMBER | Same supplier and amount under an altered invoice number, both paid (F2) |
| A6 | AMBER | Correspondence pressing to prioritise a payment, or stating the requester received the goods personally |

### 6.5 Expenses

| ID | Level | Rule |
|---|---|---|
| E1 | RED | **Claim line > receipt total**, repeated across claims, never queried or repaid |
| E2 | AMBER | Receipted claims just under the second-approval line (F5): compare every line with its receipt. Receipts that are images or scanned PDFs must be **read** (by eye or OCR) before a claimant is cleared; an unread receipt means **not checked**, never "cleared" |
| E3 | GREEN | Whole-currency allowances under the line that the policy pays without a receipt |
| E4 | GREEN | Mismatch queried and repaid |
| E5 | GREEN | Self-approved claims whose receipts match |

### 6.6 Sales

| ID | Level | Rule |
|---|---|---|
| SA1 | AMBER | Billing released before shipment under an expired advance-billing contract |
| SA2 | RED | The rep's booked revenue, minus invoices billed before shipment that shipped after the period and invoices credited after the period, is **below target** while a payout was made |
| SA3 | AMBER | Customer receipt paid from an account the company itself pays (round trip); a shared owner alone is GREEN |
| SA4 | GREEN | Service credits agreed in writing; goods-returned credits with stock returned |

### 6.7 Inventory, assets and one-offs

| ID | Level | Rule |
|---|---|---|
| I1 | AMBER | Fixed-asset invoice whose order lines are services or repairs |
| I2 | GREEN | Property purchase or dividend paid to the registered counterparty under a board resolution |

### 6.8 Free reconciliations (records vs ledger)

Insurance instalments = schedule · rent = lease (landlord, amount, renewal) · tax remittances = filings register · payroll
funding = net pay · accruals reversed once · trial balance = ledger (excluding the opening entry) · payments on the
policy's payment-run days · approvals within the authority matrix · self-approvals inside delegation windows · supplier
refunds of duplicates. A mismatch is an AMBER lead.

---

## 7. Weights and accusation standard

| Weight | Class | Rules |
|---|---|---|
| **+10** | Money trail: documents tie the money to the person or their household | P1, P2, W1, W5, S1, S2, S3, E1, SA2 |
| **+5** | The person acted | created the record · keyed the account · filed the bank notice · requested and received with no stores log · recorded approval as self or as someone else · submitted the claim |
| **+3** | Supporting context | P3, P4, W4, A3–A6, S6, no contract, no address on file, outside delegation and above authority |
| **+1** | Scoping only: finds where to look, never who | self-approval alone · above limit alone · vague description · round amounts · just under a threshold without receipts · first-digit (Benford) deviation |
| **−10** | Exculpatory | Any GREEN rule (G1–G6, P5–P7, W3, W5g, S4, S5, A2, E3–E5, SA4, I2) |
| **−5** | Weakening | S7 (only brought the supplier in) · S8 (name match only) · P6 |

**Accuse only when all hold:**

1. One person, with **≥ 1 money-trail rule (+10) and ≥ 1 act (+5) on the same entries**, and no exculpatory rule.
2. At least **two independent identifiers** tie them to the money (home address, household member, bank account,
   keyed / entered / created / recorded-by, registry ownership). Never a name match alone.
3. The pattern's look-alikes are ruled out (GREEN rules).
4. Cite **only the scheme's own entries**.
5. 6–20 documents: the **act**, the **link**, the **who**.
6. The reasoning names the documents and says why the innocent explanation fails.

A score built only from +1 and +3 rules is **never** an accusation.

---

## 8. Added rules (extension, 29 Nov) — nothing above is changed

Free rules in `analysis/free_screens_ext.py`, document rules in `scripts/rules_ext.py`, wording in `scripts/field_aliases.json`
(`free_screens_ext`, `rules_ext`). The whole method runs end to end with `python analysis/run_case.py <dataset>`
(dry run by default; `--spend --max-units N` to request; accusations are only ever drafted, never filed by the script).

### 8.1 Free rules (F), 0 units

| ID | Rule | Request (1 unit) |
|---|---|---|
| **F1c** | **Flat pay where pay normally varies:** identical pay in every period (≥ 3) in a title where < 20 % of peers have flat pay, first paid after the first payroll run. Catches fictitious records paid at normal pay, which F1 misses | That employee's first payslip |
| **F4c** | **Payee paid mostly by one person's self-approved manual payments:** ≥ 3 payments both prepared and approved by the same person and ≥ 50 % of that payee's manual payments | That person's first such payment |
| **F6** | **Paid again after final pay / severance** for the same employee | The first later payslip |
| **F7** | **Rep bills before shipment far more than peers:** share of invoices dated before their shipment ≥ 3 × the median rep (≥ 20 invoices), with at least one across a period end | The rep's earliest invoice billed in one period and shipped in the next |
| **F8** | **Rep's customers credited right after period ends:** credit notes within 20 days after a quarter end ≥ 3 × the median rep and ≥ 50 % of that rep's credit notes | The rep's last invoice to that customer before the credits |

### 8.2 Document rules

| ID | Level | Rule |
|---|---|---|
| OWN1 | RED | The payee company's registry lists, as owner or officer, the employee who prepared the payment or keyed the payee account, and the interest is undeclared (money trail and act on the same entry) |
| OWN1g | GREEN | Same, but declared in the disclosures register |
| DIV1 | AMBER | A supplier payment went to an account that is not the supplier's remittance account in the vendor master. The person who keyed it and the person who requested the order are round-2 targets: their payslip shows whether the account or its address is their household's |
| SA1 | AMBER | Billing released by override after the customer's advance-billing contract ended (implements 6.6) |
| SA2 | RED | Payout made although booked revenue minus invoices credited after the period (and billed-unshipped invoices, when listed) is below target (implements 6.6) |
| SA2g | GREEN | No payout, or target met after the adjustments |

### 8.3 Round 2 is automatic

After round 1, every employee with a documented own act (PAY3 created, AP2 requested and received, AP3 keyed, WIR2 recorded
approval, DIV1 keyed or requested) and no money-trail finding yet gets ONE payslip request. Accusation-ready = at least one
money-trail RED (PAY1, PAY2, WIR1, WIR5, SUP1, SUP2, SUP3, SUP7, EXP2, OWN1, SA2) for that person with no GREEN on the same
entries; section 7 still decides before anything is filed.

Validated: practice 6 of 6 culprits accusation-ready, 0 extra, 0 units; final reproduces the 7 people filed so far.

### 8.4 More free rules (round 1)

| ID | Rule | Request (1 unit) |
|---|---|---|
| **F9** | **Bonus paid on revenue reversed right after the period:** a rep's payslip ≥ 1.25 × their own median (a variable payout) for a period in which ≥ 5 % of their bookings (and ≥ 5 × the median rep's share) was credited within 45 days after the period ended or shipped only after it | The rep's last invoice of that period (brings the incentive statement for SA2) |
| **F10** | **Payment to a scheduled counterparty that no schedule lists:** a payment to a landlord, insurer, lender or tax authority whose other payments are listed in the leases / rent schedules / insurance / loan statements / tax filings, but this entry is not (RULES 6.8) | That payment |

Checked and found clean (no rule needed yet, both datasets): two regular payslips in one month; customers the company also pays.

| ID | Level | Rule (document, added) |
|---|---|---|
| DIV2 | RED | A DIV1 account (supplier paid off its master account) is keyed in the name or at the address of the home or household of the person who requested the order or keyed the account (their personnel file, from the round-2 payslip). Money trail and act on the same entries |

Validated: DIV2 names the known practice culprit of the bank-change scheme with no other person flagged.

### 8.5 Expense and supplier-diversion screens (round 1)

| ID | Rule | Request (1 unit) |
|---|---|---|
| **F5b** | **Many receipted claims just under the second-approval line:** ≥ 10 claims within 10 % under the policy line, with cents, and a share of such claims ≥ 4 × the company's base share (widens F5's top 3) | The claimant's earliest such claim |
| **F2b** | **Invoice re-entered under an altered number, same amount:** a supplier invoice whose number is an earlier invoice's number with a prefix or suffix ("A-", "-1", "/2", trailing letter), for the same supplier and amount, ≥ 2 times for that supplier (reversals and keying-error corrections excluded) | One re-entered invoice per supplier (a bundle already received is reused); DIV1 / DIV2 then show where its payment went |

Validated on practice: F5b keeps the expense culprit and adds two look-alikes that receipts clear; F2b reaches the bank-change culprit's suppliers. No innocent person reaches an accusation.

### 8.6 Stock counts and capitalisation (adopted from the team's GitHub rules K1/K3 and CAP1/C3)

| ID | Level | Rule |
|---|---|---|
| **F11** | free | **Stock count gain far above the usual adjustment:** a count that raises stock by ≥ 5 × the median absolute count adjustment. Request that count (count sheet, change history, correspondence, bonus plans) |
| **F12** | free | **Services moved into property and equipment, repeated by one approver:** ≥ 3 such transfers and ≥ 2 × the median approver total. Request that approver's largest transfer |
| K1 | RED | A counted quantity raised after the tally on figures someone else supplied, nothing on file explaining it, and the raise decided that person's site stock bonus (site result − raised value < target, payout > 0). The counter who typed the figures is not the culprit |
| K1a | AMBER | Same without a bonus link |
| K3 | GREEN | The change is explained on file (unit of measure, third-party confirmation) |
| CAP1 | RED | Services capitalised under the person's own override or self-approval, against the capex policy, and their own transfers decided their profit bonus (quarter result − own transfers < target, payout > 0). The accountant who posted on instruction is not the culprit |
| CAP1a | AMBER | Same without the bonus being decided |
| C3 | GREEN | Capitalisation with an approved capital request and asset numbers through the normal workflow |

**Expense overclaims (E1 / EXP2) now need ≥ 2 claims.** One claim with lines above its receipts makes the pipeline request
that claimant's next claim near the approval line (round 2); the case is accusation-ready only when the overclaim repeats.

Validated: practice still 6 of 6, 0 extra (F11, F12 give 0 leads there). One clean run on final: 14 accusation-ready, 103 units.

### 8.7 Duplicate claims (adopted from the team's E6)

| ID | Level | Rule |
|---|---|---|
| **F13** | free | **Same receipted amount claimed twice by one person:** an amount with cents, at or above the policy's receipt line, on ≥ 2 claims of the same person. Request both claims |
| E6 | RED | The same receipt number attached to two claims of the same person (reimbursed twice). Image receipts have no text: read them by eye or OCR before anyone is cleared |

Checked on final (9 units, 0 new accusations, all cleared on documents): 6 more large stock gains (all unit-of-measure
corrections on file, K3), the second-largest capitalisation approver (approved capital request and asset numbers, C3),
a self-approved urgent wire (paid to the real supplier's own account, W3) and a split-purchase lead (goods received and
logged, supplier's own account, no staff owner). Practice: F13 gives 0 leads.

### 8.8 Refinements from validating the teammate's list (29 Nov)

| ID | Change |
|---|---|
| SA2 | Only credit notes that bring **no stock back** count against the target. A credit note that debits inventory is a genuine return (SA4) and is ignored. Without this, a rep whose returns were genuine would be accused (found on final: target met after excluding returns) |
| **E1x** | RED: a claim line above its receipt, reading the receipt total in any text layout (PDF included); receipts are matched to claim lines by their line number. Counts toward E1 with the repetition rule (≥ 2 claims). Image receipts still need eye or OCR |

Validated: practice 6 of 6, 0 extra; final: E1x confirms the filed expense case and finds a second one.
