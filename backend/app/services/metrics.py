"""Pure deterministic cash-flow and GST reconciliation metrics service.

Strictly free of DB sessions, SQL, LLM calls, FastAPI imports, and Python float arithmetic.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from app.schemas.underwriting import (
    BorrowerFacts,
    CashFlowMetrics,
    ComputedMetrics,
    GstReconciliationMetrics,
)
from app.services.ingestion import check_running_balances

ZERO = Decimal("0.00")
ONE = Decimal("1")
HUNDRED = Decimal("100")
TWO_DP = Decimal("0.01")


def q2(value: Decimal) -> Decimal:
    return value.quantize(TWO_DP, rounding=ROUND_HALF_UP)


def to_decimal(value: Any) -> Decimal:
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def safe_div(numerator: Decimal, denominator: Decimal) -> Decimal:
    if denominator == ZERO:
        return ZERO
    return numerator / denominator


def compute_proposed_emi(
    principal: Decimal,
    annual_rate_pct: Decimal,
    tenure_months: int,
) -> Decimal:
    """Compute monthly reducing-balance EMI using exact Decimal arithmetic."""
    if principal <= ZERO or tenure_months <= 0:
        return ZERO
    if annual_rate_pct <= ZERO:
        return q2(principal / Decimal(tenure_months))
    monthly_rate = annual_rate_pct / Decimal("1200")
    growth = (ONE + monthly_rate) ** tenure_months
    return q2(principal * monthly_rate * growth / (growth - ONE))


def compute_business_vintage_months(registration_date: date, as_of_date: date) -> int:
    """Compute completed calendar months between GST registration date and statement end date."""
    if as_of_date < registration_date:
        return 0
    months = (as_of_date.year - registration_date.year) * 12 + (
        as_of_date.month - registration_date.month
    )
    if as_of_date.day < registration_date.day:
        months -= 1
    return max(0, months)


def compute_statement_months(start_date: date, end_date: date) -> int:
    if end_date < start_date:
        return 1
    return (end_date.year - start_date.year) * 12 + (end_date.month - start_date.month) + 1


def compute_daily_closing_abb(
    opening_balance: Decimal,
    start_date: date,
    end_date: date,
    bank_transactions: list[dict[str, Any]],
) -> tuple[Decimal, int]:
    """Average daily closing balances across every calendar day in [start_date, end_date].

    Prior closing balance is carried forward on zero-transaction days (never averages txn rows).
    """
    if end_date < start_date:
        return q2(opening_balance), 0

    closing_by_day: dict[date, Decimal] = {}
    for txn in bank_transactions:
        txn_date: date = txn["txn_date"]
        closing_by_day[txn_date] = q2(to_decimal(txn["running_balance"]))

    current_balance = q2(opening_balance)
    running_sum = ZERO
    num_days = 0
    cursor = start_date
    while cursor <= end_date:
        if cursor in closing_by_day:
            current_balance = closing_by_day[cursor]
        running_sum += current_balance
        num_days += 1
        cursor += timedelta(days=1)

    return q2(safe_div(running_sum, Decimal(num_days))), num_days


def detect_circular_txn_pairs(
    bank_transactions: list[dict[str, Any]],
    max_day_gap: int = 2,
) -> tuple[int, set[int], Decimal]:
    """Identify same-amount opposite-direction transaction pairs within max_day_gap days.

    Excludes SELF_TRANSFER and bounce rows. When both legs have extracted counterparty names,
    requires case-insensitive equality to avoid matching unrelated equal-amount payments.
    """
    debit_indices: list[int] = []
    credit_indices: list[int] = []
    for idx, txn in enumerate(bank_transactions):
        cat = str(txn.get("category", "")).upper()
        if cat == "SELF_TRANSFER" or bool(txn.get("is_bounce", False)):
            continue
        if to_decimal(txn["debit"]) > ZERO:
            debit_indices.append(idx)
        elif to_decimal(txn["credit"]) > ZERO:
            credit_indices.append(idx)

    matched_indices: set[int] = set()
    used_credits: set[int] = set()
    pair_count = 0
    circular_amount = ZERO

    for d_idx in debit_indices:
        d_txn = bank_transactions[d_idx]
        d_amt = q2(to_decimal(d_txn["debit"]))
        d_date: date = d_txn["txn_date"]
        d_cp = (d_txn.get("counterparty_name") or "").strip().upper() or None

        for c_idx in credit_indices:
            if c_idx in used_credits:
                continue
            c_txn = bank_transactions[c_idx]
            c_amt = q2(to_decimal(c_txn["credit"]))
            if d_amt != c_amt:
                continue
            c_date: date = c_txn["txn_date"]
            if abs((c_date - d_date).days) > max_day_gap:
                continue
            c_cp = (c_txn.get("counterparty_name") or "").strip().upper() or None
            if d_cp and c_cp and d_cp != c_cp:
                continue

            used_credits.add(c_idx)
            matched_indices.add(d_idx)
            matched_indices.add(c_idx)
            pair_count += 1
            circular_amount += d_amt
            break

    return pair_count, matched_indices, q2(circular_amount)


def compute_cash_flow_metrics(
    application: dict[str, Any],
    bank_transactions: list[dict[str, Any]],
    benchmark_annual_interest_rate_pct: Decimal,
) -> CashFlowMetrics:
    """Compute deterministic bank statement and cash-flow underwriting metrics."""
    opening_balance = q2(to_decimal(application["opening_balance"]))
    start_date: date = application["statement_start_date"]
    end_date: date = application["statement_end_date"]
    account_type = str(application["account_type"])
    sanctioned_od_limit = q2(to_decimal(application["sanctioned_od_limit"]))
    requested_amount = q2(to_decimal(application["requested_loan_amount"]))
    requested_tenure = int(application["requested_tenure_months"])

    normalized_rows = [
        {
            **txn,
            "_orig_idx": idx,
            "debit": q2(to_decimal(txn["debit"])),
            "credit": q2(to_decimal(txn["credit"])),
            "running_balance": q2(to_decimal(txn["running_balance"])),
        }
        for idx, txn in enumerate(bank_transactions, start=1)
    ]

    balance_tamper_detected, _ = check_running_balances(opening_balance, normalized_rows)
    abb, statement_days = compute_daily_closing_abb(
        opening_balance, start_date, end_date, normalized_rows
    )
    statement_months = compute_statement_months(start_date, end_date)
    months_dec = Decimal(statement_months)

    proposed_emi = compute_proposed_emi(
        requested_amount, benchmark_annual_interest_rate_pct, requested_tenure
    )

    if account_type == "CC_OD" and sanctioned_od_limit > ZERO:
        utilized_od = abs(min(abb, ZERO))
        od_utilization_pct = q2(safe_div(utilized_od * HUNDRED, sanctioned_od_limit))
        effective_liquidity = max(ZERO, sanctioned_od_limit + abb)
    else:
        od_utilization_pct = ZERO
        effective_liquidity = abb

    abb_to_proposed_emi_ratio = q2(safe_div(effective_liquidity, proposed_emi))

    circular_pair_count, circular_indices, circular_flow_amount = detect_circular_txn_pairs(
        normalized_rows
    )

    total_credits = ZERO
    total_debits = ZERO
    total_operating_inflows = ZERO
    total_operating_outflows = ZERO
    adjusted_operating_inflows = ZERO
    adjusted_operating_outflows = ZERO
    inward_bounce_count = 0
    outward_bounce_count = 0
    total_emi_outflow = ZERO
    cash_deposit_total = ZERO
    self_transfer_count = 0
    self_transfer_inflows = ZERO
    self_transfer_outflows = ZERO

    for idx, txn in enumerate(normalized_rows):
        debit: Decimal = txn["debit"]
        credit: Decimal = txn["credit"]
        cat = str(txn.get("category", "")).upper()
        is_bounce = bool(txn.get("is_bounce", False))

        total_credits += credit
        total_debits += debit

        if cat == "INWARD_BOUNCE":
            inward_bounce_count += 1
        elif cat == "OUTWARD_BOUNCE":
            outward_bounce_count += 1
        elif cat == "EMI_LOAN_REPAYMENT":
            total_emi_outflow += debit
        elif cat == "CASH_DEPOSIT":
            cash_deposit_total += credit
        elif cat == "SELF_TRANSFER":
            self_transfer_count += 1
            self_transfer_inflows += credit
            self_transfer_outflows += debit

        if not is_bounce:
            total_operating_inflows += credit
            total_operating_outflows += debit
            if cat != "SELF_TRANSFER" and idx not in circular_indices:
                adjusted_operating_inflows += credit
                adjusted_operating_outflows += debit

    monthly_avg_operating_inflow = q2(safe_div(total_operating_inflows, months_dec))
    monthly_avg_operating_outflow = q2(safe_div(total_operating_outflows, months_dec))
    monthly_avg_adjusted_inflow = q2(safe_div(adjusted_operating_inflows, months_dec))
    monthly_avg_emi_outflow = q2(safe_div(total_emi_outflow, months_dec))
    net_operating_cash_flow = q2(adjusted_operating_inflows - adjusted_operating_outflows)
    emi_to_inflow_pct = q2(
        safe_div((monthly_avg_emi_outflow + proposed_emi) * HUNDRED, monthly_avg_adjusted_inflow)
    )
    cash_deposit_ratio_pct = q2(safe_div(cash_deposit_total * HUNDRED, total_credits))

    return CashFlowMetrics(
        statement_days=statement_days,
        statement_months=statement_months,
        average_bank_balance=abb,
        proposed_emi=proposed_emi,
        abb_to_proposed_emi_ratio=abb_to_proposed_emi_ratio,
        od_utilization_pct=od_utilization_pct,
        total_credits=q2(total_credits),
        total_debits=q2(total_debits),
        total_operating_inflows=q2(total_operating_inflows),
        total_operating_outflows=q2(total_operating_outflows),
        adjusted_operating_inflows=q2(adjusted_operating_inflows),
        adjusted_operating_outflows=q2(adjusted_operating_outflows),
        monthly_avg_operating_inflow=monthly_avg_operating_inflow,
        monthly_avg_operating_outflow=monthly_avg_operating_outflow,
        monthly_avg_adjusted_inflow=monthly_avg_adjusted_inflow,
        net_operating_cash_flow=net_operating_cash_flow,
        inward_bounce_count=inward_bounce_count,
        outward_bounce_count=outward_bounce_count,
        total_emi_outflow=q2(total_emi_outflow),
        monthly_avg_emi_outflow=monthly_avg_emi_outflow,
        emi_to_inflow_pct=emi_to_inflow_pct,
        cash_deposit_total=q2(cash_deposit_total),
        cash_deposit_ratio_pct=cash_deposit_ratio_pct,
        self_transfer_count=self_transfer_count,
        self_transfer_inflows=q2(self_transfer_inflows),
        self_transfer_outflows=q2(self_transfer_outflows),
        circular_pair_count=circular_pair_count,
        circular_flow_amount=circular_flow_amount,
        balance_tamper_detected=balance_tamper_detected,
    )


def compute_gst_metrics(
    gstr1_sales: list[dict[str, Any]],
    gstr_monthly_summary: list[dict[str, Any]],
    adjusted_operating_inflows: Decimal,
) -> GstReconciliationMetrics:
    """Compute GSTR-1 buyer concentration and GSTR-2B/3B reconciliation metrics."""
    by_buyer_amount: dict[str, Decimal] = defaultdict(lambda: ZERO)
    buyer_names: dict[str, str] = {}
    gstr1_total = ZERO

    for row in gstr1_sales:
        gstin = str(row["buyer_gstin"]).strip()
        taxable = q2(to_decimal(row["taxable_value"]))
        by_buyer_amount[gstin] += taxable
        buyer_names[gstin] = str(row["buyer_name"]).strip()
        gstr1_total += taxable

    ranked_buyers = sorted(by_buyer_amount.items(), key=lambda item: item[1], reverse=True)
    if ranked_buyers and gstr1_total > ZERO:
        top_buyer_gstin, top_amount = ranked_buyers[0]
        top_buyer_name = buyer_names[top_buyer_gstin]
        top_buyer_share_pct = q2(safe_div(top_amount * HUNDRED, gstr1_total))
        top_3_amount = sum((amt for _, amt in ranked_buyers[:3]), ZERO)
        top_3_buyers_share_pct = q2(safe_div(top_3_amount * HUNDRED, gstr1_total))
    else:
        top_buyer_gstin = None
        top_buyer_name = None
        top_buyer_share_pct = ZERO
        top_3_buyers_share_pct = ZERO

    gstr3b_total = sum((q2(to_decimal(r["gstr3b_turnover"])) for r in gstr_monthly_summary), ZERO)
    gstr2b_itc = sum((q2(to_decimal(r["gstr2b_itc_available"])) for r in gstr_monthly_summary), ZERO)
    gstr3b_itc = sum((q2(to_decimal(r["gstr3b_itc_claimed"])) for r in gstr_monthly_summary), ZERO)
    tax_paid_itc = sum((q2(to_decimal(r["tax_paid_itc"])) for r in gstr_monthly_summary), ZERO)
    tax_paid_cash = sum((q2(to_decimal(r["tax_paid_cash"])) for r in gstr_monthly_summary), ZERO)
    late_filings = sum(
        1 for r in gstr_monthly_summary if r["actual_filing_date"] > r["due_date"]
    )

    gst_bank_variance_pct = q2(
        safe_div(abs(adjusted_operating_inflows - gstr3b_total) * HUNDRED, gstr3b_total)
    )
    itc_mismatch_pct = q2(safe_div((gstr3b_itc - gstr2b_itc) * HUNDRED, gstr2b_itc))
    total_tax_paid = tax_paid_cash + tax_paid_itc
    cash_tax_ratio_pct = q2(safe_div(tax_paid_cash * HUNDRED, total_tax_paid))

    return GstReconciliationMetrics(
        gstr1_total_taxable_value=q2(gstr1_total),
        gstr3b_total_turnover=q2(gstr3b_total),
        gstr2b_itc_available=q2(gstr2b_itc),
        gstr3b_itc_claimed=q2(gstr3b_itc),
        tax_paid_itc=q2(tax_paid_itc),
        tax_paid_cash=q2(tax_paid_cash),
        top_buyer_name=top_buyer_name,
        top_buyer_gstin=top_buyer_gstin,
        top_buyer_share_pct=top_buyer_share_pct,
        top_3_buyers_share_pct=top_3_buyers_share_pct,
        gst_bank_variance_pct=gst_bank_variance_pct,
        itc_mismatch_pct=itc_mismatch_pct,
        cash_tax_ratio_pct=cash_tax_ratio_pct,
        late_gst_filings_count=late_filings,
    )


def compute_metrics(
    application: dict[str, Any],
    bank_transactions: list[dict[str, Any]],
    gstr1_sales: list[dict[str, Any]],
    gstr_monthly_summary: list[dict[str, Any]],
    benchmark_annual_interest_rate_pct: Decimal,
) -> ComputedMetrics:
    """Compute all deterministic cash-flow, GST reconciliation, and borrower facts."""
    cash_flow = compute_cash_flow_metrics(
        application=application,
        bank_transactions=bank_transactions,
        benchmark_annual_interest_rate_pct=to_decimal(benchmark_annual_interest_rate_pct),
    )
    gst = compute_gst_metrics(
        gstr1_sales=gstr1_sales,
        gstr_monthly_summary=gstr_monthly_summary,
        adjusted_operating_inflows=cash_flow.adjusted_operating_inflows,
    )
    vintage_months = compute_business_vintage_months(
        registration_date=application["registration_date"],
        as_of_date=application["statement_end_date"],
    )
    borrower = BorrowerFacts(
        gst_status=str(application["gst_status"]).strip(),  # type: ignore[arg-type]
        business_vintage_months=vintage_months,
        promoter_cibil_score=application.get("promoter_cibil_score"),
        max_dpd_12m=int(application.get("max_dpd_12m") or 0),
        account_type=str(application["account_type"]).strip(),  # type: ignore[arg-type]
        sanctioned_od_limit=q2(to_decimal(application["sanctioned_od_limit"])),
        requested_loan_amount=q2(to_decimal(application["requested_loan_amount"])),
        requested_tenure_months=int(application["requested_tenure_months"]),
    )
    return ComputedMetrics(cash_flow=cash_flow, gst=gst, borrower=borrower)
