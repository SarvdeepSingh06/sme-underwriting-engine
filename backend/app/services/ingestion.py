"""CSV parsing, running-balance tamper check, SHA-256 deduplication, and ingestion orchestration.

Strictly free of FastAPI/HTTP imports and raw SQL.
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
from collections import Counter
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from app.db import repository
from app.schemas.ingestion import (
    ApplicationRecordCounts,
    ApplicationSummaryResponse,
    BorrowerSummary,
    CreateApplicationRequest,
    CreateApplicationResponse,
    DatasetIngestStats,
    IngestResponse,
    TamperMismatch,
)
from app.services.tagger import tag_narration

TWO_DP = Decimal("0.01")
ZERO = Decimal("0.00")
WHITESPACE_RE = re.compile(r"\s+")
RETURN_PERIOD_RE = re.compile(r"^\d{4}-\d{2}$")

BANK_REQUIRED_HEADERS = ("txn_date", "narration", "debit", "credit", "running_balance")
GSTR1_REQUIRED_HEADERS = (
    "return_period",
    "buyer_gstin",
    "buyer_name",
    "invoice_number",
    "invoice_date",
    "taxable_value",
    "tax_amount",
)
GSTR_SUMMARY_REQUIRED_HEADERS = (
    "return_period",
    "gstr3b_turnover",
    "gstr2b_itc_available",
    "gstr3b_itc_claimed",
    "tax_paid_itc",
    "tax_paid_cash",
    "due_date",
    "actual_filing_date",
)


class ApplicationNotFoundError(Exception):
    """Raised when the requested loan application does not exist."""


class InvalidCSVError(Exception):
    """Raised when an uploaded CSV is unreadable, missing headers, or contains invalid values."""


def q2(value: Decimal) -> Decimal:
    return value.quantize(TWO_DP, rounding=ROUND_HALF_UP)


def _normalize_text(value: str) -> str:
    return WHITESPACE_RE.sub(" ", value.strip()).upper()


def _parse_decimal(raw: str | None, field: str, file_label: str, row_num: int) -> Decimal:
    if raw is None or not raw.strip():
        raise InvalidCSVError(f"{file_label} row {row_num}: missing value for '{field}'.")
    try:
        return q2(Decimal(raw.strip()))
    except InvalidOperation as exc:
        raise InvalidCSVError(
            f"{file_label} row {row_num}: invalid decimal '{raw}' for '{field}'."
        ) from exc


def _parse_date(raw: str | None, field: str, file_label: str, row_num: int) -> date:
    if raw is None or not raw.strip():
        raise InvalidCSVError(f"{file_label} row {row_num}: missing value for '{field}'.")
    try:
        return date.fromisoformat(raw.strip())
    except ValueError as exc:
        raise InvalidCSVError(
            f"{file_label} row {row_num}: invalid ISO date '{raw}' for '{field}'."
        ) from exc


def _parse_return_period(raw: str | None, file_label: str, row_num: int) -> str:
    period = (raw or "").strip()
    if not RETURN_PERIOD_RE.match(period):
        raise InvalidCSVError(
            f"{file_label} row {row_num}: invalid return_period '{period}' (expected YYYY-MM)."
        )
    return period


def _read_csv_rows(content: bytes, required_headers: tuple[str, ...], file_label: str) -> list[dict[str, str]]:
    if not content:
        raise InvalidCSVError(f"{file_label} is empty.")
    try:
        decoded = content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise InvalidCSVError(f"{file_label} must be valid UTF-8.") from exc

    reader = csv.DictReader(io.StringIO(decoded))
    if not reader.fieldnames:
        raise InvalidCSVError(f"{file_label} is missing header row.")

    normalized_headers = [h.strip() for h in reader.fieldnames]
    missing = [h for h in required_headers if h not in normalized_headers]
    if missing:
        raise InvalidCSVError(
            f"{file_label} is missing required column(s): {', '.join(missing)}."
        )

    rows: list[dict[str, str]] = []
    for raw_row in reader:
        cleaned = {(k.strip() if k else ""): (v.strip() if v is not None else "") for k, v in raw_row.items()}
        if not any(cleaned.values()):
            continue
        rows.append(cleaned)
    if not rows:
        raise InvalidCSVError(f"{file_label} contains no data rows.")
    return rows


def compute_bank_row_hash(
    txn_date: date,
    narration: str,
    debit: Decimal,
    credit: Decimal,
    running_balance: Decimal,
) -> str:
    canonical = (
        f"{txn_date.isoformat()}|{_normalize_text(narration)}|"
        f"{q2(debit):.2f}|{q2(credit):.2f}|{q2(running_balance):.2f}"
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def compute_gstr1_row_hash(
    return_period: str,
    buyer_gstin: str,
    invoice_number: str,
    invoice_date: date,
    taxable_value: Decimal,
    tax_amount: Decimal,
) -> str:
    canonical = (
        f"{return_period}|{_normalize_text(buyer_gstin)}|{_normalize_text(invoice_number)}|"
        f"{invoice_date.isoformat()}|{q2(taxable_value):.2f}|{q2(tax_amount):.2f}"
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def parse_bank_statement_csv(content: bytes) -> list[dict[str, Any]]:
    raw_rows = _read_csv_rows(content, BANK_REQUIRED_HEADERS, "bank_statement")
    parsed: list[dict[str, Any]] = []
    for idx, row in enumerate(raw_rows, start=1):
        txn_date = _parse_date(row.get("txn_date"), "txn_date", "bank_statement", idx)
        narration = (row.get("narration") or "").strip()
        if not narration:
            raise InvalidCSVError(f"bank_statement row {idx}: missing narration.")
        debit = _parse_decimal(row.get("debit"), "debit", "bank_statement", idx)
        credit = _parse_decimal(row.get("credit"), "credit", "bank_statement", idx)
        running_balance = _parse_decimal(
            row.get("running_balance"), "running_balance", "bank_statement", idx
        )
        if debit < ZERO or credit < ZERO:
            raise InvalidCSVError(f"bank_statement row {idx}: debit and credit must be non-negative.")
        if debit > ZERO and credit > ZERO:
            raise InvalidCSVError(f"bank_statement row {idx}: row cannot have both debit and credit > 0.")

        tag = tag_narration(narration, debit, credit)
        parsed.append(
            {
                "_orig_idx": idx,
                "txn_date": txn_date,
                "narration": narration,
                "debit": debit,
                "credit": credit,
                "running_balance": running_balance,
                "category": tag.category,
                "categorized_by": tag.categorized_by,
                "counterparty_name": tag.counterparty_name,
                "is_bounce": tag.is_bounce,
                "row_hash": compute_bank_row_hash(txn_date, narration, debit, credit, running_balance),
            }
        )
    return parsed


def check_running_balances(
    opening_balance: Decimal,
    bank_rows: list[dict[str, Any]],
) -> tuple[bool, list[TamperMismatch]]:
    """Verify row-by-row ledger continuity: prev_balance + credit - debit == running_balance."""
    ordered = sorted(bank_rows, key=lambda r: (r["txn_date"], r.get("_orig_idx", 0)))
    prev_balance = q2(opening_balance)
    mismatches: list[TamperMismatch] = []

    for row_number, row in enumerate(ordered, start=1):
        expected = q2(prev_balance + row["credit"] - row["debit"])
        actual = q2(row["running_balance"])
        if expected != actual:
            mismatches.append(
                TamperMismatch(
                    row_number=row_number,
                    txn_date=row["txn_date"],
                    expected_balance=expected,
                    actual_balance=actual,
                    delta=q2(actual - expected),
                )
            )
        # Chain from reported balance so a single tampered row does not cascade onto all valid rows.
        prev_balance = actual

    return (len(mismatches) > 0, mismatches)


def parse_gstr1_sales_csv(content: bytes) -> list[dict[str, Any]]:
    raw_rows = _read_csv_rows(content, GSTR1_REQUIRED_HEADERS, "gstr1_sales")
    parsed: list[dict[str, Any]] = []
    for idx, row in enumerate(raw_rows, start=1):
        return_period = _parse_return_period(row.get("return_period"), "gstr1_sales", idx)
        buyer_gstin = (row.get("buyer_gstin") or "").strip().upper()
        if len(buyer_gstin) != 15:
            raise InvalidCSVError(
                f"gstr1_sales row {idx}: buyer_gstin must be 15 characters (got '{buyer_gstin}')."
            )
        buyer_name = (row.get("buyer_name") or "").strip()
        invoice_number = (row.get("invoice_number") or "").strip()
        if not buyer_name or not invoice_number:
            raise InvalidCSVError(f"gstr1_sales row {idx}: missing buyer_name or invoice_number.")
        invoice_date = _parse_date(row.get("invoice_date"), "invoice_date", "gstr1_sales", idx)
        taxable_value = _parse_decimal(row.get("taxable_value"), "taxable_value", "gstr1_sales", idx)
        tax_amount = _parse_decimal(row.get("tax_amount"), "tax_amount", "gstr1_sales", idx)
        parsed.append(
            {
                "return_period": return_period,
                "buyer_gstin": buyer_gstin,
                "buyer_name": buyer_name,
                "invoice_number": invoice_number,
                "invoice_date": invoice_date,
                "taxable_value": taxable_value,
                "tax_amount": tax_amount,
                "row_hash": compute_gstr1_row_hash(
                    return_period,
                    buyer_gstin,
                    invoice_number,
                    invoice_date,
                    taxable_value,
                    tax_amount,
                ),
            }
        )
    return parsed


def parse_gstr_monthly_summary_csv(content: bytes) -> list[dict[str, Any]]:
    raw_rows = _read_csv_rows(content, GSTR_SUMMARY_REQUIRED_HEADERS, "gstr_monthly_summary")
    parsed: list[dict[str, Any]] = []
    for idx, row in enumerate(raw_rows, start=1):
        return_period = _parse_return_period(row.get("return_period"), "gstr_monthly_summary", idx)
        parsed.append(
            {
                "return_period": return_period,
                "gstr3b_turnover": _parse_decimal(
                    row.get("gstr3b_turnover"), "gstr3b_turnover", "gstr_monthly_summary", idx
                ),
                "gstr2b_itc_available": _parse_decimal(
                    row.get("gstr2b_itc_available"), "gstr2b_itc_available", "gstr_monthly_summary", idx
                ),
                "gstr3b_itc_claimed": _parse_decimal(
                    row.get("gstr3b_itc_claimed"), "gstr3b_itc_claimed", "gstr_monthly_summary", idx
                ),
                "tax_paid_itc": _parse_decimal(
                    row.get("tax_paid_itc"), "tax_paid_itc", "gstr_monthly_summary", idx
                ),
                "tax_paid_cash": _parse_decimal(
                    row.get("tax_paid_cash"), "tax_paid_cash", "gstr_monthly_summary", idx
                ),
                "due_date": _parse_date(row.get("due_date"), "due_date", "gstr_monthly_summary", idx),
                "actual_filing_date": _parse_date(
                    row.get("actual_filing_date"), "actual_filing_date", "gstr_monthly_summary", idx
                ),
            }
        )
    return parsed


def create_application(db: Session, payload: CreateApplicationRequest) -> CreateApplicationResponse:
    borrower_dict = payload.borrower.model_dump()
    borrower_dict["gstin"] = borrower_dict["gstin"].upper()
    borrower_dict["pan"] = borrower_dict["pan"].upper()

    app_dict = payload.application.model_dump()
    app_dict["requested_loan_amount"] = q2(app_dict["requested_loan_amount"])
    app_dict["sanctioned_od_limit"] = q2(app_dict["sanctioned_od_limit"])
    app_dict["opening_balance"] = q2(app_dict["opening_balance"])

    try:
        borrower_id, application_id = repository.create_borrower_and_application(
            db, borrower_dict, app_dict
        )
        db.commit()
    except Exception:
        db.rollback()
        raise

    return CreateApplicationResponse(application_id=application_id, borrower_id=borrower_id)


def get_application_summary(db: Session, application_id: UUID) -> ApplicationSummaryResponse:
    record = repository.get_application_with_summary(db, application_id)
    if record is None:
        raise ApplicationNotFoundError(f"Application {application_id} not found.")

    return ApplicationSummaryResponse(
        id=record["id"],
        borrower=BorrowerSummary(
            id=record["borrower_id"],
            legal_name=record["legal_name"],
            gstin=str(record["gstin"]).strip(),
            pan=str(record["pan"]).strip(),
            gst_status=record["gst_status"],
            registration_date=record["registration_date"],
            filing_frequency=record["filing_frequency"],
            industry=record["industry"],
            created_at=record["borrower_created_at"],
        ),
        requested_loan_amount=record["requested_loan_amount"],
        requested_tenure_months=record["requested_tenure_months"],
        account_type=record["account_type"],
        sanctioned_od_limit=record["sanctioned_od_limit"],
        opening_balance=record["opening_balance"],
        statement_start_date=record["statement_start_date"],
        statement_end_date=record["statement_end_date"],
        promoter_cibil_score=record["promoter_cibil_score"],
        max_dpd_12m=record["max_dpd_12m"],
        data_source=record["data_source"],
        consent_timestamp=record["consent_timestamp"],
        created_at=record["created_at"],
        counts=ApplicationRecordCounts(
            bank_transactions=record["bank_txn_count"],
            gstr1_sales=record["gstr1_count"],
            gstr_monthly_summary=record["gstr_summary_count"],
        ),
    )


def ingest_application_csvs(
    db: Session,
    application_id: UUID,
    bank_statement_bytes: bytes,
    gstr1_sales_bytes: bytes,
    gstr_monthly_summary_bytes: bytes,
) -> IngestResponse:
    app_record = repository.get_application_with_summary(db, application_id)
    if app_record is None:
        raise ApplicationNotFoundError(f"Application {application_id} not found.")

    bank_rows = parse_bank_statement_csv(bank_statement_bytes)
    gstr1_rows = parse_gstr1_sales_csv(gstr1_sales_bytes)
    summary_rows = parse_gstr_monthly_summary_csv(gstr_monthly_summary_bytes)

    tamper_detected, tamper_mismatches = check_running_balances(
        Decimal(str(app_record["opening_balance"])), bank_rows
    )
    tag_counts = dict(sorted(Counter(r["category"] for r in bank_rows).items()))

    try:
        bank_inserted = repository.bulk_insert_bank_transactions(db, application_id, bank_rows)
        gstr1_inserted = repository.bulk_insert_gstr1_sales(db, application_id, gstr1_rows)
        summary_inserted = repository.bulk_insert_gstr_monthly_summary(db, application_id, summary_rows)
        db.commit()
    except Exception:
        db.rollback()
        raise

    bank_stats = DatasetIngestStats(
        rows_parsed=len(bank_rows),
        rows_inserted=bank_inserted,
        rows_skipped_duplicate=len(bank_rows) - bank_inserted,
    )
    gstr1_stats = DatasetIngestStats(
        rows_parsed=len(gstr1_rows),
        rows_inserted=gstr1_inserted,
        rows_skipped_duplicate=len(gstr1_rows) - gstr1_inserted,
    )
    summary_stats = DatasetIngestStats(
        rows_parsed=len(summary_rows),
        rows_inserted=summary_inserted,
        rows_skipped_duplicate=len(summary_rows) - summary_inserted,
    )

    total_inserted = bank_stats.rows_inserted + gstr1_stats.rows_inserted + summary_stats.rows_inserted
    total_skipped = (
        bank_stats.rows_skipped_duplicate
        + gstr1_stats.rows_skipped_duplicate
        + summary_stats.rows_skipped_duplicate
    )

    return IngestResponse(
        application_id=application_id,
        rows_inserted=total_inserted,
        rows_skipped_duplicate=total_skipped,
        tamper_detected=tamper_detected,
        tamper_mismatches=tamper_mismatches,
        tag_counts=tag_counts,
        bank_transactions=bank_stats,
        gstr1_sales=gstr1_stats,
        gstr_monthly_summary=summary_stats,
    )
