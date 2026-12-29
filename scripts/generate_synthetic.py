"""Deterministic synthetic Indian MSME dataset generator (Decimal-only math).

Generates 6 months (2026-06-01 to 2026-11-30) of realistic bank statements,
GSTR-1 invoice sales, GSTR-2B/3B monthly summaries, and borrower/application
metadata under data/synthetic/{healthy,concentrated,red_flag}/.

Run from repo root:
    python scripts/generate_synthetic.py
"""

from __future__ import annotations

import csv
import json
import random
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUTPUT_ROOT = PROJECT_ROOT / "data" / "synthetic"

TWO_DP = Decimal("0.01")
ZERO = Decimal("0.00")
GST_RATE = Decimal("0.18")

PERIODS: tuple[tuple[str, date, date, date], ...] = (
    ("2026-06", date(2026, 6, 1), date(2026, 6, 30), date(2026, 7, 20)),
    ("2026-07", date(2026, 7, 1), date(2026, 7, 31), date(2026, 8, 20)),
    ("2026-08", date(2026, 8, 1), date(2026, 8, 31), date(2026, 9, 20)),
    ("2026-09", date(2026, 9, 1), date(2026, 9, 30), date(2026, 10, 20)),
    ("2026-10", date(2026, 10, 1), date(2026, 10, 31), date(2026, 11, 20)),
    ("2026-11", date(2026, 11, 1), date(2026, 11, 30), date(2026, 12, 20)),
)

STATEMENT_START = PERIODS[0][1]
STATEMENT_END = PERIODS[-1][2]


def q2(value: Decimal) -> Decimal:
    """Quantize a Decimal monetary value to 2 decimal places."""
    return value.quantize(TWO_DP, rounding=ROUND_HALF_UP)


def d_pct(rng: random.Random, low_bps: int, high_bps: int) -> Decimal:
    """Pick a deterministic Decimal factor from integer basis points (no floats)."""
    return Decimal(rng.randint(low_bps, high_bps)) / Decimal("10000")


def d_amount(rng: random.Random, low_rupees: int, high_rupees: int, step: int = 500) -> Decimal:
    """Pick a deterministic Decimal amount in whole rupee increments."""
    choices_start = low_rupees // step
    choices_end = high_rupees // step
    return q2(Decimal(rng.randint(choices_start, choices_end) * step))


def fmt_dec(value: Decimal) -> str:
    return f"{q2(value):.2f}"


@dataclass(frozen=True)
class Buyer:
    name: str
    gstin: str
    share_bps: int  # basis points out of 10000


@dataclass(frozen=True)
class RawTxn:
    txn_date: date
    narration: str
    debit: Decimal = ZERO
    credit: Decimal = ZERO
    seq: int = 0


def _build_bank_rows(
    opening_balance: Decimal,
    txns: list[RawTxn],
) -> list[dict[str, str]]:
    """Sort transactions chronologically and compute exact Decimal running balances."""
    ordered = sorted(txns, key=lambda t: (t.txn_date, t.seq, t.narration))
    balance = q2(opening_balance)
    rows: list[dict[str, str]] = []
    for txn in ordered:
        debit = q2(txn.debit)
        credit = q2(txn.credit)
        if debit < ZERO or credit < ZERO:
            raise ValueError(f"Negative amount in transaction: {txn}")
        if debit > ZERO and credit > ZERO:
            raise ValueError(f"Transaction has both debit and credit: {txn}")
        balance = q2(balance - debit + credit)
        rows.append(
            {
                "txn_date": txn.txn_date.isoformat(),
                "narration": txn.narration,
                "debit": fmt_dec(debit),
                "credit": fmt_dec(credit),
                "running_balance": fmt_dec(balance),
            }
        )
    return rows


def _write_company_files(
    folder: Path,
    metadata: dict[str, Any],
    bank_rows: list[dict[str, str]],
    gstr1_rows: list[dict[str, str]],
    summary_rows: list[dict[str, str]],
) -> None:
    folder.mkdir(parents=True, exist_ok=True)

    (folder / "metadata.json").write_text(
        json.dumps(metadata, indent=2) + "\n",
        encoding="utf-8",
    )

    with (folder / "bank_statement.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=["txn_date", "narration", "debit", "credit", "running_balance"],
        )
        writer.writeheader()
        writer.writerows(bank_rows)

    with (folder / "gstr1_sales.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=[
                "return_period",
                "buyer_gstin",
                "buyer_name",
                "invoice_number",
                "invoice_date",
                "taxable_value",
                "tax_amount",
            ],
        )
        writer.writeheader()
        writer.writerows(gstr1_rows)

    with (folder / "gstr_monthly_summary.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=[
                "return_period",
                "gstr3b_turnover",
                "gstr2b_itc_available",
                "gstr3b_itc_claimed",
                "tax_paid_itc",
                "tax_paid_cash",
                "due_date",
                "actual_filing_date",
            ],
        )
        writer.writeheader()
        writer.writerows(summary_rows)


def _generate_gstr_for_month(
    rng: random.Random,
    inv_prefix: str,
    inv_counter: int,
    period: str,
    start_d: date,
    end_d: date,
    due_d: date,
    buyers: list[Buyer],
    target_turnover: Decimal,
    itc_2b_ratio: Decimal,
    itc_claim_over_2b_ratio: Decimal,
    filing_offset_days: int,
) -> tuple[list[dict[str, str]], dict[str, str], int]:
    """Generate invoice-level GSTR-1 rows and matching GSTR-2B/3B monthly summary."""
    gstr1_rows: list[dict[str, str]] = []
    allocated = ZERO
    days_in_month = (end_d - start_d).days + 1

    for idx, buyer in enumerate(buyers):
        if idx == len(buyers) - 1:
            taxable = q2(target_turnover - allocated)
        else:
            jitter = d_pct(rng, -120, 120)
            share = (Decimal(buyer.share_bps) / Decimal("10000")) + jitter
            taxable = q2(target_turnover * share)
            allocated = q2(allocated + taxable)

        tax_amt = q2(taxable * GST_RATE)
        inv_day = min(start_d.day + (idx * 4 + rng.randint(0, 2)), days_in_month)
        inv_date = date(start_d.year, start_d.month, inv_day)
        inv_counter += 1
        gstr1_rows.append(
            {
                "return_period": period,
                "buyer_gstin": buyer.gstin,
                "buyer_name": buyer.name,
                "invoice_number": f"{inv_prefix}/{period.replace('-', '')}/{inv_counter:03d}",
                "invoice_date": inv_date.isoformat(),
                "taxable_value": fmt_dec(taxable),
                "tax_amount": fmt_dec(tax_amt),
            }
        )

    actual_turnover = sum((Decimal(r["taxable_value"]) for r in gstr1_rows), ZERO)
    output_tax = sum((Decimal(r["tax_amount"]) for r in gstr1_rows), ZERO)

    gstr2b_itc = q2(output_tax * itc_2b_ratio)
    gstr3b_itc_claimed = q2(gstr2b_itc * itc_claim_over_2b_ratio)

    # Cap ITC utilized against output tax so tax_paid_cash stays realistic (>= 0)
    tax_paid_itc = min(gstr3b_itc_claimed, q2(output_tax * Decimal("0.985")))
    tax_paid_cash = q2(output_tax - tax_paid_itc)

    actual_filing_date = due_d + timedelta(days=filing_offset_days)
    summary_row = {
        "return_period": period,
        "gstr3b_turnover": fmt_dec(actual_turnover),
        "gstr2b_itc_available": fmt_dec(gstr2b_itc),
        "gstr3b_itc_claimed": fmt_dec(gstr3b_itc_claimed),
        "tax_paid_itc": fmt_dec(tax_paid_itc),
        "tax_paid_cash": fmt_dec(tax_paid_cash),
        "due_date": due_d.isoformat(),
        "actual_filing_date": actual_filing_date.isoformat(),
    }
    return gstr1_rows, summary_row, inv_counter


def generate_healthy(rng: random.Random, output_root: Path) -> None:
    """Company A — Target PASS."""
    opening_balance = Decimal("950000.00")
    buyers = [
        Buyer("Deccan Engineering Works", "27AABCD1122E1Z5", 2100),
        Buyer("Sahyadri Auto Components", "27AABCS3344F1Z2", 1900),
        Buyer("Narmada Industrial Drives", "24AABCN5566G1Z9", 1700),
        Buyer("Panchal Machine Tools LLP", "24AABCP7788H1Z1", 1600),
        Buyer("Coromandel Fasteners Pvt Ltd", "33AABCC9900J1Z4", 1400),
        Buyer("Kisan Agro Equipments", "29AABCK2211K1Z8", 1300),
    ]

    metadata = {
        "profile": "healthy",
        "expected_decision": "PASS",
        "borrower": {
            "legal_name": "Kaveri Precision Tools Pvt Ltd",
            "gstin": "27AABCK4512M1Z6",
            "pan": "AABCK4512M",
            "gst_status": "ACTIVE",
            "registration_date": "2021-04-15",
            "filing_frequency": "MONTHLY",
            "industry": "Precision Engineering & CNC Machining",
        },
        "application": {
            "requested_loan_amount": "2500000.00",
            "requested_tenure_months": 24,
            "account_type": "CURRENT",
            "sanctioned_od_limit": "0.00",
            "opening_balance": fmt_dec(opening_balance),
            "statement_start_date": STATEMENT_START.isoformat(),
            "statement_end_date": STATEMENT_END.isoformat(),
            "promoter_cibil_score": 780,
            "max_dpd_12m": 0,
            "data_source": "SYNTHETIC_SEED",
        },
    }

    base_turnovers = [
        Decimal("1520000.00"),
        Decimal("1580000.00"),
        Decimal("1610000.00"),
        Decimal("1550000.00"),
        Decimal("1640000.00"),
        Decimal("1590000.00"),
    ]
    vendors = [
        "MAHARASHTRA STEEL CORP",
        "BHARAT ALLOYS LLP",
        "APEX CUTTING FLUIDS",
        "WESTERN PACKAGING IND",
    ]

    gstr1_rows: list[dict[str, str]] = []
    summary_rows: list[dict[str, str]] = []
    txns: list[RawTxn] = []
    inv_counter = 0

    for m_idx, (period, start_d, end_d, due_d) in enumerate(PERIODS):
        month_rows, summary, inv_counter = _generate_gstr_for_month(
            rng=rng,
            inv_prefix="KPT",
            inv_counter=inv_counter,
            period=period,
            start_d=start_d,
            end_d=end_d,
            due_d=due_d,
            buyers=buyers,
            target_turnover=base_turnovers[m_idx],
            itc_2b_ratio=Decimal("0.58"),
            itc_claim_over_2b_ratio=Decimal("0.98"),
            filing_offset_days=-2,
        )
        gstr1_rows.extend(month_rows)
        summary_rows.append(summary)

        gstr3b_turnover = Decimal(summary["gstr3b_turnover"])
        tax_paid_cash = Decimal(summary["tax_paid_cash"])
        # Target bank inflows ~1.04x of GSTR-3B taxable turnover (closely aligned, <10% variance)
        month_inflow_target = q2(gstr3b_turnover * d_pct(rng, 10200, 10600))
        inflow_so_far = ZERO

        for b_idx, inv in enumerate(month_rows):
            if b_idx == len(month_rows) - 1:
                amt = q2(month_inflow_target - inflow_so_far)
            else:
                share = Decimal(inv["taxable_value"]) / gstr3b_turnover
                amt = q2(month_inflow_target * share)
                inflow_so_far = q2(inflow_so_far + amt)
            pay_date = min(date.fromisoformat(inv["invoice_date"]) + timedelta(days=3), end_d)
            rail = "RTGS" if amt >= Decimal("200000.00") else "NEFT"
            # Include one realistic ambiguous narration per quarter for LLM tagger testing
            if m_idx in (1, 4) and b_idx == 2:
                narration = f"UPI/{start_d.strftime('%y%m')}8841/SETL/{inv['invoice_number'][-7:]}"
            else:
                narration = f"{rail}/CR/{inv['buyer_name'].upper()}/{inv['invoice_number']}"
            txns.append(RawTxn(pay_date, narration, credit=amt, seq=10 + b_idx))

        # Operating outflows (kept slightly below inflows to maintain healthy growing ABB)
        txns.append(
            RawTxn(
                date(start_d.year, start_d.month, 3),
                f"NACH/DR/HDFC BANK MACHINERY LOAN EMI {period}",
                debit=Decimal("65000.00"),
                seq=20,
            )
        )
        txns.append(
            RawTxn(
                date(start_d.year, start_d.month, 5),
                f"NEFT/DR/FACTORY RENT PUNE INDUSTRIAL ESTATE {period}",
                debit=Decimal("95000.00"),
                seq=21,
            )
        )
        txns.append(
            RawTxn(
                date(start_d.year, start_d.month, 7),
                f"NEFT/DR/STAFF SALARY PAYROLL {period}",
                debit=d_amount(rng, 240000, 265000, step=1000),
                seq=22,
            )
        )
        txns.append(
            RawTxn(
                date(start_d.year, start_d.month, 12),
                f"IMPS/DR/MSEDCL ELECTRICITY BILL {period}",
                debit=d_amount(rng, 38000, 48000, step=500),
                seq=23,
            )
        )
        for v_idx, vendor in enumerate(vendors):
            v_day = 10 + v_idx * 5
            txns.append(
                RawTxn(
                    date(start_d.year, start_d.month, v_day),
                    f"NEFT/DR/{vendor}/RM PURCHASE {period}",
                    debit=d_amount(rng, 210000, 260000, step=1000),
                    seq=30 + v_idx,
                )
            )
        # GST cash challan payment aligned with previous/current summary
        txns.append(
            RawTxn(
                date(start_d.year, start_d.month, 18),
                f"GST CHALLAN/CIN/27AABCK4512M1Z6/{period}",
                debit=tax_paid_cash,
                seq=40,
            )
        )

    bank_rows = _build_bank_rows(opening_balance, txns)
    _write_company_files(output_root / "healthy", metadata, bank_rows, gstr1_rows, summary_rows)


def generate_concentrated(rng: random.Random, output_root: Path) -> None:
    """Company B — Target REFER (zero hard knockouts)."""
    sanctioned_od = Decimal("2500000.00")
    opening_balance = Decimal("-2320000.00")  # ~92.8% opening OD utilization

    buyers = [
        Buyer("Bharat Auto Ancillaries Ltd", "27AABCB8821D1Z3", 5200),  # >45% anchor buyer
        Buyer("Shakti Mouldings Pvt Ltd", "24AABCS2298K1Z7", 1500),
        Buyer("Kalyani Packaging Solutions", "27AABCK1144L1Z2", 1200),
        Buyer("Vardhman Plast Ind", "07AABCV6655M1Z6", 1100),
        Buyer("Omkar Polymer Traders", "29AABCO7711N1Z1", 1000),
    ]

    metadata = {
        "profile": "concentrated",
        "expected_decision": "REFER",
        "borrower": {
            "legal_name": "Shree Ganesh Polymers LLP",
            "gstin": "24ABGFS7821C1Z9",
            "pan": "ABGFS7821C",
            "gst_status": "ACTIVE",
            "registration_date": "2022-03-10",
            "filing_frequency": "MONTHLY",
            "industry": "Plastic Moulding & Industrial Packaging",
        },
        "application": {
            "requested_loan_amount": "2000000.00",
            "requested_tenure_months": 24,
            "account_type": "CC_OD",
            "sanctioned_od_limit": fmt_dec(sanctioned_od),
            "opening_balance": fmt_dec(opening_balance),
            "statement_start_date": STATEMENT_START.isoformat(),
            "statement_end_date": STATEMENT_END.isoformat(),
            "promoter_cibil_score": 710,
            "max_dpd_12m": 0,
            "data_source": "SYNTHETIC_SEED",
        },
    }

    base_turnovers = [
        Decimal("1380000.00"),
        Decimal("1420000.00"),
        Decimal("1360000.00"),
        Decimal("1440000.00"),
        Decimal("1400000.00"),
        Decimal("1410000.00"),
    ]
    vendors = [
        "GUJARAT PETROCHEMICALS",
        "RELIANCE POLYMER DIST",
        "SURAT RESIN SUPPLIERS",
    ]

    gstr1_rows: list[dict[str, str]] = []
    summary_rows: list[dict[str, str]] = []
    txns: list[RawTxn] = []
    inv_counter = 0

    for m_idx, (period, start_d, end_d, due_d) in enumerate(PERIODS):
        # 1 late filing out of 6 (<= max_late_gst_filings_6m=2)
        filing_offset = 4 if m_idx == 3 else -1
        month_rows, summary, inv_counter = _generate_gstr_for_month(
            rng=rng,
            inv_prefix="SGP",
            inv_counter=inv_counter,
            period=period,
            start_d=start_d,
            end_d=end_d,
            due_d=due_d,
            buyers=buyers,
            target_turnover=base_turnovers[m_idx],
            itc_2b_ratio=Decimal("0.62"),
            itc_claim_over_2b_ratio=Decimal("0.99"),
            filing_offset_days=filing_offset,
        )
        gstr1_rows.extend(month_rows)
        summary_rows.append(summary)

        gstr3b_turnover = Decimal(summary["gstr3b_turnover"])
        tax_paid_cash = Decimal(summary["tax_paid_cash"])
        # ~25% GST-vs-bank variance (bank inflows ~0.75x of GSTR-3B turnover)
        month_inflow_target = q2(gstr3b_turnover * d_pct(rng, 7350, 7650))
        inflow_so_far = ZERO

        for b_idx, inv in enumerate(month_rows):
            if b_idx == len(month_rows) - 1:
                amt = q2(month_inflow_target - inflow_so_far)
            else:
                share = Decimal(inv["taxable_value"]) / gstr3b_turnover
                amt = q2(month_inflow_target * share)
                inflow_so_far = q2(inflow_so_far + amt)
            pay_date = min(date.fromisoformat(inv["invoice_date"]) + timedelta(days=5), end_d)
            rail = "RTGS" if amt >= Decimal("200000.00") else "NEFT"
            txns.append(
                RawTxn(
                    pay_date,
                    f"{rail}/CR/{inv['buyer_name'].upper()}/{inv['invoice_number']}",
                    credit=amt,
                    seq=10 + b_idx,
                )
            )

        # Keep outflows tightly matched to inflows so CC/OD utilization stays elevated (~86%–95%)
        txns.append(
            RawTxn(
                date(start_d.year, start_d.month, 4),
                f"NACH/DR/ICICI BANK BUSINESS LOAN EMI {period}",
                debit=Decimal("58000.00"),
                seq=20,
            )
        )
        # Exactly 1 inward bounce in August 2026 (refer flag, zero hard knockout)
        if m_idx == 2:
            txns.append(
                RawTxn(
                    date(start_d.year, start_d.month, 6),
                    "NACH RETURN - INSUFFICIENT FUNDS - ICICI LOAN EMI",
                    debit=Decimal("590.00"),
                    seq=21,
                )
            )

        txns.append(
            RawTxn(
                date(start_d.year, start_d.month, 8),
                f"NEFT/DR/FACTORY WAGES AND SALARY {period}",
                debit=d_amount(rng, 180000, 200000, step=1000),
                seq=22,
            )
        )
        txns.append(
            RawTxn(
                date(start_d.year, start_d.month, 15),
                f"INT DEBIT/CC OD ACCOUNT INTEREST {period}",
                debit=Decimal("24500.00"),
                seq=25,
            )
        )
        txns.append(
            RawTxn(
                date(start_d.year, start_d.month, 19),
                f"GST CHALLAN/CIN/24ABGFS7821C1Z9/{period}",
                debit=tax_paid_cash,
                seq=28,
            )
        )

        # Balance vendor payments so monthly net cash flow is near zero (OD stays ~88%–93% utilized)
        used_outflows = sum(
            (t.debit for t in txns if start_d <= t.txn_date <= end_d),
            ZERO,
        )
        remaining_budget = max(ZERO, q2(month_inflow_target - used_outflows + Decimal("5000.00")))
        v_alloc = ZERO
        for v_idx, vendor in enumerate(vendors):
            if v_idx == len(vendors) - 1:
                v_amt = q2(remaining_budget - v_alloc)
            else:
                v_amt = q2(remaining_budget / Decimal(len(vendors)))
                v_alloc = q2(v_alloc + v_amt)
            txns.append(
                RawTxn(
                    date(start_d.year, start_d.month, 11 + v_idx * 6),
                    f"NEFT/DR/{vendor}/GRANULES {period}",
                    debit=v_amt,
                    seq=30 + v_idx,
                )
            )

    bank_rows = _build_bank_rows(opening_balance, txns)
    _write_company_files(output_root / "concentrated", metadata, bank_rows, gstr1_rows, summary_rows)


def generate_red_flag(rng: random.Random, output_root: Path) -> None:
    """Company C — Target FAIL (4+ bounces, self/circular txns, GST mismatch, ITC excess)."""
    opening_balance = Decimal("260000.00")

    buyers = [
        Buyer("Apex Logistics LLP", "27AABCA9011P1Z4", 3400),
        Buyer("Vanguard Traders", "27AABCV3421Q1Z8", 2400),
        Buyer("Shree Om Enterprises", "27AABCS8871R1Z2", 1800),
        Buyer("Metro Civil Supplies", "27AABCM1290S1Z5", 1400),
        Buyer("Prime Infra Builders", "27AABCP5543T1Z9", 1000),
    ]

    metadata = {
        "profile": "red_flag",
        "expected_decision": "FAIL",
        "borrower": {
            "legal_name": "Apex Infra Trading Co",
            "gstin": "27AABCA6678K1Z1",
            "pan": "AABCA6678K",
            "gst_status": "ACTIVE",
            "registration_date": "2023-01-20",
            "filing_frequency": "MONTHLY",
            "industry": "Construction Material Trading",
        },
        "application": {
            "requested_loan_amount": "3500000.00",
            "requested_tenure_months": 24,
            "account_type": "CURRENT",
            "sanctioned_od_limit": "0.00",
            "opening_balance": fmt_dec(opening_balance),
            "statement_start_date": STATEMENT_START.isoformat(),
            "statement_end_date": STATEMENT_END.isoformat(),
            "promoter_cibil_score": 665,
            "max_dpd_12m": 15,
            "data_source": "SYNTHETIC_SEED",
        },
    }

    base_turnovers = [
        Decimal("2150000.00"),
        Decimal("2280000.00"),
        Decimal("2190000.00"),
        Decimal("2320000.00"),
        Decimal("2240000.00"),
        Decimal("2260000.00"),
    ]
    bounce_months = {
        0: "NACH/EMI RETURN - INSUFFICIENT FUNDS - AXIS BANK LOAN",
        1: "CHQ RETURN INWARD - FUNDS INSUFFICIENT - CHQ 441208",
        2: "NACH/EMI RETURN - INSUFFICIENT FUNDS - BAJAJ FINSERV",
        4: "CHQ RETURN INWARD - FUNDS INSUFFICIENT - CHQ 441291",
        5: "NACH/EMI RETURN - INSUFFICIENT FUNDS - AXIS BANK LOAN",
    }
    circular_specs = [
        (0, 14, 15, "APEX LOGISTICS LLP", Decimal("450000.00")),
        (2, 16, 17, "VANGUARD TRADERS", Decimal("380000.00")),
        (4, 19, 20, "SHREE OM ENTERPRISES", Decimal("520000.00")),
    ]
    self_transfer_months = [1, 3, 5]

    gstr1_rows: list[dict[str, str]] = []
    summary_rows: list[dict[str, str]] = []
    txns: list[RawTxn] = []
    inv_counter = 0

    for m_idx, (period, start_d, end_d, due_d) in enumerate(PERIODS):
        # 4 late filings (> max_late_gst_filings_6m=2)
        filing_offset = 9 if m_idx in (0, 2, 4, 5) else -1
        # ITC claimed ~23% above GSTR-2B available (>15% red flag requirement)
        month_rows, summary, inv_counter = _generate_gstr_for_month(
            rng=rng,
            inv_prefix="AIT",
            inv_counter=inv_counter,
            period=period,
            start_d=start_d,
            end_d=end_d,
            due_d=due_d,
            buyers=buyers,
            target_turnover=base_turnovers[m_idx],
            itc_2b_ratio=Decimal("0.78"),
            itc_claim_over_2b_ratio=Decimal("1.23"),
            filing_offset_days=filing_offset,
        )
        gstr1_rows.extend(month_rows)
        summary_rows.append(summary)

        gstr3b_turnover = Decimal(summary["gstr3b_turnover"])
        tax_paid_cash = Decimal(summary["tax_paid_cash"])

        # Genuine operating inflows are ~48% of GSTR-3B turnover (large mismatch!)
        month_op_inflow = q2(gstr3b_turnover * d_pct(rng, 4550, 5050))
        inflow_so_far = ZERO
        for b_idx, inv in enumerate(month_rows):
            if b_idx == len(month_rows) - 1:
                amt = q2(month_op_inflow - inflow_so_far)
            else:
                share = Decimal(inv["taxable_value"]) / gstr3b_turnover
                amt = q2(month_op_inflow * share)
                inflow_so_far = q2(inflow_so_far + amt)
            pay_date = min(date.fromisoformat(inv["invoice_date"]) + timedelta(days=6), end_d)
            txns.append(
                RawTxn(
                    pay_date,
                    f"NEFT/CR/{inv['buyer_name'].upper()}/{inv['invoice_number']}",
                    credit=amt,
                    seq=10 + b_idx,
                )
            )

        # Internal self-transfers (in & out same day/next day with own account)
        if m_idx in self_transfer_months:
            st_amt = d_amount(rng, 180000, 250000, step=10000)
            txns.append(
                RawTxn(
                    date(start_d.year, start_d.month, 10),
                    "IMPS/SELF TRF FROM OWN A/C HDFC 4412",
                    credit=st_amt,
                    seq=18,
                )
            )
            txns.append(
                RawTxn(
                    date(start_d.year, start_d.month, 11),
                    "IMPS/SELF TRF TO OWN A/C HDFC 4412",
                    debit=st_amt,
                    seq=19,
                )
            )

        # Circular same-amount credit/debit pairs
        for c_month, out_day, in_day, entity, c_amt in circular_specs:
            if m_idx == c_month:
                txns.append(
                    RawTxn(
                        date(start_d.year, start_d.month, out_day),
                        f"RTGS/DR/{entity}/ADVANCE TRANSFER",
                        debit=c_amt,
                        seq=24,
                    )
                )
                txns.append(
                    RawTxn(
                        date(start_d.year, start_d.month, in_day),
                        f"RTGS/CR/{entity}/REFUND TRANSFER",
                        credit=c_amt,
                        seq=25,
                    )
                )

        # 5 inward EMI / cheque bounces across the 6-month window (hard knockout > 3)
        if m_idx in bounce_months:
            txns.append(
                RawTxn(
                    date(start_d.year, start_d.month, 5),
                    bounce_months[m_idx],
                    debit=Decimal("590.00"),
                    seq=20,
                )
            )

        # Regular outflows keeping CURRENT account balance positive
        txns.append(
            RawTxn(
                date(start_d.year, start_d.month, 7),
                f"NEFT/DR/SITE LABOUR WAGES {period}",
                debit=d_amount(rng, 160000, 190000, step=1000),
                seq=22,
            )
        )
        txns.append(
            RawTxn(
                date(start_d.year, start_d.month, 22),
                f"GST CHALLAN/CIN/27AABCA6678K1Z1/{period}",
                debit=tax_paid_cash,
                seq=27,
            )
        )
        txns.append(
            RawTxn(
                date(start_d.year, start_d.month, 25),
                f"NEFT/DR/DECCAN CEMENT TRADERS/{period}",
                debit=q2(month_op_inflow * Decimal("0.72")),
                seq=30,
            )
        )

    bank_rows = _build_bank_rows(opening_balance, txns)
    _write_company_files(output_root / "red_flag", metadata, bank_rows, gstr1_rows, summary_rows)


def generate_all(output_root: Path = DEFAULT_OUTPUT_ROOT, seed: int = 42) -> None:
    """Deterministically generate all three SME company datasets."""
    rng = random.Random(seed)
    generate_healthy(rng, output_root)
    generate_concentrated(rng, output_root)
    generate_red_flag(rng, output_root)


if __name__ == "__main__":
    generate_all()
    print(f"Generated synthetic datasets under {DEFAULT_OUTPUT_ROOT}")
