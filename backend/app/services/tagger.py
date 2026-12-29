"""Deterministic compiled-regex tagger for Indian MSME bank narrations.

No ML/LLM calls, no FastAPI imports, no SQL.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

ZERO = Decimal("0.00")

# Compiled regex rules evaluated in strict priority order.
# Bounce rules MUST run before EMI/loan rules so "NACH RETURN ... LOAN EMI"
# is always classified as a bounce rather than a normal EMI payment.
OUTWARD_BOUNCE_RE = re.compile(
    r"\b(?:OUTWARD\s+(?:CHQ|CHEQUE|CLG)\s*(?:RTN|RETURN)|(?:CHQ|CHEQUE)\s*(?:RTN|RETURN)\s*OUTWARD|CLG\s*RTN|CLEARING\s*RETURN)\b",
    re.IGNORECASE,
)
INWARD_BOUNCE_RE = re.compile(
    r"\b(?:NACH|ECS|ACH|EMI|CHQ|CHEQUE)\s*/?\s*(?:EMI\s*)?(?:RTN|RETURN)\b"
    r"|\bINSUFFICIENT\s+FUNDS\b"
    r"|\bFUNDS\s+INSUFFICIENT\b"
    r"|\bBOUNCED?\b"
    r"|\bDISHONOU?R(?:ED)?\b",
    re.IGNORECASE,
)
SELF_TRANSFER_RE = re.compile(
    r"\b(?:SELF\s*(?:TRF|TRANSFER)|OWN\s+A/?C|INTERNAL\s*(?:TRF|TRANSFER))\b",
    re.IGNORECASE,
)
GST_TAX_RE = re.compile(
    r"\b(?:GST\s*CHALLAN|GSTN|CBIC|CGST|SGST|IGST|TDS\s*(?:PMT|PAYMENT|CHALLAN)?|ADVANCE\s*TAX|INCOME\s*TAX|TAX\s*PAYMENT)\b",
    re.IGNORECASE,
)
EMI_LOAN_RE = re.compile(
    r"\b(?:EMI|LOAN\s*REPAY(?:MENT)?|TERM\s*LOAN|MACHINERY\s*LOAN|BUSINESS\s*LOAN)\b",
    re.IGNORECASE,
)
SALARY_PAYROLL_RE = re.compile(
    r"\b(?:SALARY|SALARIES|PAYROLL|WAGES|STIPEND)\b",
    re.IGNORECASE,
)
CASH_DEPOSIT_RE = re.compile(
    r"\b(?:CASH\s*DEP(?:OSIT)?|CDM\s*DEP(?:OSIT)?|BY\s+CASH)\b",
    re.IGNORECASE,
)
CASH_WITHDRAWAL_RE = re.compile(
    r"\b(?:CASH\s*(?:WDL|WITHDRAWAL)|ATM\s*(?:WDL|CASH|WITHDRAWAL)|SELF\s*CASH|TO\s+CASH)\b",
    re.IGNORECASE,
)
BANK_CHARGES_INTEREST_RE = re.compile(
    r"\b(?:INT(?:EREST)?\s*(?:DEBIT|DR|CHG|CHARGE)|ACCOUNT\s+INTEREST|OD\s+INTEREST|"
    r"BANK\s*CHARGES?|SERVICE\s*CHARGES?|FOLIO\s*CHG|SMS\s*CHG|PENAL\s*(?:CHG|INTEREST)|MIN\s*BAL\s*CHG)\b",
    re.IGNORECASE,
)
OPERATING_OUTFLOW_HINT_RE = re.compile(
    r"\b(?:RM\s*PURCHASE|FACTORY\s*RENT|RENT|ELECTRICITY|MSEDCL|UTILITY|RAW\s*MATERIAL|VENDOR|SUPPLIER)\b"
    r"|^(?:NEFT|RTGS|IMPS)/DR/",
    re.IGNORECASE,
)
OPERATING_INFLOW_HINT_RE = re.compile(
    r"^(?:NEFT|RTGS|IMPS)/CR/",
    re.IGNORECASE,
)
COUNTERPARTY_EXTRACT_RE = re.compile(
    r"^(?:NEFT|RTGS|IMPS)/(?:CR|DR)/([^/]+)",
    re.IGNORECASE,
)
TRAILING_PERIOD_RE = re.compile(r"\s+\d{4}-\d{2}$")


@dataclass(frozen=True)
class TagResult:
    category: str
    categorized_by: str
    is_bounce: bool
    counterparty_name: str | None


def extract_counterparty(narration: str) -> str | None:
    """Extract a normalized counterparty name from standard rail narrations."""
    match = COUNTERPARTY_EXTRACT_RE.search(narration.strip())
    if not match:
        return None
    raw = match.group(1).strip()
    cleaned = TRAILING_PERIOD_RE.sub("", raw).strip()
    return cleaned or None


def tag_narration(narration: str, debit: Decimal, credit: Decimal) -> TagResult:
    """Deterministically tag a single bank transaction narration."""
    text = narration.strip()
    counterparty = extract_counterparty(text)

    if OUTWARD_BOUNCE_RE.search(text):
        return TagResult("OUTWARD_BOUNCE", "REGEX", True, counterparty)
    if INWARD_BOUNCE_RE.search(text):
        return TagResult("INWARD_BOUNCE", "REGEX", True, counterparty)
    if SELF_TRANSFER_RE.search(text):
        return TagResult("SELF_TRANSFER", "REGEX", False, counterparty)
    if GST_TAX_RE.search(text):
        return TagResult("GST_TAX_PAYMENT", "REGEX", False, counterparty)
    if EMI_LOAN_RE.search(text):
        return TagResult("EMI_LOAN_REPAYMENT", "REGEX", False, counterparty)
    if SALARY_PAYROLL_RE.search(text):
        return TagResult("SALARY_PAYROLL", "REGEX", False, counterparty)
    if CASH_DEPOSIT_RE.search(text):
        return TagResult("CASH_DEPOSIT", "REGEX", False, counterparty)
    if CASH_WITHDRAWAL_RE.search(text):
        return TagResult("CASH_WITHDRAWAL", "REGEX", False, counterparty)
    if BANK_CHARGES_INTEREST_RE.search(text):
        return TagResult("BANK_CHARGES_INTEREST", "REGEX", False, counterparty)
    if debit > ZERO and OPERATING_OUTFLOW_HINT_RE.search(text):
        return TagResult("OPERATING_OUTFLOW", "REGEX", False, counterparty)
    if credit > ZERO and OPERATING_INFLOW_HINT_RE.search(text):
        return TagResult("OPERATING_INFLOW", "REGEX", False, counterparty)

    return TagResult("UNCATEGORIZED", "UNSET", False, counterparty)
