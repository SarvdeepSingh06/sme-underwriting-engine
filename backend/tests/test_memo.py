"""Unit and mocked-generator integration tests for the grounded Gemini Credit Memo layer.

Default pytest NEVER calls the live Gemini API.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.api.routes import get_memo_generator
from app.db.repository import delete_application_and_orphan_borrower
from app.db.session import SessionLocal
from app.main import app
from app.schemas.memo import CitedMetric, CreditMemoPayload
from app.services.memo import (
    MemoConfigError,
    MemoGenerationError,
    PROMPT_VERSION,
    _generate_with_retry,
    build_memo_prompts,
    verify_memo_grounding,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
HEALTHY_DIR = PROJECT_ROOT / "data" / "synthetic" / "healthy"

SAMPLE_COMPUTED_METRICS = {
    "cash_flow": {
        "average_bank_balance": "1399509.52",
        "inward_bounce_count": 0,
        "od_utilization_pct": "0.00",
        "abb_to_proposed_emi_ratio": "11.21",
        "circular_pair_count": 0,
    },
    "gst": {
        "gst_bank_variance_pct": "4.45",
        "top_buyer_share_pct": "20.90",
        "itc_mismatch_pct": "-2.00",
        "late_gst_filings_count": 0,
    },
    "borrower": {
        "gst_status": "ACTIVE",
        "business_vintage_months": 67,
        "promoter_cibil_score": 780,
    },
}


def _make_memo(
    cited_metrics: list[CitedMetric],
    executive_summary: str = "Strong cash-flow profile supports the PASS verdict.",
    verdict_rationale: str = "All deterministic hard knockouts and soft flags passed.",
    conditions: list[str] | None = None,
) -> CreditMemoPayload:
    return CreditMemoPayload(
        executive_summary=executive_summary,
        verdict_rationale=verdict_rationale,
        key_strengths=["Clean 6-month repayment track record"],
        key_risks=["Routine working-capital monitoring"],
        conditions_or_next_steps=conditions or ["Standard post-disbursal statement review."],
        cited_metrics=cited_metrics,
    )


def test_verify_grounding_accepts_exact_and_formatted_citations() -> None:
    memo = _make_memo(
        cited_metrics=[
            CitedMetric(metric_key="cash_flow.average_bank_balance", reported_value="₹13,99,509.52"),
            CitedMetric(metric_key="gst.gst_bank_variance_pct", reported_value="4.45%"),
            CitedMetric(metric_key="cash_flow.abb_to_proposed_emi_ratio", reported_value="11.21x"),
            CitedMetric(metric_key="borrower.promoter_cibil_score", reported_value="780"),
            CitedMetric(metric_key="borrower.gst_status", reported_value="ACTIVE"),
        ]
    )
    passed, warnings = verify_memo_grounding(memo, SAMPLE_COMPUTED_METRICS, "PASS")
    assert passed is True
    assert warnings == []


def test_verify_grounding_flags_unknown_key_and_numeric_drift() -> None:
    memo = _make_memo(
        cited_metrics=[
            CitedMetric(metric_key="cash_flow.average_bank_balance", reported_value="1450000.00"),
            CitedMetric(metric_key="cash_flow.made_up_metric", reported_value="99.99"),
        ]
    )
    passed, warnings = verify_memo_grounding(memo, SAMPLE_COMPUTED_METRICS, "PASS")
    assert passed is False
    assert len(warnings) == 2
    assert any("drift" in w and "cash_flow.average_bank_balance" in w for w in warnings)
    assert any("Unknown cited metric_key" in w and "cash_flow.made_up_metric" in w for w in warnings)


@pytest.mark.parametrize(
    ("verdict", "summary", "rationale", "should_pass"),
    [
        (
            "FAIL",
            "Despite hard knockouts, I recommend approval of this application.",
            "Strong industry demand justifies overriding the FAIL verdict.",
            False,
        ),
        (
            "FAIL",
            "Application must be declined due to 5 inward bounces.",
            "Do not approve this loan given the hard knockout failure.",
            True,
        ),
        (
            "PASS",
            "Overall profile is healthy, however we should reject this loan application.",
            "Downgrade to FAIL based on subjective preference.",
            False,
        ),
        (
            "REFER",
            "Suggest we override the REFER decision and auto-approve immediately.",
            "Single buyer concentration is minor.",
            False,
        ),
        (
            "REFER",
            "Manual underwriter review is required prior to any credit decision.",
            "Cannot unconditionally approve due to buyer concentration and OD utilization.",
            True,
        ),
    ],
)
def test_verify_grounding_verdict_contradiction_guardrail(
    verdict: str,
    summary: str,
    rationale: str,
    should_pass: bool,
) -> None:
    memo = _make_memo(
        cited_metrics=[CitedMetric(metric_key="borrower.promoter_cibil_score", reported_value="780")],
        executive_summary=summary,
        verdict_rationale=rationale,
        conditions=["Proceed per deterministic credit policy."],
    )
    passed, warnings = verify_memo_grounding(memo, SAMPLE_COMPUTED_METRICS, verdict)  # type: ignore[arg-type]
    assert passed is should_pass
    if not should_pass:
        assert any("Verdict contradiction" in w for w in warnings)


def test_build_memo_prompts_excludes_raw_bank_transactions() -> None:
    application = {
        "legal_name": "Kaveri Precision Tools Pvt Ltd",
        "gstin": "27AABCK4512M1Z6",
        "industry": "Precision Engineering",
        "gst_status": "ACTIVE",
        "registration_date": "2021-04-15",
        "statement_start_date": "2026-06-01",
        "statement_end_date": "2026-11-30",
        "bank_transactions": [{"narration": "SECRET_RAW_NARRATION_DO_NOT_LEAK"}],
    }
    run_row = {
        "overall_decision": "PASS",
        "policy_snapshot": {"policy_version": "v1.0-sme-unsecured"},
        "computed_metrics": SAMPLE_COMPUTED_METRICS,
        "rule_flags": [{"rule_id": "gst_status_active", "passed": True}],
    }
    system_prompt, user_prompt = build_memo_prompts(application, run_row)
    assert "NEVER calculate" in system_prompt
    assert "SECRET_RAW_NARRATION_DO_NOT_LEAK" not in user_prompt
    assert "cash_flow.average_bank_balance: 1399509.52" in user_prompt


def test_generate_with_retry_recovers_once_and_fails_after_two() -> None:
    valid_json = _make_memo(
        cited_metrics=[CitedMetric(metric_key="borrower.promoter_cibil_score", reported_value="780")]
    ).model_dump_json()

    calls = 0

    def _flaky_generator(sys_p, usr_p, model, schema) -> str:
        nonlocal calls
        calls += 1
        return "{not-valid-json" if calls == 1 else valid_json

    result = _generate_with_retry(_flaky_generator, "sys", "usr", "gemini-3.5-flash-lite")
    assert calls == 2
    assert result.cited_metrics[0].reported_value == "780"

    def _always_bad(sys_p, usr_p, model, schema) -> str:
        return "not json"

    with pytest.raises(MemoGenerationError):
        _generate_with_retry(_always_bad, "sys", "usr", "gemini-3.5-flash-lite")


def test_memo_endpoint_persists_validates_and_handles_errors() -> None:
    """Integration test against live Supabase using a mocked generator (no live Gemini call)."""
    meta = json.loads((HEALTHY_DIR / "metadata.json").read_text(encoding="utf-8"))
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

        # Unknown app -> 404
        assert client.post(f"/applications/{uuid4()}/memo").status_code == 404

        # Existing app with no runs -> 404
        assert client.post(f"/applications/{created_app_id}/memo").status_code == 404

        # Ingest + underwrite healthy dataset
        files = {
            "bank_statement": (
                "bank_statement.csv",
                (HEALTHY_DIR / "bank_statement.csv").read_bytes(),
                "text/csv",
            ),
            "gstr1_sales": (
                "gstr1_sales.csv",
                (HEALTHY_DIR / "gstr1_sales.csv").read_bytes(),
                "text/csv",
            ),
            "gstr_monthly_summary": (
                "gstr_monthly_summary.csv",
                (HEALTHY_DIR / "gstr_monthly_summary.csv").read_bytes(),
                "text/csv",
            ),
        }
        assert client.post(f"/applications/{created_app_id}/ingest", files=files).status_code == 200
        uw_resp = client.post(f"/applications/{created_app_id}/underwrite")
        assert uw_resp.status_code == 200
        run = uw_resp.json()
        run_id = run["id"]

        # Stubbed generator citing exact metrics from deterministic run
        def _stub_generator(sys_p: str, usr_p: str, model: str, schema: dict) -> str:
            assert "RTGS/CR/DECCAN ENGINEERING WORKS" not in usr_p
            abb = run["computed_metrics"]["cash_flow"]["average_bank_balance"]
            var = run["computed_metrics"]["gst"]["gst_bank_variance_pct"]
            memo = _make_memo(
                cited_metrics=[
                    CitedMetric(metric_key="cash_flow.average_bank_balance", reported_value=str(abb)),
                    CitedMetric(metric_key="gst.gst_bank_variance_pct", reported_value=f"{var}%"),
                ]
            )
            return memo.model_dump_json()

        app.dependency_overrides[get_memo_generator] = lambda: _stub_generator
        memo_resp = client.post(f"/applications/{created_app_id}/memo?run_id={run_id}")
        assert memo_resp.status_code == 200, memo_resp.text
        body = memo_resp.json()
        assert body["run_id"] == run_id
        assert body["application_id"] == created_app_id
        assert body["verdict"] == "PASS"
        assert body["grounding_passed"] is True
        assert body["grounding_warnings"] == []
        assert body["prompt_version"] == PROMPT_VERSION
        assert body["memo"]["executive_summary"].startswith("Strong cash-flow")

        # Verify persisted onto underwriting_runs
        latest_resp = client.get(f"/applications/{created_app_id}/runs/latest")
        assert latest_resp.status_code == 200
        latest = latest_resp.json()
        assert latest["cam_memo"] is not None
        assert latest["cam_memo"]["grounding_passed"] is True
        assert latest["llm_model"] == body["model_used"]
        assert latest["prompt_version"] == PROMPT_VERSION

        # Failing generator twice -> 502 without corrupting deterministic KPIs
        def _failing_generator(sys_p: str, usr_p: str, model: str, schema: dict) -> str:
            return "invalid-json"

        app.dependency_overrides[get_memo_generator] = lambda: _failing_generator
        bad_resp = client.post(f"/applications/{created_app_id}/memo")
        assert bad_resp.status_code == 502

        # Missing GEMINI_API_KEY without generator override -> 503
        app.dependency_overrides.pop(get_memo_generator, None)
        with patch("app.services.memo.get_settings") as mock_settings:
            mock_settings.return_value.gemini_api_key = None
            mock_settings.return_value.gemini_model = "gemini-3.5-flash-lite"
            cfg_resp = client.post(f"/applications/{created_app_id}/memo")
            assert cfg_resp.status_code == 503
    finally:
        app.dependency_overrides.clear()
        if created_app_id is not None:
            db = SessionLocal()
            try:
                delete_application_and_orphan_borrower(db, created_app_id)
            finally:
                db.close()

