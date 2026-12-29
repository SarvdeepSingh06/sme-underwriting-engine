"""Deterministic Business Rules Engine (BRE) driven strictly by policy JSON.

Zero hardcoded risk thresholds, zero DB calls, zero FastAPI imports, zero LLM calls.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Literal

from app.schemas.underwriting import ComputedMetrics, RuleEvaluation


def _dec(value: Any) -> Decimal:
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def evaluate_rules(
    metrics: ComputedMetrics,
    policy: dict[str, Any],
) -> tuple[Literal["PASS", "REFER", "FAIL"], list[RuleEvaluation]]:
    """Evaluate every policy rule and return (overall_decision, evaluations).

    Precedence: any failed HARD_KNOCKOUT -> FAIL; else any failed SOFT_FLAG -> REFER; else PASS.
    """
    hk = policy["hard_knockouts"]
    rt = policy["refer_thresholds"]

    cf = metrics.cash_flow
    gst = metrics.gst
    br = metrics.borrower

    evaluations: list[RuleEvaluation] = []

    # --- HARD KNOCKOUTS ---
    if hk["require_active_gst_status"]:
        gst_ok = br.gst_status == "ACTIVE"
        evaluations.append(
            RuleEvaluation(
                rule_id="gst_status_active",
                severity="HARD_KNOCKOUT",
                passed=gst_ok,
                actual_value=br.gst_status,
                threshold="ACTIVE",
                reason="GST registration is active."
                if gst_ok
                else f"GST status is {br.gst_status}; active registration is required.",
            )
        )

    allow_tamper = bool(hk["allow_balance_tamper"])
    tamper_ok = allow_tamper or not cf.balance_tamper_detected
    evaluations.append(
        RuleEvaluation(
            rule_id="balance_tamper_free",
            severity="HARD_KNOCKOUT",
            passed=tamper_ok,
            actual_value=str(cf.balance_tamper_detected),
            threshold=str(allow_tamper),
            reason="Bank statement running balances reconcile cleanly."
            if tamper_ok
            else "Running-balance mismatch detected in bank statement.",
        )
    )

    min_vintage = int(hk["min_business_vintage_months"])
    vintage_ok = br.business_vintage_months >= min_vintage
    evaluations.append(
        RuleEvaluation(
            rule_id="min_business_vintage_months",
            severity="HARD_KNOCKOUT",
            passed=vintage_ok,
            actual_value=str(br.business_vintage_months),
            threshold=f">= {min_vintage}",
            reason=f"Business vintage ({br.business_vintage_months}m) meets minimum ({min_vintage}m)."
            if vintage_ok
            else f"Business vintage ({br.business_vintage_months}m) is below minimum ({min_vintage}m).",
        )
    )

    max_bounces = int(hk["max_inward_bounces_6m"])
    bounces_ok = cf.inward_bounce_count <= max_bounces
    evaluations.append(
        RuleEvaluation(
            rule_id="max_inward_bounces_6m",
            severity="HARD_KNOCKOUT",
            passed=bounces_ok,
            actual_value=str(cf.inward_bounce_count),
            threshold=f"<= {max_bounces}",
            reason=f"Inward bounces ({cf.inward_bounce_count}) within hard limit ({max_bounces})."
            if bounces_ok
            else f"Inward bounces ({cf.inward_bounce_count}) exceed hard limit ({max_bounces}).",
        )
    )

    min_cibil = int(hk["min_promoter_cibil"])
    if br.promoter_cibil_score is None:
        evaluations.append(
            RuleEvaluation(
                rule_id="min_promoter_cibil",
                severity="HARD_KNOCKOUT",
                passed=True,
                actual_value="NOT_PROVIDED",
                threshold=f">= {min_cibil}",
                reason="Promoter CIBIL score not provided; rule skipped.",
            )
        )
    else:
        cibil_ok = br.promoter_cibil_score >= min_cibil
        evaluations.append(
            RuleEvaluation(
                rule_id="min_promoter_cibil",
                severity="HARD_KNOCKOUT",
                passed=cibil_ok,
                actual_value=str(br.promoter_cibil_score),
                threshold=f">= {min_cibil}",
                reason=f"Promoter CIBIL ({br.promoter_cibil_score}) meets minimum ({min_cibil})."
                if cibil_ok
                else f"Promoter CIBIL ({br.promoter_cibil_score}) is below minimum ({min_cibil}).",
            )
        )

    max_dpd = int(hk["max_dpd_12m"])
    dpd_ok = br.max_dpd_12m <= max_dpd
    evaluations.append(
        RuleEvaluation(
            rule_id="max_dpd_12m",
            severity="HARD_KNOCKOUT",
            passed=dpd_ok,
            actual_value=str(br.max_dpd_12m),
            threshold=f"<= {max_dpd}",
            reason=f"Max 12m DPD ({br.max_dpd_12m}) within limit ({max_dpd})."
            if dpd_ok
            else f"Max 12m DPD ({br.max_dpd_12m}) exceeds limit ({max_dpd}).",
        )
    )

    # --- SOFT FLAGS (REFER) ---
    warn_bounces = int(rt["warn_inward_bounces_6m"])
    warn_bounces_ok = cf.inward_bounce_count < warn_bounces
    evaluations.append(
        RuleEvaluation(
            rule_id="warn_inward_bounces_6m",
            severity="SOFT_FLAG",
            passed=warn_bounces_ok,
            actual_value=str(cf.inward_bounce_count),
            threshold=f"< {warn_bounces}",
            reason="Zero inward bounces in the statement window."
            if warn_bounces_ok
            else f"Inward bounces ({cf.inward_bounce_count}) reached warning level ({warn_bounces}).",
        )
    )

    min_abb_ratio = _dec(rt["min_abb_to_proposed_emi_ratio"])
    abb_ok = cf.abb_to_proposed_emi_ratio >= min_abb_ratio
    evaluations.append(
        RuleEvaluation(
            rule_id="min_abb_to_proposed_emi_ratio",
            severity="SOFT_FLAG",
            passed=abb_ok,
            actual_value=f"{cf.abb_to_proposed_emi_ratio:.2f}",
            threshold=f">= {min_abb_ratio}",
            reason=f"ABB/liquidity coverage ratio ({cf.abb_to_proposed_emi_ratio:.2f}x) meets minimum ({min_abb_ratio}x)."
            if abb_ok
            else f"ABB/liquidity coverage ratio ({cf.abb_to_proposed_emi_ratio:.2f}x) is below minimum ({min_abb_ratio}x).",
        )
    )

    max_emi_pct = _dec(rt["max_emi_to_inflow_pct"])
    emi_ok = cf.emi_to_inflow_pct <= max_emi_pct
    evaluations.append(
        RuleEvaluation(
            rule_id="max_emi_to_inflow_pct",
            severity="SOFT_FLAG",
            passed=emi_ok,
            actual_value=f"{cf.emi_to_inflow_pct:.2f}%",
            threshold=f"<= {max_emi_pct}%",
            reason=f"Total EMI-to-inflow ratio ({cf.emi_to_inflow_pct:.2f}%) within limit ({max_emi_pct}%)."
            if emi_ok
            else f"Total EMI-to-inflow ratio ({cf.emi_to_inflow_pct:.2f}%) exceeds limit ({max_emi_pct}%).",
        )
    )

    max_var_pct = _dec(rt["max_gst_bank_variance_pct"])
    var_ok = gst.gst_bank_variance_pct <= max_var_pct
    evaluations.append(
        RuleEvaluation(
            rule_id="max_gst_bank_variance_pct",
            severity="SOFT_FLAG",
            passed=var_ok,
            actual_value=f"{gst.gst_bank_variance_pct:.2f}%",
            threshold=f"<= {max_var_pct}%",
            reason=f"GST-vs-bank variance ({gst.gst_bank_variance_pct:.2f}%) within limit ({max_var_pct}%)."
            if var_ok
            else f"GST-vs-bank variance ({gst.gst_bank_variance_pct:.2f}%) exceeds limit ({max_var_pct}%).",
        )
    )

    max_buyer_pct = _dec(rt["max_single_buyer_concentration_pct"])
    buyer_ok = gst.top_buyer_share_pct <= max_buyer_pct
    evaluations.append(
        RuleEvaluation(
            rule_id="max_single_buyer_concentration_pct",
            severity="SOFT_FLAG",
            passed=buyer_ok,
            actual_value=f"{gst.top_buyer_share_pct:.2f}%",
            threshold=f"<= {max_buyer_pct}%",
            reason=f"Top buyer share ({gst.top_buyer_share_pct:.2f}%) within limit ({max_buyer_pct}%)."
            if buyer_ok
            else f"Top buyer concentration ({gst.top_buyer_share_pct:.2f}%) exceeds limit ({max_buyer_pct}%).",
        )
    )

    max_itc_excess = _dec(rt["max_itc_excess_over_2b_pct"])
    itc_ok = gst.itc_mismatch_pct <= max_itc_excess
    evaluations.append(
        RuleEvaluation(
            rule_id="max_itc_excess_over_2b_pct",
            severity="SOFT_FLAG",
            passed=itc_ok,
            actual_value=f"{gst.itc_mismatch_pct:.2f}%",
            threshold=f"<= {max_itc_excess}%",
            reason=f"GSTR-3B vs 2B ITC variance ({gst.itc_mismatch_pct:.2f}%) within limit ({max_itc_excess}%)."
            if itc_ok
            else f"GSTR-3B ITC claimed exceeds 2B available by {gst.itc_mismatch_pct:.2f}% (limit {max_itc_excess}%).",
        )
    )

    min_cash_tax = _dec(rt["min_cash_tax_ratio_pct"])
    cash_tax_ok = gst.cash_tax_ratio_pct >= min_cash_tax
    evaluations.append(
        RuleEvaluation(
            rule_id="min_cash_tax_ratio_pct",
            severity="SOFT_FLAG",
            passed=cash_tax_ok,
            actual_value=f"{gst.cash_tax_ratio_pct:.2f}%",
            threshold=f">= {min_cash_tax}%",
            reason=f"Cash tax ratio ({gst.cash_tax_ratio_pct:.2f}%) meets minimum ({min_cash_tax}%)."
            if cash_tax_ok
            else f"Cash tax ratio ({gst.cash_tax_ratio_pct:.2f}%) is below minimum ({min_cash_tax}%).",
        )
    )

    max_late = int(rt["max_late_gst_filings_6m"])
    late_ok = gst.late_gst_filings_count <= max_late
    evaluations.append(
        RuleEvaluation(
            rule_id="max_late_gst_filings_6m",
            severity="SOFT_FLAG",
            passed=late_ok,
            actual_value=str(gst.late_gst_filings_count),
            threshold=f"<= {max_late}",
            reason=f"Late GST filings ({gst.late_gst_filings_count}) within limit ({max_late})."
            if late_ok
            else f"Late GST filings ({gst.late_gst_filings_count}) exceed limit ({max_late}).",
        )
    )

    max_od_util = _dec(rt["max_od_utilization_pct"])
    od_ok = cf.od_utilization_pct <= max_od_util
    evaluations.append(
        RuleEvaluation(
            rule_id="max_od_utilization_pct",
            severity="SOFT_FLAG",
            passed=od_ok,
            actual_value=f"{cf.od_utilization_pct:.2f}%",
            threshold=f"<= {max_od_util}%",
            reason=f"OD utilization ({cf.od_utilization_pct:.2f}%) within limit ({max_od_util}%)."
            if od_ok
            else f"OD utilization ({cf.od_utilization_pct:.2f}%) exceeds limit ({max_od_util}%).",
        )
    )

    max_circular = int(rt["max_circular_txn_pairs"])
    circular_ok = cf.circular_pair_count <= max_circular
    evaluations.append(
        RuleEvaluation(
            rule_id="max_circular_txn_pairs",
            severity="SOFT_FLAG",
            passed=circular_ok,
            actual_value=str(cf.circular_pair_count),
            threshold=f"<= {max_circular}",
            reason=f"Circular txn pairs ({cf.circular_pair_count}) within limit ({max_circular})."
            if circular_ok
            else f"Circular txn pairs ({cf.circular_pair_count}) exceed limit ({max_circular}).",
        )
    )

    has_hard_fail = any(not r.passed and r.severity == "HARD_KNOCKOUT" for r in evaluations)
    has_soft_fail = any(not r.passed and r.severity == "SOFT_FLAG" for r in evaluations)

    if has_hard_fail:
        decision: Literal["PASS", "REFER", "FAIL"] = "FAIL"
    elif has_soft_fail:
        decision = "REFER"
    else:
        decision = "PASS"

    return decision, evaluations
