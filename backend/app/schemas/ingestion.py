"""Pydantic v2 schemas for application creation, ingestion reports, and summaries."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


class BorrowerCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    legal_name: str = Field(..., min_length=1)
    gstin: str = Field(..., min_length=15, max_length=15)
    pan: str = Field(..., min_length=10, max_length=10)
    gst_status: Literal["ACTIVE", "SUSPENDED", "CANCELLED"]
    registration_date: date
    filing_frequency: Literal["MONTHLY", "QRMP"]
    industry: str = Field(..., min_length=1)


class ApplicationDetailsCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    requested_loan_amount: Decimal = Field(..., gt=Decimal("0"))
    requested_tenure_months: int = Field(..., gt=0)
    account_type: Literal["CURRENT", "CC_OD"]
    sanctioned_od_limit: Decimal = Field(default=Decimal("0.00"), ge=Decimal("0"))
    opening_balance: Decimal
    statement_start_date: date
    statement_end_date: date
    promoter_cibil_score: int | None = Field(default=None, ge=300, le=900)
    max_dpd_12m: int = Field(default=0, ge=0)
    data_source: str = Field(default="CSV_UPLOAD", min_length=1)

    @model_validator(mode="after")
    def validate_statement_dates(self) -> "ApplicationDetailsCreate":
        if self.statement_end_date < self.statement_start_date:
            raise ValueError("statement_end_date must be on or after statement_start_date.")
        return self


class CreateApplicationRequest(BaseModel):
    borrower: BorrowerCreate
    application: ApplicationDetailsCreate


class CreateApplicationResponse(BaseModel):
    application_id: UUID
    borrower_id: UUID


class TamperMismatch(BaseModel):
    row_number: int = Field(..., ge=1, description="1-based chronological data row index")
    txn_date: date
    expected_balance: Decimal
    actual_balance: Decimal
    delta: Decimal


class DatasetIngestStats(BaseModel):
    rows_parsed: int = Field(..., ge=0)
    rows_inserted: int = Field(..., ge=0)
    rows_skipped_duplicate: int = Field(..., ge=0)


class IngestResponse(BaseModel):
    application_id: UUID
    rows_inserted: int = Field(..., ge=0)
    rows_skipped_duplicate: int = Field(..., ge=0)
    tamper_detected: bool
    tamper_mismatches: list[TamperMismatch]
    tag_counts: dict[str, int]
    bank_transactions: DatasetIngestStats
    gstr1_sales: DatasetIngestStats
    gstr_monthly_summary: DatasetIngestStats


class BorrowerSummary(BaseModel):
    id: UUID
    legal_name: str
    gstin: str
    pan: str
    gst_status: Literal["ACTIVE", "SUSPENDED", "CANCELLED"]
    registration_date: date
    filing_frequency: Literal["MONTHLY", "QRMP"]
    industry: str
    created_at: datetime


class ApplicationRecordCounts(BaseModel):
    bank_transactions: int = Field(..., ge=0)
    gstr1_sales: int = Field(..., ge=0)
    gstr_monthly_summary: int = Field(..., ge=0)


class ApplicationSummaryResponse(BaseModel):
    id: UUID
    borrower: BorrowerSummary
    requested_loan_amount: Decimal
    requested_tenure_months: int
    account_type: Literal["CURRENT", "CC_OD"]
    sanctioned_od_limit: Decimal
    opening_balance: Decimal
    statement_start_date: date
    statement_end_date: date
    promoter_cibil_score: int | None
    max_dpd_12m: int
    data_source: str
    consent_timestamp: datetime
    created_at: datetime
    counts: ApplicationRecordCounts
