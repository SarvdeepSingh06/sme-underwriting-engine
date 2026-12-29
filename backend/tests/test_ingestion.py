"""Unit and integration tests for regex tagging, tamper detection, deduplication, and ingestion API."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.db.repository import delete_application_and_orphan_borrower
from app.db.session import SessionLocal
from app.main import app
from app.services.ingestion import (
    InvalidCSVError,
    check_running_balances,
    compute_bank_row_hash,
    parse_bank_statement_csv,
)
from app.services.tagger import tag_narration

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
HEALTHY_DIR = PROJECT_ROOT / "data" / "synthetic" / "healthy"


@pytest.mark.parametrize(
    ("narration", "debit", "credit", "expected_cat", "expected_by", "expected_bounce"),
    [
        ("NACH/EMI RETURN - INSUFFICIENT FUNDS - AXIS BANK LOAN", Decimal("590.00"), Decimal("0.00"), "INWARD_BOUNCE", "REGEX", True),
        ("NACH RETURN - INSUFFICIENT FUNDS - ICICI LOAN EMI", Decimal("590.00"), Decimal("0.00"), "INWARD_BOUNCE", "REGEX", True),
        ("CHQ RETURN INWARD - FUNDS INSUFFICIENT - CHQ 441208", Decimal("590.00"), Decimal("0.00"), "INWARD_BOUNCE", "REGEX", True),
        ("OUTWARD CHQ RETURN - CLG 99201", Decimal("0.00"), Decimal("25000.00"), "OUTWARD_BOUNCE", "REGEX", True),
        ("IMPS/SELF TRF TO OWN A/C HDFC 4412", Decimal("210000.00"), Decimal("0.00"), "SELF_TRANSFER", "REGEX", False),
        ("IMPS/SELF TRF FROM OWN A/C HDFC 4412", Decimal("0.00"), Decimal("210000.00"), "SELF_TRANSFER", "REGEX", False),
        ("GST CHALLAN/CIN/27AABCK4512M1Z6/2026-06", Decimal("118085.76"), Decimal("0.00"), "GST_TAX_PAYMENT", "REGEX", False),
        ("NACH/DR/HDFC BANK MACHINERY LOAN EMI 2026-06", Decimal("65000.00"), Decimal("0.00"), "EMI_LOAN_REPAYMENT", "REGEX", False),
        ("NEFT/DR/STAFF SALARY PAYROLL 2026-06", Decimal("257000.00"), Decimal("0.00"), "SALARY_PAYROLL", "REGEX", False),
        ("NEFT/DR/SITE LABOUR WAGES 2026-06", Decimal("160000.00"), Decimal("0.00"), "SALARY_PAYROLL", "REGEX", False),
        ("CASH DEPOSIT AT CDM PUNE BRANCH", Decimal("0.00"), Decimal("50000.00"), "CASH_DEPOSIT", "REGEX", False),
        ("ATM WDL SELF CASH 1234", Decimal("20000.00"), Decimal("0.00"), "CASH_WITHDRAWAL", "REGEX", False),
        ("INT DEBIT/CC OD ACCOUNT INTEREST 2026-06", Decimal("24500.00"), Decimal("0.00"), "BANK_CHARGES_INTEREST", "REGEX", False),
        ("NEFT/DR/MAHARASHTRA STEEL CORP/RM PURCHASE 2026-06", Decimal("247000.00"), Decimal("0.00"), "OPERATING_OUTFLOW", "REGEX", False),
        ("RTGS/CR/DECCAN ENGINEERING WORKS/KPT/202606/001", Decimal("0.00"), Decimal("344596.11"), "OPERATING_INFLOW", "REGEX", False),
        ("UPI/26078841/SETL/607/009", Decimal("0.00"), Decimal("287095.26"), "UNCATEGORIZED", "UNSET", False),
    ],
)
def test_regex_tagger_categories(
    narration: str,
    debit: Decimal,
    credit: Decimal,
    expected_cat: str,
    expected_by: str,
    expected_bounce: bool,
) -> None:
    result = tag_narration(narration, debit, credit)
    assert result.category == expected_cat
    assert result.categorized_by == expected_by
    assert result.is_bounce is expected_bounce


def test_running_balance_tamper_check_clean_and_mutated() -> None:
    meta = json.loads((HEALTHY_DIR / "metadata.json").read_text(encoding="utf-8"))
    opening_balance = Decimal(meta["application"]["opening_balance"])
    bank_bytes = (HEALTHY_DIR / "bank_statement.csv").read_bytes()
    rows = parse_bank_statement_csv(bank_bytes)

    tamper_detected, mismatches = check_running_balances(opening_balance, rows)
    assert tamper_detected is False
    assert mismatches == []

    # Mutate row 5 (0-based index 4) running balance upward by Rs. 10,000.00
    original_val = rows[4]["running_balance"]
    rows[4]["running_balance"] = original_val + Decimal("10000.00")

    tamper_detected, mismatches = check_running_balances(opening_balance, rows)
    assert tamper_detected is True
    # Row 5 breaks upward by +10000.00, and row 6 breaks downward by -10000.00 when chaining from actual.
    assert len(mismatches) == 2
    first = mismatches[0]
    assert first.row_number == 5
    assert first.expected_balance == original_val
    assert first.actual_balance == original_val + Decimal("10000.00")
    assert first.delta == Decimal("10000.00")
    assert mismatches[1].row_number == 6
    assert mismatches[1].delta == Decimal("-10000.00")


def test_bank_row_hash_is_deterministic_and_normalizes_whitespace_case() -> None:
    h1 = compute_bank_row_hash(
        date(2026, 6, 4),
        "RTGS/CR/Deccan   Engineering/001",
        Decimal("0.00"),
        Decimal("1000.00"),
        Decimal("5000.00"),
    )
    h2 = compute_bank_row_hash(
        date(2026, 6, 4),
        "rtgs/cr/deccan engineering/001",
        Decimal("0"),
        Decimal("1000"),
        Decimal("5000.0"),
    )
    assert h1 == h2
    assert len(h1) == 64


def test_parse_bank_statement_rejects_missing_headers() -> None:
    bad_csv = b"date,desc,amt\n2026-06-01,test,100.00\n"
    with pytest.raises(InvalidCSVError, match="missing required column"):
        parse_bank_statement_csv(bad_csv)


def test_end_to_end_ingestion_idempotency_and_cleanup() -> None:
    """Integration test against live Supabase using data/synthetic/healthy/."""
    meta = json.loads((HEALTHY_DIR / "metadata.json").read_text(encoding="utf-8"))
    payload = {
        "borrower": meta["borrower"],
        "application": meta["application"],
    }
    bank_bytes = (HEALTHY_DIR / "bank_statement.csv").read_bytes()
    gstr1_bytes = (HEALTHY_DIR / "gstr1_sales.csv").read_bytes()
    summary_bytes = (HEALTHY_DIR / "gstr_monthly_summary.csv").read_bytes()

    client = TestClient(app)
    created_app_id = None

    try:
        # 1. Create borrower + application
        create_resp = client.post("/applications", json=payload)
        assert create_resp.status_code == 201, create_resp.text
        created = create_resp.json()
        created_app_id = created["application_id"]
        assert created["borrower_id"]

        # 2. Verify 404 for unknown application and 400 for malformed CSV
        missing_resp = client.get(f"/applications/{uuid4()}")
        assert missing_resp.status_code == 404

        bad_ingest = client.post(
            f"/applications/{created_app_id}/ingest",
            files={
                "bank_statement": ("bank.csv", b"bad,header\n1,2\n", "text/csv"),
                "gstr1_sales": ("gstr1.csv", gstr1_bytes, "text/csv"),
                "gstr_monthly_summary": ("summary.csv", summary_bytes, "text/csv"),
            },
        )
        assert bad_ingest.status_code == 400

        # 3. First upload inserts all rows cleanly with tamper_detected=False
        files = {
            "bank_statement": ("bank_statement.csv", bank_bytes, "text/csv"),
            "gstr1_sales": ("gstr1_sales.csv", gstr1_bytes, "text/csv"),
            "gstr_monthly_summary": ("gstr_monthly_summary.csv", summary_bytes, "text/csv"),
        }
        first_resp = client.post(f"/applications/{created_app_id}/ingest", files=files)
        assert first_resp.status_code == 200, first_resp.text
        first = first_resp.json()
        assert first["tamper_detected"] is False
        assert first["tamper_mismatches"] == []
        assert first["rows_inserted"] == 90 + 36 + 6
        assert first["rows_skipped_duplicate"] == 0
        assert first["bank_transactions"]["rows_inserted"] == 90
        assert first["gstr1_sales"]["rows_inserted"] == 36
        assert first["gstr_monthly_summary"]["rows_inserted"] == 6
        assert first["tag_counts"]["EMI_LOAN_REPAYMENT"] == 6
        assert first["tag_counts"]["GST_TAX_PAYMENT"] == 6
        assert first["tag_counts"]["UNCATEGORIZED"] == 2

        # 4. Immediate second upload is 100% idempotent
        second_resp = client.post(f"/applications/{created_app_id}/ingest", files=files)
        assert second_resp.status_code == 200, second_resp.text
        second = second_resp.json()
        assert second["rows_inserted"] == 0
        assert second["rows_skipped_duplicate"] == 90 + 36 + 6
        assert second["tamper_detected"] is False

        # 5. GET /applications/{id} reflects exact stored counts
        summary_resp = client.get(f"/applications/{created_app_id}")
        assert summary_resp.status_code == 200, summary_resp.text
        summary = summary_resp.json()
        assert summary["borrower"]["gstin"] == meta["borrower"]["gstin"]
        assert summary["counts"] == {
            "bank_transactions": 90,
            "gstr1_sales": 36,
            "gstr_monthly_summary": 6,
        }
    finally:
        if created_app_id is not None:
            db = SessionLocal()
            try:
                delete_application_and_orphan_borrower(db, created_app_id)
            finally:
                db.close()
