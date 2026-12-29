"""Tests for deterministic synthetic SME dataset generation and accounting math."""

from __future__ import annotations

import csv
import json
import sys
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts.generate_synthetic import generate_all  # noqa: E402

ZERO = Decimal("0.00")
TWO_DP = Decimal("0.01")
EXPECTED_COMPANIES = ("healthy", "concentrated", "red_flag")
EXPECTED_FILES = (
    "metadata.json",
    "bank_statement.csv",
    "gstr1_sales.csv",
    "gstr_monthly_summary.csv",
)


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def _load_company(root: Path, name: str):
    folder = root / name
    meta = json.loads((folder / "metadata.json").read_text(encoding="utf-8"))
    bank = _read_csv(folder / "bank_statement.csv")
    gstr1 = _read_csv(folder / "gstr1_sales.csv")
    summary = _read_csv(folder / "gstr_monthly_summary.csv")
    return meta, bank, gstr1, summary


def _daily_closing_abb(opening_balance: Decimal, start: date, end: date, bank: list[dict[str, str]]) -> Decimal:
    closing_by_day: dict[date, Decimal] = {}
    for row in bank:
        closing_by_day[date.fromisoformat(row["txn_date"])] = Decimal(row["running_balance"])
    running = opening_balance
    total = ZERO
    days = 0
    curr = start
    while curr <= end:
        if curr in closing_by_day:
            running = closing_by_day[curr]
        total += running
        days += 1
        curr += timedelta(days=1)
    return (total / Decimal(days)).quantize(TWO_DP, rounding=ROUND_HALF_UP)


def _months_between(start: date, end: date) -> int:
    return (end.year - start.year) * 12 + (end.month - start.month)


def _top_buyer_share_pct(gstr1: list[dict[str, str]]) -> Decimal:
    by_buyer: dict[str, Decimal] = defaultdict(lambda: ZERO)
    total = ZERO
    for row in gstr1:
        val = Decimal(row["taxable_value"])
        by_buyer[row["buyer_gstin"]] += val
        total += val
    return (max(by_buyer.values()) * Decimal("100") / total).quantize(TWO_DP, rounding=ROUND_HALF_UP)


def _gst_bank_variance_pct(bank_credits: Decimal, gstr3b_turnover: Decimal) -> Decimal:
    return (abs(bank_credits - gstr3b_turnover) * Decimal("100") / gstr3b_turnover).quantize(
        TWO_DP, rounding=ROUND_HALF_UP
    )


def _proposed_emi(principal: Decimal, annual_rate_pct: Decimal, tenure_months: int) -> Decimal:
    r = annual_rate_pct / Decimal("1200")
    factor = (Decimal("1") + r) ** tenure_months
    emi = principal * r * factor / (factor - Decimal("1"))
    return emi.quantize(TWO_DP, rounding=ROUND_HALF_UP)


def _count_bounces(bank: list[dict[str, str]]) -> int:
    return sum(1 for r in bank if "RETURN" in r["narration"].upper() or "BOUNCE" in r["narration"].upper())


def _count_circular_pairs(bank: list[dict[str, str]]) -> int:
    debits = [(date.fromisoformat(r["txn_date"]), Decimal(r["debit"]), r["narration"]) for r in bank if Decimal(r["debit"]) > ZERO]
    credits = [(date.fromisoformat(r["txn_date"]), Decimal(r["credit"]), r["narration"]) for r in bank if Decimal(r["credit"]) > ZERO]
    used_credits: set[int] = set()
    pairs = 0
    for d_date, d_amt, d_narr in debits:
        if "SELF TRF" in d_narr.upper():
            continue
        for idx, (c_date, c_amt, c_narr) in enumerate(credits):
            if idx in used_credits or "SELF TRF" in c_narr.upper():
                continue
            if d_amt == c_amt and abs((c_date - d_date).days) <= 2:
                used_credits.add(idx)
                pairs += 1
                break
    return pairs


def test_generator_is_deterministic_and_creates_all_files(tmp_path: Path) -> None:
    run1 = tmp_path / "run1"
    run2 = tmp_path / "run2"
    generate_all(output_root=run1, seed=42)
    generate_all(output_root=run2, seed=42)

    for company in EXPECTED_COMPANIES:
        for filename in EXPECTED_FILES:
            p1 = run1 / company / filename
            p2 = run2 / company / filename
            assert p1.exists(), f"Missing {p1}"
            assert p1.read_bytes() == p2.read_bytes(), f"Non-deterministic output in {company}/{filename}"


def test_all_companies_have_valid_running_balance_math(tmp_path: Path) -> None:
    generate_all(output_root=tmp_path, seed=42)

    for company in EXPECTED_COMPANIES:
        meta, bank, gstr1, summary = _load_company(tmp_path, company)
        assert len(bank) > 30
        assert len(gstr1) >= 30
        assert len(summary) == 6

        balance = Decimal(meta["application"]["opening_balance"])
        for row in bank:
            debit = Decimal(row["debit"])
            credit = Decimal(row["credit"])
            running = Decimal(row["running_balance"])
            assert debit >= ZERO and credit >= ZERO
            assert not (debit > ZERO and credit > ZERO)
            balance = (balance - debit + credit).quantize(TWO_DP, rounding=ROUND_HALF_UP)
            assert running == balance, (
                f"{company}: running balance mismatch on {row['txn_date']} "
                f"({row['narration']}): expected {balance}, got {running}"
            )


def test_company_profiles_match_underwriting_targets(tmp_path: Path) -> None:
    generate_all(output_root=tmp_path, seed=42)

    # Company A — healthy (target PASS)
    h_meta, h_bank, h_gstr1, h_summary = _load_company(tmp_path, "healthy")
    assert h_meta["borrower"]["gst_status"] == "ACTIVE"
    assert _months_between(
        date.fromisoformat(h_meta["borrower"]["registration_date"]),
        date.fromisoformat(h_meta["application"]["statement_end_date"]),
    ) > 24
    assert h_meta["application"]["promoter_cibil_score"] == 780
    assert _count_bounces(h_bank) == 0
    assert _top_buyer_share_pct(h_gstr1) < Decimal("25.00")
    h_credits = sum((Decimal(r["credit"]) for r in h_bank), ZERO)
    h_turnover = sum((Decimal(r["gstr3b_turnover"]) for r in h_summary), ZERO)
    assert _gst_bank_variance_pct(h_credits, h_turnover) < Decimal("20.00")
    h_abb = _daily_closing_abb(
        Decimal(h_meta["application"]["opening_balance"]),
        date.fromisoformat(h_meta["application"]["statement_start_date"]),
        date.fromisoformat(h_meta["application"]["statement_end_date"]),
        h_bank,
    )
    h_emi = _proposed_emi(
        Decimal(h_meta["application"]["requested_loan_amount"]),
        Decimal("18.0"),
        int(h_meta["application"]["requested_tenure_months"]),
    )
    assert h_abb >= h_emi * Decimal("1.5")
    assert all(Decimal(r["running_balance"]) > ZERO for r in h_bank)

    # Company B — concentrated (target REFER, zero hard knockouts)
    c_meta, c_bank, c_gstr1, c_summary = _load_company(tmp_path, "concentrated")
    assert c_meta["borrower"]["gst_status"] == "ACTIVE"
    assert c_meta["application"]["promoter_cibil_score"] == 710
    assert c_meta["application"]["max_dpd_12m"] <= 30
    assert _count_bounces(c_bank) == 1
    assert _top_buyer_share_pct(c_gstr1) > Decimal("45.00")
    c_credits = sum((Decimal(r["credit"]) for r in c_bank), ZERO)
    c_turnover = sum((Decimal(r["gstr3b_turnover"]) for r in c_summary), ZERO)
    c_var = _gst_bank_variance_pct(c_credits, c_turnover)
    assert Decimal("20.00") <= c_var <= Decimal("32.00")
    c_abb = _daily_closing_abb(
        Decimal(c_meta["application"]["opening_balance"]),
        date.fromisoformat(c_meta["application"]["statement_start_date"]),
        date.fromisoformat(c_meta["application"]["statement_end_date"]),
        c_bank,
    )
    c_od_limit = Decimal(c_meta["application"]["sanctioned_od_limit"])
    c_od_util_pct = abs(c_abb) * Decimal("100") / c_od_limit
    assert c_od_util_pct > Decimal("85.00")
    assert all(abs(Decimal(r["running_balance"])) <= c_od_limit for r in c_bank)

    # Company C — red_flag (target FAIL)
    r_meta, r_bank, r_gstr1, r_summary = _load_company(tmp_path, "red_flag")
    assert _count_bounces(r_bank) >= 4
    assert any("SELF TRF" in r["narration"].upper() for r in r_bank)
    assert _count_circular_pairs(r_bank) >= 2
    r_credits = sum((Decimal(r["credit"]) for r in r_bank), ZERO)
    r_turnover = sum((Decimal(r["gstr3b_turnover"]) for r in r_summary), ZERO)
    assert _gst_bank_variance_pct(r_credits, r_turnover) > Decimal("30.00")
    r_2b = sum((Decimal(r["gstr2b_itc_available"]) for r in r_summary), ZERO)
    r_3b_itc = sum((Decimal(r["gstr3b_itc_claimed"]) for r in r_summary), ZERO)
    itc_excess_pct = (r_3b_itc - r_2b) * Decimal("100") / r_2b
    assert itc_excess_pct > Decimal("15.00")
