"""Pydantic v2 schemas for strictly grounded Credit Assessment Memo (CAM) outputs."""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field


class CitedMetric(BaseModel):
    metric_key: str = Field(..., min_length=1)
    reported_value: str = Field(..., min_length=1)


class CreditMemoPayload(BaseModel):
    executive_summary: str = Field(..., min_length=1)
    verdict_rationale: str = Field(..., min_length=1)
    key_strengths: list[str]
    key_risks: list[str]
    conditions_or_next_steps: list[str]
    cited_metrics: list[CitedMetric]


class CreditMemoResponse(BaseModel):
    run_id: UUID
    application_id: UUID
    verdict: Literal["PASS", "REFER", "FAIL"]
    model_used: str
    prompt_version: str
    grounding_passed: bool
    grounding_warnings: list[str]
    memo: CreditMemoPayload
