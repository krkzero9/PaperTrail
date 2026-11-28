"""Default scoring weights. Every value can be overridden in config.yaml (scoring.*); Prompt 6 calibrates them.

contribution of one hit to one person = SEVERITY_BASE[severity] * ROLE_WEIGHTS[rule][role] * volume factor
A role weight says how much the role shows *knowing* involvement: re-keying an invoice (preparer) = 1.0,
approving that invoice within your limit = 0.15 (you processed it), being the declarant of a supplier you never
touched = 0.1.
"""

from __future__ import annotations

SEVERITY_BASE = {"H": 3.0, "M": 1.5, "L": 0.5}

ROLE_WEIGHTS: dict[str, dict[str, float]] = {
    "SELF_APPROVAL": {"preparer_and_approver": 1.0},
    "APPROVAL_OVER_LIMIT": {"approver": 1.0, "preparer": 0.2},
    "APPROVAL_WITHOUT_AUTHORITY": {"approver": 1.0, "preparer": 0.3},
    "APPROVER_NOT_MANAGER": {"preparer": 0.5, "approver": 0.5},
    "OFF_CYCLE_ENTRY": {"preparer": 1.0},
    "REVERSAL_PATTERN": {"preparer": 1.0, "approver": 0.2},
    "PERIOD_END_MANUAL": {"preparer": 1.0},
    "ROUND_AMOUNT": {"preparer": 1.0},
    "UNUSUAL_ACCOUNT": {"preparer": 0.7, "approver": 0.2},
    "DUP_INVOICE_REKEYED": {"preparer": 1.0, "approver": 0.15},
    "DUP_INVOICE_EXACT": {"preparer": 0.7, "approver": 0.1},
    "JUST_BELOW_THRESHOLD": {"preparer": 1.0},
    "PAY_AFTER_LEAVING": {"paid_after_leaving": 0.4, "preparer": 0.8, "approver": 0.5},
    "PAYEE_IS_EMPLOYEE": {"payee": 0.8, "preparer": 0.6, "approver": 0.4},
    "SURNAME_MATCH": {"shares_surname": 1.0},
    "PAYEE_NOT_IN_MASTER": {"preparer": 0.5, "approver": 0.3},
    "NEW_PARTY_QUICK_PAY": {"booked_and_paid": 1.0},
    "RELATED_PARTY_PAYMENT": {"declared_interest": 1.0, "declared_interest_uninvolved": 0.1, "preparer": 0.1, "approver": 0.1},
    "LATE_DISCLOSURE": {"declared_late": 1.0},
    "SHARED_CONTACT_DETAILS": {"matches_supplier": 1.0},
    "CREDIT_NOTE_LARGE": {"preparer": 0.7, "approver": 0.7},
    "MANUAL_INVOICE_NO_FOLLOWUP": {"preparer": 1.0, "approver": 0.3},
}
DEFAULT_ROLE_WEIGHT = 0.3

# Independent signals = distinct families. Ten approval findings are still one kind of evidence.
FAMILIES: dict[str, str] = {
    "SELF_APPROVAL": "approval", "APPROVAL_OVER_LIMIT": "approval", "APPROVAL_WITHOUT_AUTHORITY": "approval",
    "APPROVER_NOT_MANAGER": "approval",
    "DUP_INVOICE_REKEYED": "duplicate", "DUP_INVOICE_EXACT": "duplicate",
    "JUST_BELOW_THRESHOLD": "splitting",
    "PAY_AFTER_LEAVING": "payroll", "PAYROLL_BANK_CHANGE": "payroll",
    "PAYEE_IS_EMPLOYEE": "related_party", "SURNAME_MATCH": "related_party", "RELATED_PARTY_PAYMENT": "related_party",
    "LATE_DISCLOSURE": "related_party", "SHARED_CONTACT_DETAILS": "related_party",
    "PAYEE_NOT_IN_MASTER": "shell_payee", "NEW_PARTY_QUICK_PAY": "shell_payee", "SUPPLIER_BANK_CHANGE": "shell_payee",
    "CREDIT_NOTE_LARGE": "revenue", "MANUAL_INVOICE_NO_FOLLOWUP": "revenue",
    "OFF_CYCLE_ENTRY": "timing", "PERIOD_END_MANUAL": "timing", "ROUND_AMOUNT": "timing", "REVERSAL_PATTERN": "timing",
    "UNUSUAL_ACCOUNT": "timing",
}

# rules where the owning role is itself a control bypass (override, self-approval, approval without authority)
BYPASS_RULES = {"SELF_APPROVAL", "APPROVAL_OVER_LIMIT", "APPROVAL_WITHOUT_AUTHORITY", "DUP_INVOICE_REKEYED",
                "DUP_INVOICE_EXACT", "MANUAL_INVOICE_NO_FOLLOWUP", "REVERSAL_PATTERN"}
# family score = strongest + FAMILY_EXTRA_FACTOR * rest, capped at FAMILY_CAP x strongest
FAMILY_CAP = 2.0
# one strong owned signal plus the person receiving the money is also worth documents
SOLO_CANDIDATE_MIN = 1.5

# a person-hit counts as a signal only if its contribution reaches this (L hits alone never do)
SIGNAL_MIN_CONTRIBUTION = 0.75
# ... and only if the person's role on it shows involvement (preparing a payment someone else over-approved does not)
SIGNAL_MIN_WEIGHT = 0.5
# inside one family: the strongest hit counts fully, the rest at this factor (diminishing returns)
FAMILY_EXTRA_FACTOR = 0.3
# benefit links on flagged entries (the person or a related party received the money)
BENEFIT_BONUS = {"paid_directly": 2.0, "own_employee_number": 1.0, "interest_party_handled": 2.0,
                 "possible_relative": 1.0, "interest_party_not_handled": 0.0}
# score = 1 - exp(-raw / SCALE): raw 6 -> 0.63, raw 12 -> 0.86
SCALE = 6.0
ML_WEIGHT = 0.2           # blend with app.ml_scores when present
LIST_MIN_SCORE = 0.15     # people below this are not listed as suspects
