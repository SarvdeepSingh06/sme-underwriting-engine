"""Database repository layer (no business rules or HTTP logic)."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session


def check_db_health(db: Session) -> bool:
    """Verify database connectivity with a lightweight SELECT 1 query."""
    try:
        result = db.execute(text("SELECT 1")).scalar_one()
        return result == 1
    except SQLAlchemyError:
        return False


def create_borrower_and_application(
    db: Session,
    borrower: dict[str, Any],
    application: dict[str, Any],
) -> tuple[UUID, UUID]:
    """Insert or update borrower by GSTIN and create a new application row."""
    borrower_stmt = text(
        """
        INSERT INTO borrowers (
            legal_name, gstin, pan, gst_status, registration_date, filing_frequency, industry
        )
        VALUES (
            :legal_name, :gstin, :pan, :gst_status, :registration_date, :filing_frequency, :industry
        )
        ON CONFLICT (gstin) DO UPDATE SET
            legal_name = EXCLUDED.legal_name,
            pan = EXCLUDED.pan,
            gst_status = EXCLUDED.gst_status,
            registration_date = EXCLUDED.registration_date,
            filing_frequency = EXCLUDED.filing_frequency,
            industry = EXCLUDED.industry
        RETURNING id
        """
    )
    borrower_id: UUID = db.execute(borrower_stmt, borrower).scalar_one()

    app_params = {**application, "borrower_id": borrower_id}
    app_stmt = text(
        """
        INSERT INTO applications (
            borrower_id, requested_loan_amount, requested_tenure_months, account_type,
            sanctioned_od_limit, opening_balance, statement_start_date, statement_end_date,
            promoter_cibil_score, max_dpd_12m, data_source
        )
        VALUES (
            :borrower_id, :requested_loan_amount, :requested_tenure_months, :account_type,
            :sanctioned_od_limit, :opening_balance, :statement_start_date, :statement_end_date,
            :promoter_cibil_score, :max_dpd_12m, :data_source
        )
        RETURNING id
        """
    )
    application_id: UUID = db.execute(app_stmt, app_params).scalar_one()
    return borrower_id, application_id


def get_application_with_summary(db: Session, application_id: UUID) -> dict[str, Any] | None:
    """Fetch application and borrower metadata alongside row counts from all 3 data tables."""
    stmt = text(
        """
        SELECT
            a.id,
            a.borrower_id,
            a.requested_loan_amount,
            a.requested_tenure_months,
            a.account_type,
            a.sanctioned_od_limit,
            a.opening_balance,
            a.statement_start_date,
            a.statement_end_date,
            a.promoter_cibil_score,
            a.max_dpd_12m,
            a.data_source,
            a.consent_timestamp,
            a.created_at,
            b.legal_name,
            b.gstin,
            b.pan,
            b.gst_status,
            b.registration_date,
            b.filing_frequency,
            b.industry,
            b.created_at AS borrower_created_at,
            (SELECT COUNT(*) FROM bank_transactions bt WHERE bt.application_id = a.id) AS bank_txn_count,
            (SELECT COUNT(*) FROM gstr1_sales g1 WHERE g1.application_id = a.id) AS gstr1_count,
            (SELECT COUNT(*) FROM gstr_monthly_summary gs WHERE gs.application_id = a.id) AS gstr_summary_count
        FROM applications a
        JOIN borrowers b ON b.id = a.borrower_id
        WHERE a.id = :application_id
        """
    )
    row = db.execute(stmt, {"application_id": application_id}).mappings().first()
    return dict(row) if row is not None else None


def bulk_insert_bank_transactions(
    db: Session,
    application_id: UUID,
    rows: list[dict[str, Any]],
) -> int:
    """Idempotently bulk-insert bank transactions and return the inserted row count."""
    if not rows:
        return 0

    placeholders: list[str] = []
    params: dict[str, Any] = {"application_id": application_id}
    for idx, row in enumerate(rows):
        placeholders.append(
            f"(:application_id, :d_{idx}, :n_{idx}, :dr_{idx}, :cr_{idx}, :rb_{idx}, "
            f":cat_{idx}, :cby_{idx}, :cp_{idx}, :ib_{idx}, :rh_{idx})"
        )
        params[f"d_{idx}"] = row["txn_date"]
        params[f"n_{idx}"] = row["narration"]
        params[f"dr_{idx}"] = row["debit"]
        params[f"cr_{idx}"] = row["credit"]
        params[f"rb_{idx}"] = row["running_balance"]
        params[f"cat_{idx}"] = row["category"]
        params[f"cby_{idx}"] = row["categorized_by"]
        params[f"cp_{idx}"] = row["counterparty_name"]
        params[f"ib_{idx}"] = row["is_bounce"]
        params[f"rh_{idx}"] = row["row_hash"]

    stmt = text(
        f"""
        INSERT INTO bank_transactions (
            application_id, txn_date, narration, debit, credit, running_balance,
            category, categorized_by, counterparty_name, is_bounce, row_hash
        )
        VALUES {', '.join(placeholders)}
        ON CONFLICT (application_id, row_hash) DO NOTHING
        RETURNING id
        """
    )
    inserted_ids = db.execute(stmt, params).fetchall()
    return len(inserted_ids)


def bulk_insert_gstr1_sales(
    db: Session,
    application_id: UUID,
    rows: list[dict[str, Any]],
) -> int:
    """Idempotently bulk-insert GSTR-1 invoices and return the inserted row count."""
    if not rows:
        return 0

    placeholders: list[str] = []
    params: dict[str, Any] = {"application_id": application_id}
    for idx, row in enumerate(rows):
        placeholders.append(
            f"(:application_id, :rp_{idx}, :bg_{idx}, :bn_{idx}, :in_{idx}, "
            f":id_{idx}, :tv_{idx}, :ta_{idx}, :rh_{idx})"
        )
        params[f"rp_{idx}"] = row["return_period"]
        params[f"bg_{idx}"] = row["buyer_gstin"]
        params[f"bn_{idx}"] = row["buyer_name"]
        params[f"in_{idx}"] = row["invoice_number"]
        params[f"id_{idx}"] = row["invoice_date"]
        params[f"tv_{idx}"] = row["taxable_value"]
        params[f"ta_{idx}"] = row["tax_amount"]
        params[f"rh_{idx}"] = row["row_hash"]

    stmt = text(
        f"""
        INSERT INTO gstr1_sales (
            application_id, return_period, buyer_gstin, buyer_name,
            invoice_number, invoice_date, taxable_value, tax_amount, row_hash
        )
        VALUES {', '.join(placeholders)}
        ON CONFLICT (application_id, row_hash) DO NOTHING
        RETURNING id
        """
    )
    inserted_ids = db.execute(stmt, params).fetchall()
    return len(inserted_ids)


def bulk_insert_gstr_monthly_summary(
    db: Session,
    application_id: UUID,
    rows: list[dict[str, Any]],
) -> int:
    """Idempotently bulk-insert GSTR monthly summaries and return the inserted row count."""
    if not rows:
        return 0

    placeholders: list[str] = []
    params: dict[str, Any] = {"application_id": application_id}
    for idx, row in enumerate(rows):
        placeholders.append(
            f"(:application_id, :rp_{idx}, :to_{idx}, :i2b_{idx}, :i3b_{idx}, "
            f":ti_{idx}, :tc_{idx}, :dd_{idx}, :afd_{idx})"
        )
        params[f"rp_{idx}"] = row["return_period"]
        params[f"to_{idx}"] = row["gstr3b_turnover"]
        params[f"i2b_{idx}"] = row["gstr2b_itc_available"]
        params[f"i3b_{idx}"] = row["gstr3b_itc_claimed"]
        params[f"ti_{idx}"] = row["tax_paid_itc"]
        params[f"tc_{idx}"] = row["tax_paid_cash"]
        params[f"dd_{idx}"] = row["due_date"]
        params[f"afd_{idx}"] = row["actual_filing_date"]

    stmt = text(
        f"""
        INSERT INTO gstr_monthly_summary (
            application_id, return_period, gstr3b_turnover, gstr2b_itc_available,
            gstr3b_itc_claimed, tax_paid_itc, tax_paid_cash, due_date, actual_filing_date
        )
        VALUES {', '.join(placeholders)}
        ON CONFLICT (application_id, return_period) DO NOTHING
        RETURNING id
        """
    )
    inserted_ids = db.execute(stmt, params).fetchall()
    return len(inserted_ids)


def get_bank_transactions(db: Session, application_id: UUID) -> list[dict[str, Any]]:
    """Fetch bank transactions ordered chronologically for an application."""
    stmt = text(
        """
        SELECT
            id, application_id, txn_date, narration, debit, credit, running_balance,
            category, categorized_by, counterparty_name, is_bounce, row_hash
        FROM bank_transactions
        WHERE application_id = :application_id
        ORDER BY txn_date ASC, id ASC
        """
    )
    rows = db.execute(stmt, {"application_id": application_id}).mappings().all()
    return [dict(r) for r in rows]


def get_gstr1_sales(db: Session, application_id: UUID) -> list[dict[str, Any]]:
    """Fetch GSTR-1 invoice sales ordered by invoice date for an application."""
    stmt = text(
        """
        SELECT
            id, application_id, return_period, buyer_gstin, buyer_name,
            invoice_number, invoice_date, taxable_value, tax_amount, row_hash
        FROM gstr1_sales
        WHERE application_id = :application_id
        ORDER BY invoice_date ASC, id ASC
        """
    )
    rows = db.execute(stmt, {"application_id": application_id}).mappings().all()
    return [dict(r) for r in rows]


def get_gstr_monthly_summary(db: Session, application_id: UUID) -> list[dict[str, Any]]:
    """Fetch GSTR-2B/3B monthly summaries ordered by return period for an application."""
    stmt = text(
        """
        SELECT
            id, application_id, return_period, gstr3b_turnover, gstr2b_itc_available,
            gstr3b_itc_claimed, tax_paid_itc, tax_paid_cash, due_date, actual_filing_date
        FROM gstr_monthly_summary
        WHERE application_id = :application_id
        ORDER BY return_period ASC
        """
    )
    rows = db.execute(stmt, {"application_id": application_id}).mappings().all()
    return [dict(r) for r in rows]


def create_underwriting_run(
    db: Session,
    application_id: UUID,
    policy_snapshot: dict[str, Any],
    computed_metrics: dict[str, Any],
    rule_flags: list[dict[str, Any]],
    overall_decision: str,
    cam_memo: dict[str, Any] | None = None,
    llm_model: str | None = None,
    prompt_version: str | None = None,
) -> dict[str, Any]:
    """Persist an immutable underwriting run snapshot and return the inserted row."""
    stmt = text(
        """
        INSERT INTO underwriting_runs (
            application_id, policy_snapshot, computed_metrics, rule_flags,
            overall_decision, cam_memo, llm_model, prompt_version
        )
        VALUES (
            :application_id,
            CAST(:policy_snapshot AS JSONB),
            CAST(:computed_metrics AS JSONB),
            CAST(:rule_flags AS JSONB),
            :overall_decision,
            CAST(:cam_memo AS JSONB),
            :llm_model,
            :prompt_version
        )
        RETURNING
            id, application_id, policy_snapshot, computed_metrics, rule_flags,
            overall_decision, cam_memo, llm_model, prompt_version, created_at
        """
    )
    row = (
        db.execute(
            stmt,
            {
                "application_id": application_id,
                "policy_snapshot": json.dumps(policy_snapshot),
                "computed_metrics": json.dumps(computed_metrics),
                "rule_flags": json.dumps(rule_flags),
                "overall_decision": overall_decision,
                "cam_memo": json.dumps(cam_memo) if cam_memo is not None else None,
                "llm_model": llm_model,
                "prompt_version": prompt_version,
            },
        )
        .mappings()
        .one()
    )
    return dict(row)


def get_underwriting_runs(db: Session, application_id: UUID) -> list[dict[str, Any]]:
    """Fetch all underwriting runs for an application (newest first)."""
    stmt = text(
        """
        SELECT
            id, application_id, policy_snapshot, computed_metrics, rule_flags,
            overall_decision, cam_memo, llm_model, prompt_version, created_at
        FROM underwriting_runs
        WHERE application_id = :application_id
        ORDER BY created_at DESC, id DESC
        """
    )
    rows = db.execute(stmt, {"application_id": application_id}).mappings().all()
    return [dict(r) for r in rows]


def get_latest_underwriting_run(db: Session, application_id: UUID) -> dict[str, Any] | None:
    """Fetch the most recent underwriting run for an application."""
    stmt = text(
        """
        SELECT
            id, application_id, policy_snapshot, computed_metrics, rule_flags,
            overall_decision, cam_memo, llm_model, prompt_version, created_at
        FROM underwriting_runs
        WHERE application_id = :application_id
        ORDER BY created_at DESC, id DESC
        LIMIT 1
        """
    )
    row = db.execute(stmt, {"application_id": application_id}).mappings().first()
    return dict(row) if row is not None else None


def get_underwriting_run_by_id(
    db: Session,
    application_id: UUID,
    run_id: UUID,
) -> dict[str, Any] | None:
    """Fetch a specific underwriting run scoped to the given application_id."""
    stmt = text(
        """
        SELECT
            id, application_id, policy_snapshot, computed_metrics, rule_flags,
            overall_decision, cam_memo, llm_model, prompt_version, created_at
        FROM underwriting_runs
        WHERE id = :run_id AND application_id = :application_id
        """
    )
    row = (
        db.execute(stmt, {"run_id": run_id, "application_id": application_id})
        .mappings()
        .first()
    )
    return dict(row) if row is not None else None


def update_underwriting_run_memo(
    db: Session,
    run_id: UUID,
    cam_memo: dict[str, Any],
    llm_model: str,
    prompt_version: str,
) -> dict[str, Any] | None:
    """Persist a generated Credit Assessment Memo snapshot onto an existing underwriting run."""
    stmt = text(
        """
        UPDATE underwriting_runs
        SET
            cam_memo = CAST(:cam_memo AS JSONB),
            llm_model = :llm_model,
            prompt_version = :prompt_version
        WHERE id = :run_id
        RETURNING
            id, application_id, policy_snapshot, computed_metrics, rule_flags,
            overall_decision, cam_memo, llm_model, prompt_version, created_at
        """
    )
    row = (
        db.execute(
            stmt,
            {
                "run_id": run_id,
                "cam_memo": json.dumps(cam_memo),
                "llm_model": llm_model,
                "prompt_version": prompt_version,
            },
        )
        .mappings()
        .first()
    )
    return dict(row) if row is not None else None


def delete_application_and_orphan_borrower(db: Session, application_id: UUID) -> None:
    """Delete an application (cascading child rows) and remove its borrower if orphaned."""
    row = db.execute(
        text("SELECT borrower_id FROM applications WHERE id = :application_id"),
        {"application_id": application_id},
    ).first()
    if row is None:
        return
    borrower_id: UUID = row[0]
    db.execute(
        text("DELETE FROM applications WHERE id = :application_id"),
        {"application_id": application_id},
    )
    db.execute(
        text(
            """
            DELETE FROM borrowers b
            WHERE b.id = :borrower_id
              AND NOT EXISTS (
                  SELECT 1 FROM applications a WHERE a.borrower_id = b.id
              )
            """
        ),
        {"borrower_id": borrower_id},
    )
    db.commit()
