"""Pydantic v2 schemas for deterministic underwriting metrics, BRE evaluations, and runs."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field


class CashFlowMetrics(BaseModel):
    statement_days: int = Field(..., ge=0)
    statement_months: int = Field(..., ge=1)
    average_bank_balance: Decimal
    proposed_emi: Decimal
    abb_to_proposed_emi_ratio: Decimal
    od_utilization_pct: Decimal
    total_credits: Decimal
    total_debits: Decimal
    total_operating_inflows: Decimal
    total_operating_outflows: Decimal
    adjusted_operating_inflows: Decimal
    adjusted_operating_outflows: Decimal
    monthly_avg_operating_inflow: Decimal
    monthly_avg_operating_outflow: Decimal
    monthly_avg_adjusted_inflow: Decimal
    net_operating_cash_flow: Decimal
    inward_bounce_count: int = Field(..., ge=0)
    outward_bounce_count: int = Field(..., ge=0)
    total_emi_outflow: Decimal
    monthly_avg_emi_outflow: Decimal
    emi_to_inflow_pct: Decimal
    cash_deposit_total: Decimal
    cash_deposit_ratio_pct: Decimal
    self_transfer_count: int = Field(..., ge=0)
    self_transfer_inflows: Decimal
    self_transfer_outflows: Decimal
    circular_pair_count: int = Field(..., ge=0)
    circular_flow_amount: Decimal
    balance_tamper_detected: bool


class GstReconciliationMetrics(BaseModel):
    gstr1_total_taxable_value: Decimal
    gstr3b_total_turnover: Decimal
    gstr2b_itc_available: Decimal
    gstr3b_itc_claimed: Decimal
    tax_paid_itc: Decimal
    tax_paid_cash: Decimal
    top_buyer_name: str | None = None
    top_buyer_gstin: str | None = None
    top_buyer_share_pct: Decimal
    top_3_buyers_share_pct: Decimal
    gst_bank_variance_pct: Decimal
    itc_mismatch_pct: Decimal
    cash_tax_ratio_pct: Decimal
    late_gst_filings_count: int = Field(..., ge=0)


class BorrowerFacts(BaseModel):
    gst_status: Literal["ACTIVE", "SUSPENDED", "CANCELLED"]
    business_vintage_months: int = Field(..., ge=0)
    promoter_cibil_score: int | None = None
    max_dpd_12m: int = Field(..., ge=0)
    account_type: Literal["CURRENT", "CC_OD"]
    sanctioned_od_limit: Decimal
    requested_loan_amount: Decimal
    requested_tenure_months: int = Field(..., gt=0)


class ComputedMetrics(BaseModel):
    cash_flow: CashFlowMetrics
    gst: GstReconciliationMetrics
    borrower: BorrowerFacts


class RuleEvaluation(BaseModel):
    rule_id: str
    severity: Literal["HARD_KNOCKOUT", "SOFT_FLAG"]
    passed: bool
    actual_value: str
    threshold: str
    reason: str


class UnderwritingRunResponse(BaseModel):
    id: UUID
    application_id: UUID
    policy_snapshot: dict[str, Any]
    computed_metrics: ComputedMetrics
    rule_flags: list[RuleEvaluation]
    overall_decision: Literal["PASS", "REFER", "FAIL"]
    cam_memo: dict[str, Any] | None = None
    llm_model: str | None = None
    prompt_version: str | None = None
    created_at: datetime
