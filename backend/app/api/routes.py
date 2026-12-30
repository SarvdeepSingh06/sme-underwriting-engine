"""HTTP API routes (no raw SQL or risk formulas)."""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.db.repository import check_db_health
from app.db.session import get_db
from app.schemas.ingestion import (
    ApplicationSummaryResponse,
    CreateApplicationRequest,
    CreateApplicationResponse,
    IngestResponse,
)
from app.schemas.memo import CreditMemoResponse
from app.schemas.underwriting import UnderwritingRunResponse
from app.services.ingestion import (
    ApplicationNotFoundError,
    InvalidCSVError,
    create_application,
    get_application_summary,
    ingest_application_csvs,
)
from app.services.memo import (
    MemoConfigError,
    MemoGenerationError,
    MemoGenerator,
    generate_credit_memo,
)
from app.services.underwriting import (
    InsufficientDataError,
    RunNotFoundError,
    get_latest_underwriting_run,
    list_underwriting_runs,
    run_underwriting,
)

router = APIRouter()


def get_memo_generator() -> MemoGenerator | None:
    """Dependency hook allowing tests to inject an offline memo generator callable."""
    return None


class HealthResponse(BaseModel):
    status: Literal["ok"]
    database: Literal["connected"]


@router.get("/health", response_model=HealthResponse, status_code=status.HTTP_200_OK)
def health_check(db: Session = Depends(get_db)) -> HealthResponse:
    """Check service and database readiness."""
    if not check_db_health(db):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"status": "error", "database": "disconnected"},
        )
    return HealthResponse(status="ok", database="connected")


@router.post(
    "/applications",
    response_model=CreateApplicationResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_application_route(
    payload: CreateApplicationRequest,
    db: Session = Depends(get_db),
) -> CreateApplicationResponse:
    """Create a borrower (or reuse by GSTIN) and a new loan application."""
    return create_application(db, payload)


@router.post(
    "/applications/{application_id}/ingest",
    response_model=IngestResponse,
    status_code=status.HTTP_200_OK,
)
async def ingest_application_route(
    application_id: UUID,
    bank_statement: UploadFile = File(...),
    gstr1_sales: UploadFile = File(...),
    gstr_monthly_summary: UploadFile = File(...),
    db: Session = Depends(get_db),
) -> IngestResponse:
    """Upload and idempotently ingest bank statement, GSTR-1 sales, and GSTR summary CSVs."""
    bank_bytes = await bank_statement.read()
    gstr1_bytes = await gstr1_sales.read()
    summary_bytes = await gstr_monthly_summary.read()

    try:
        return ingest_application_csvs(
            db=db,
            application_id=application_id,
            bank_statement_bytes=bank_bytes,
            gstr1_sales_bytes=gstr1_bytes,
            gstr_monthly_summary_bytes=summary_bytes,
        )
    except ApplicationNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except InvalidCSVError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.get(
    "/applications/{application_id}",
    response_model=ApplicationSummaryResponse,
    status_code=status.HTTP_200_OK,
)
def get_application_route(
    application_id: UUID,
    db: Session = Depends(get_db),
) -> ApplicationSummaryResponse:
    """Return borrower/application metadata and ingested record counts across all 3 data tables."""
    try:
        return get_application_summary(db, application_id)
    except ApplicationNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post(
    "/applications/{application_id}/underwrite",
    response_model=UnderwritingRunResponse,
    status_code=status.HTTP_200_OK,
)
def underwrite_application_route(
    application_id: UUID,
    db: Session = Depends(get_db),
) -> UnderwritingRunResponse:
    """Run deterministic cash-flow & GST underwriting and persist an immutable snapshot."""
    try:
        return run_underwriting(db, application_id)
    except ApplicationNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except InsufficientDataError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.get(
    "/applications/{application_id}/runs",
    response_model=list[UnderwritingRunResponse],
    status_code=status.HTTP_200_OK,
)
def list_runs_route(
    application_id: UUID,
    db: Session = Depends(get_db),
) -> list[UnderwritingRunResponse]:
    """List persisted underwriting runs for an application (newest first)."""
    try:
        return list_underwriting_runs(db, application_id)
    except ApplicationNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get(
    "/applications/{application_id}/runs/latest",
    response_model=UnderwritingRunResponse,
    status_code=status.HTTP_200_OK,
)
def get_latest_run_route(
    application_id: UUID,
    db: Session = Depends(get_db),
) -> UnderwritingRunResponse:
    """Return the latest persisted underwriting run for an application."""
    try:
        return get_latest_underwriting_run(db, application_id)
    except (ApplicationNotFoundError, RunNotFoundError) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post(
    "/applications/{application_id}/memo",
    response_model=CreditMemoResponse,
    status_code=status.HTTP_200_OK,
)
def generate_memo_route(
    application_id: UUID,
    run_id: UUID | None = Query(default=None),
    db: Session = Depends(get_db),
    generator: MemoGenerator | None = Depends(get_memo_generator),
) -> CreditMemoResponse:
    """Generate, validate, ground-check, and persist a Credit Assessment Memo for a run."""
    try:
        return generate_credit_memo(
            db=db,
            application_id=application_id,
            run_id=run_id,
            generator=generator,
        )
    except (ApplicationNotFoundError, RunNotFoundError) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except MemoConfigError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    except MemoGenerationError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc
