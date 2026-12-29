"""Underwriting orchestration service (no FastAPI imports, no HTTPException, no raw SQL)."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from app.config import load_default_policy
from app.db import repository
from app.schemas.underwriting import (
    ComputedMetrics,
    RuleEvaluation,
    UnderwritingRunResponse,
)
from app.services.bre import evaluate_rules
from app.services.ingestion import ApplicationNotFoundError
from app.services.metrics import compute_metrics, to_decimal


class InsufficientDataError(Exception):
    """Raised when required bank or GST records have not been ingested for underwriting."""


class RunNotFoundError(Exception):
    """Raised when no underwriting run exists for the requested application."""


def _to_json_safe(value: Any) -> Any:
    """Convert Decimal/date/UUID objects to exact JSON-safe representations (never float)."""
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, dict):
        return {k: _to_json_safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_to_json_safe(item) for item in value]
    return value


def _row_to_run_response(row: dict[str, Any]) -> UnderwritingRunResponse:
    return UnderwritingRunResponse(
        id=row["id"],
        application_id=row["application_id"],
        policy_snapshot=row["policy_snapshot"],
        computed_metrics=ComputedMetrics.model_validate(row["computed_metrics"]),
        rule_flags=[RuleEvaluation.model_validate(flag) for flag in row["rule_flags"]],
        overall_decision=row["overall_decision"],
        cam_memo=row.get("cam_memo"),
        llm_model=row.get("llm_model"),
        prompt_version=row.get("prompt_version"),
        created_at=row["created_at"],
    )


def run_underwriting(
    db: Session,
    application_id: UUID,
    policy: dict[str, Any] | None = None,
) -> UnderwritingRunResponse:
    """Execute deterministic underwriting, persist immutable JSONB snapshot, and return it."""
    application = repository.get_application_with_summary(db, application_id)
    if application is None:
        raise ApplicationNotFoundError(f"Application {application_id} not found.")

    bank_txns = repository.get_bank_transactions(db, application_id)
    gstr1_sales = repository.get_gstr1_sales(db, application_id)
    gstr_summary = repository.get_gstr_monthly_summary(db, application_id)

    missing_parts: list[str] = []
    if not bank_txns:
        missing_parts.append("bank_transactions")
    if not gstr1_sales:
        missing_parts.append("gstr1_sales")
    if not gstr_summary:
        missing_parts.append("gstr_monthly_summary")
    if missing_parts:
        raise InsufficientDataError(
            f"Application {application_id} is missing required ingested data: "
            f"{', '.join(missing_parts)}."
        )

    active_policy = policy if policy is not None else load_default_policy()
    benchmark_rate = to_decimal(active_policy["benchmark_annual_interest_rate_pct"])

    computed = compute_metrics(
        application=application,
        bank_transactions=bank_txns,
        gstr1_sales=gstr1_sales,
        gstr_monthly_summary=gstr_summary,
        benchmark_annual_interest_rate_pct=benchmark_rate,
    )
    decision, rule_evals = evaluate_rules(computed, active_policy)

    policy_snapshot_json = _to_json_safe(active_policy)
    computed_metrics_json = computed.model_dump(mode="json")
    rule_flags_json = [r.model_dump(mode="json") for r in rule_evals]

    try:
        stored_row = repository.create_underwriting_run(
            db=db,
            application_id=application_id,
            policy_snapshot=policy_snapshot_json,
            computed_metrics=computed_metrics_json,
            rule_flags=rule_flags_json,
            overall_decision=decision,
        )
        db.commit()
    except Exception:
        db.rollback()
        raise

    return _row_to_run_response(stored_row)


def list_underwriting_runs(db: Session, application_id: UUID) -> list[UnderwritingRunResponse]:
    """List all persisted underwriting runs for an application (newest first)."""
    application = repository.get_application_with_summary(db, application_id)
    if application is None:
        raise ApplicationNotFoundError(f"Application {application_id} not found.")
    rows = repository.get_underwriting_runs(db, application_id)
    return [_row_to_run_response(row) for row in rows]


def get_latest_underwriting_run(db: Session, application_id: UUID) -> UnderwritingRunResponse:
    """Fetch the most recent underwriting run for an application."""
    application = repository.get_application_with_summary(db, application_id)
    if application is None:
        raise ApplicationNotFoundError(f"Application {application_id} not found.")
    row = repository.get_latest_underwriting_run(db, application_id)
    if row is None:
        raise RunNotFoundError(f"No underwriting runs found for application {application_id}.")
    return _row_to_run_response(row)
