"""Unit and integration tests for deterministic metrics, GST reconciliation, BRE, and underwriting API."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.config import load_default_policy
from app.db.repository import delete_application_and_orphan_borrower
from app.db.session import SessionLocal
from app.main import app
from app.schemas.underwriting import (
    BorrowerFacts,
    CashFlowMetrics,
    ComputedMetrics,
    GstReconciliationMetrics,
)
from app.services.bre import evaluate_rules
from app.services.metrics import (
    compute_business_vintage_months,
    compute_daily_closing_abb,
    compute_metrics,
    detect_circular_txn_pairs,
    safe_div,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
SYNTHETIC_ROOT = PROJECT_ROOT / "data" / "synthetic"


def test_safe_div_and_zero_denominator_metrics() -> None:
    assert safe_div(Decimal("100.00"), Decimal("0.00")) == Decimal("0.00")

    application = {
        "opening_balance": Decimal("0.00"),
        "statement_start_date": date(2026, 6, 1),
        "statement_end_date": date(2026, 6, 30),
        "account_type": "CURRENT",
        "sanctioned_od_limit": Decimal("0.00"),
        "requested_loan_amount": Decimal("100000.00"),
        "requested_tenure_months": 12,
        "registration_date": date(2024, 6, 1),
        "gst_status": "ACTIVE",
        "promoter_cibil_score": None,
        "max_dpd_12m": 0,
    }
    computed = compute_metrics(
        application=application,
        bank_transactions=[],
        gstr1_sales=[],
        gstr_monthly_summary=[],
        benchmark_annual_interest_rate_pct=Decimal("18.0"),
    )
    assert computed.cash_flow.statement_days == 30
    assert computed.cash_flow.average_bank_balance == Decimal("0.00")
    assert computed.cash_flow.emi_to_inflow_pct == Decimal("0.00")
    assert computed.cash_flow.cash_deposit_ratio_pct == Decimal("0.00")
    assert computed.gst.top_buyer_share_pct == Decimal("0.00")
    assert computed.gst.gst_bank_variance_pct == Decimal("0.00")
    assert computed.gst.itc_mismatch_pct == Decimal("0.00")
    assert computed.gst.cash_tax_ratio_pct == Decimal("0.00")
    assert computed.borrower.business_vintage_months == 24


def test_daily_closing_abb_carries_forward_zero_txn_days() -> None:
    # 4 calendar days: 2026-06-01..2026-06-04
    # Day 1: opening 100.00, no txn -> closing 100.00
    # Day 2: credit 200.00 -> closing 300.00
    # Day 3: no txn -> carries forward 300.00
    # Day 4: debit 100.00 -> closing 200.00
    # Daily closing average = (100 + 300 + 300 + 200) / 4 = 225.00
    # (Naive txn-row average would wrongly be (300 + 200) / 2 = 250.00!)
    abb, days = compute_daily_closing_abb(
        opening_balance=Decimal("100.00"),
        start_date=date(2026, 6, 1),
        end_date=date(2026, 6, 4),
        bank_transactions=[
            {"txn_date": date(2026, 6, 2), "running_balance": Decimal("300.00")},
            {"txn_date": date(2026, 6, 4), "running_balance": Decimal("200.00")},
        ],
    )
    assert days == 4
    assert abb == Decimal("225.00")


def test_circular_flow_and_self_transfer_excluded_from_adjusted_inflows() -> None:
    txns = [
        {
            "txn_date": date(2026, 6, 2),
            "narration": "RTGS/CR/REAL BUYER/INV01",
            "debit": Decimal("0.00"),
            "credit": Decimal("500000.00"),
            "running_balance": Decimal("600000.00"),
            "category": "OPERATING_INFLOW",
            "counterparty_name": "REAL BUYER",
            "is_bounce": False,
        },
        {
            "txn_date": date(2026, 6, 5),
            "narration": "IMPS/SELF TRF FROM OWN A/C",
            "debit": Decimal("0.00"),
            "credit": Decimal("200000.00"),
            "running_balance": Decimal("800000.00"),
            "category": "SELF_TRANSFER",
            "counterparty_name": None,
            "is_bounce": False,
        },
        {
            "txn_date": date(2026, 6, 10),
            "narration": "RTGS/DR/SHELL CO/ADVANCE",
            "debit": Decimal("300000.00"),
            "credit": Decimal("0.00"),
            "running_balance": Decimal("500000.00"),
            "category": "OPERATING_OUTFLOW",
            "counterparty_name": "SHELL CO",
            "is_bounce": False,
        },
        {
            "txn_date": date(2026, 6, 11),
            "narration": "RTGS/CR/SHELL CO/REFUND",
            "debit": Decimal("0.00"),
            "credit": Decimal("300000.00"),
            "running_balance": Decimal("800000.00"),
            "category": "OPERATING_INFLOW",
            "counterparty_name": "SHELL CO",
            "is_bounce": False,
        },
    ]

    pairs, indices, amount = detect_circular_txn_pairs(txns)
    assert pairs == 1
    assert indices == {2, 3}
    assert amount == Decimal("300000.00")

    application = {
        "opening_balance": Decimal("100000.00"),
        "statement_start_date": date(2026, 6, 1),
        "statement_end_date": date(2026, 6, 30),
        "account_type": "CURRENT",
        "sanctioned_od_limit": Decimal("0.00"),
        "requested_loan_amount": Decimal("500000.00"),
        "requested_tenure_months": 12,
        "registration_date": date(2022, 1, 1),
        "gst_status": "ACTIVE",
        "promoter_cibil_score": 760,
        "max_dpd_12m": 0,
    }
    computed = compute_metrics(application, txns, [], [], Decimal("18.0"))
    assert computed.cash_flow.total_operating_inflows == Decimal("1000000.00")
    assert computed.cash_flow.self_transfer_inflows == Decimal("200000.00")
    assert computed.cash_flow.circular_pair_count == 1
    assert computed.cash_flow.adjusted_operating_inflows == Decimal("500000.00")
    assert computed.cash_flow.adjusted_operating_outflows == Decimal("0.00")


def _sample_computed_metrics(**overrides) -> ComputedMetrics:
    cf = CashFlowMetrics(
        statement_days=183,
        statement_months=6,
        average_bank_balance=Decimal("900000.00"),
        proposed_emi=Decimal("100000.00"),
        abb_to_proposed_emi_ratio=Decimal("9.00"),
        od_utilization_pct=Decimal("0.00"),
        total_credits=Decimal("9000000.00"),
        total_debits=Decimal("8000000.00"),
        total_operating_inflows=Decimal("9000000.00"),
        total_operating_outflows=Decimal("8000000.00"),
        adjusted_operating_inflows=Decimal("9000000.00"),
        adjusted_operating_outflows=Decimal("8000000.00"),
        monthly_avg_operating_inflow=Decimal("1500000.00"),
        monthly_avg_operating_outflow=Decimal("1333333.33"),
        monthly_avg_adjusted_inflow=Decimal("1500000.00"),
        net_operating_cash_flow=Decimal("1000000.00"),
        inward_bounce_count=overrides.get("inward_bounce_count", 0),
        outward_bounce_count=0,
        total_emi_outflow=Decimal("300000.00"),
        monthly_avg_emi_outflow=Decimal("50000.00"),
        emi_to_inflow_pct=Decimal("10.00"),
        cash_deposit_total=Decimal("0.00"),
        cash_deposit_ratio_pct=Decimal("0.00"),
        self_transfer_count=0,
        self_transfer_inflows=Decimal("0.00"),
        self_transfer_outflows=Decimal("0.00"),
        circular_pair_count=overrides.get("circular_pair_count", 0),
        circular_flow_amount=Decimal("0.00"),
        balance_tamper_detected=overrides.get("balance_tamper_detected", False),
    )
    gst = GstReconciliationMetrics(
        gstr1_total_taxable_value=Decimal("9000000.00"),
        gstr3b_total_turnover=Decimal("9000000.00"),
        gstr2b_itc_available=Decimal("1000000.00"),
        gstr3b_itc_claimed=Decimal("990000.00"),
        tax_paid_itc=Decimal("990000.00"),
        tax_paid_cash=Decimal("600000.00"),
        top_buyer_name="Buyer A",
        top_buyer_gstin="27AABCD1122E1Z5",
        top_buyer_share_pct=overrides.get("top_buyer_share_pct", Decimal("20.00")),
        top_3_buyers_share_pct=Decimal("55.00"),
        gst_bank_variance_pct=Decimal("0.00"),
        itc_mismatch_pct=Decimal("-1.00"),
        cash_tax_ratio_pct=Decimal("37.74"),
        late_gst_filings_count=0,
    )
    br = BorrowerFacts(
        gst_status=overrides.get("gst_status", "ACTIVE"),
        business_vintage_months=48,
        promoter_cibil_score=overrides.get("promoter_cibil_score", 780),
        max_dpd_12m=0,
        account_type="CURRENT",
        sanctioned_od_limit=Decimal("0.00"),
        requested_loan_amount=Decimal("2000000.00"),
        requested_tenure_months=24,
    )
    return ComputedMetrics(cash_flow=cf, gst=gst, borrower=br)


def test_bre_verdict_precedence_pass_refer_fail() -> None:
    policy = load_default_policy()

    # All rules pass -> PASS
    decision, evals = evaluate_rules(_sample_computed_metrics(), policy)
    assert decision == "PASS"
    assert len(evals) == 16
    assert all(r.passed for r in evals)

    # Zero hard knockouts + soft flag -> REFER
    decision, evals = evaluate_rules(
        _sample_computed_metrics(top_buyer_share_pct=Decimal("48.00")), policy
    )
    assert decision == "REFER"
    failed_ids = {r.rule_id for r in evals if not r.passed}
    assert failed_ids == {"max_single_buyer_concentration_pct"}

    # Hard knockout + soft flag -> FAIL takes precedence over REFER
    decision, evals = evaluate_rules(
        _sample_computed_metrics(
            top_buyer_share_pct=Decimal("48.00"),
            inward_bounce_count=4,
            balance_tamper_detected=True,
        ),
        policy,
    )
    assert decision == "FAIL"
    hard_fails = {r.rule_id for r in evals if not r.passed and r.severity == "HARD_KNOCKOUT"}
    assert hard_fails == {"max_inward_bounces_6m", "balance_tamper_free"}


def test_business_vintage_month_boundary() -> None:
    assert compute_business_vintage_months(date(2024, 11, 30), date(2026, 11, 29)) == 23
    assert compute_business_vintage_months(date(2024, 11, 30), date(2026, 11, 30)) == 24


@pytest.mark.parametrize(
    ("profile", "expected_decision"),
    [
        ("healthy", "PASS"),
        ("concentrated", "REFER"),
        ("red_flag", "FAIL"),
    ],
)
def test_end_to_end_underwriting_for_all_synthetic_profiles(
    profile: str,
    expected_decision: str,
) -> None:
    """Ingest each synthetic company into Supabase, underwrite, verify runs, and clean up."""
    company_dir = SYNTHETIC_ROOT / profile
    meta = json.loads((company_dir / "metadata.json").read_text(encoding="utf-8"))
    payload = {
        "borrower": meta["borrower"],
        "application": meta["application"],
    }
    client = TestClient(app)
    created_app_id = None

    try:
        create_resp = client.post("/applications", json=payload)
        assert create_resp.status_code == 201, create_resp.text
        created_app_id = create_resp.json()["application_id"]

        # Underwriting before ingestion must fail with 400
        pre_resp = client.post(f"/applications/{created_app_id}/underwrite")
        assert pre_resp.status_code == 400

        # No runs yet -> /runs/latest returns 404
        no_run_resp = client.get(f"/applications/{created_app_id}/runs/latest")
        assert no_run_resp.status_code == 404

        # Unknown application -> 404
        assert client.post(f"/applications/{uuid4()}/underwrite").status_code == 404

        # Ingest synthetic CSVs
        files = {
            "bank_statement": (
                "bank_statement.csv",
                (company_dir / "bank_statement.csv").read_bytes(),
                "text/csv",
            ),
            "gstr1_sales": (
                "gstr1_sales.csv",
                (company_dir / "gstr1_sales.csv").read_bytes(),
                "text/csv",
            ),
            "gstr_monthly_summary": (
                "gstr_monthly_summary.csv",
                (company_dir / "gstr_monthly_summary.csv").read_bytes(),
                "text/csv",
            ),
        }
        ingest_resp = client.post(f"/applications/{created_app_id}/ingest", files=files)
        assert ingest_resp.status_code == 200, ingest_resp.text
        assert ingest_resp.json()["tamper_detected"] is False

        # Run underwriting
        uw_resp = client.post(f"/applications/{created_app_id}/underwrite")
        assert uw_resp.status_code == 200, uw_resp.text
        run = uw_resp.json()
        assert run["overall_decision"] == expected_decision
        assert run["policy_snapshot"]["policy_version"] == "v1.0-sme-unsecured"
        assert len(run["rule_flags"]) == 16

        # Profile-specific sanity assertions
        if profile == "healthy":
            assert all(flag["passed"] for flag in run["rule_flags"])
        elif profile == "concentrated":
            hard_fails = [f for f in run["rule_flags"] if not f["passed"] and f["severity"] == "HARD_KNOCKOUT"]
            soft_fails = [f for f in run["rule_flags"] if not f["passed"] and f["severity"] == "SOFT_FLAG"]
            assert hard_fails == []
            assert {f["rule_id"] for f in soft_fails} >= {
                "warn_inward_bounces_6m",
                "max_single_buyer_concentration_pct",
                "max_od_utilization_pct",
                "max_gst_bank_variance_pct",
            }
        elif profile == "red_flag":
            hard_fail_ids = {
                f["rule_id"] for f in run["rule_flags"] if not f["passed"] and f["severity"] == "HARD_KNOCKOUT"
            }
            assert "max_inward_bounces_6m" in hard_fail_ids
            assert run["computed_metrics"]["cash_flow"]["circular_pair_count"] >= 2
            assert Decimal(run["computed_metrics"]["gst"]["itc_mismatch_pct"]) > Decimal("15.00")

        # GET /runs and GET /runs/latest match persisted snapshot
        runs_resp = client.get(f"/applications/{created_app_id}/runs")
        assert runs_resp.status_code == 200, runs_resp.text
        runs = runs_resp.json()
        assert len(runs) == 1
        assert runs[0]["id"] == run["id"]

        latest_resp = client.get(f"/applications/{created_app_id}/runs/latest")
        assert latest_resp.status_code == 200, latest_resp.text
        assert latest_resp.json()["id"] == run["id"]
        assert latest_resp.json()["overall_decision"] == expected_decision
    finally:
        if created_app_id is not None:
            db = SessionLocal()
            try:
                delete_application_and_orphan_borrower(db, created_app_id)
            finally:
                db.close()
