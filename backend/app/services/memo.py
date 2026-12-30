"""Strictly grounded Gemini Credit Assessment Memo (CAM) service and deterministic verifier.

Context boundary: prompts use ONLY persisted underwriting_runs snapshots and borrower metadata.
Raw bank_transactions or gstr1_sales rows are NEVER sent to the LLM.
Strictly free of FastAPI/HTTP imports, raw SQL, and Python float arithmetic.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from decimal import Decimal, InvalidOperation
from typing import Any, Literal
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import repository
from app.schemas.memo import CreditMemoPayload, CreditMemoResponse
from app.services.ingestion import ApplicationNotFoundError
from app.services.underwriting import RunNotFoundError

PROMPT_VERSION = "cam-v1.0"
MAX_GENERATION_ATTEMPTS = 2

MemoGenerator = Callable[[str, str, str, dict[str, Any]], str]


class MemoConfigError(Exception):
    """Raised when Gemini API credentials are not configured for live generation."""


class MemoGenerationError(Exception):
    """Raised when the LLM call fails or returns invalid structured JSON after retry."""


SYSTEM_PROMPT = """You are a senior Indian MSME credit underwriter drafting an internal Credit Assessment Memo (CAM).

Strict grounding rules:
1. Rely ONLY on the verified deterministic metrics, rule evaluations, borrower metadata, and BRE verdict supplied in the user prompt.
2. NEVER calculate, estimate, round, or invent new numbers. Copy metric keys and values EXACTLY verbatim into cited_metrics.
3. NEVER contradict, question, or recommend overriding the deterministic BRE verdict (PASS, REFER, or FAIL).
   - For FAIL: explain clearly why the application must be declined / not approved based on hard knockout(s) and risks.
   - For REFER: explain why manual underwriter review is required and specify concrete conditions/checks before decisioning.
   - For PASS: summarize supporting strengths and any routine monitoring steps consistent with approval.
4. Respond strictly in JSON matching the provided schema."""

_CURRENCY_PREFIX_RE = re.compile(r"^(?:₹|INR|RS\.?)\s*", re.IGNORECASE)
_TRAILING_UNIT_RE = re.compile(r"(?:\s*%|\s*[xX])$")
_NEGATION_RE = re.compile(
    r"\b(?:not|never|cannot|can't|do\s+not|don't|should\s+not|must\s+not|no|"
    r"without|against|unable\s+to|decline\s+to|refuse\s+to|avoid)\b",
    re.IGNORECASE,
)

_CONTRADICTION_PATTERNS: dict[str, re.Pattern[str]] = {
    "FAIL": re.compile(
        r"\b(?:"
        r"recommend(?:ed|ing|s)?\s+(?:for\s+)?(?:approval|sanction|disbursal|disbursement)"
        r"|approve\s+(?:this|the)\s+(?:loan|application|facility|credit)"
        r"|sanction\s+(?:this|the)\s+(?:loan|application|facility)"
        r"|disburse\s+(?:this|the)\s+(?:loan|funds)"
        r"|override\s+(?:the\s+)?fail(?:\s+verdict|\s+decision)?"
        r"|(?:upgrade|change|convert)\s+(?:the\s+)?(?:verdict|decision|status)?\s*(?:from\s+fail\s+)?to\s+(?:pass|approve|approved)"
        r"|should\s+pass"
        r")\b",
        re.IGNORECASE,
    ),
    "PASS": re.compile(
        r"\b(?:"
        r"recommend(?:ed|ing|s)?\s+(?:for\s+)?(?:rejection|decline|denial)"
        r"|reject\s+(?:this|the)\s+(?:loan|application|facility|credit)"
        r"|decline\s+(?:this|the)\s+(?:loan|application|facility|credit)"
        r"|deny\s+(?:this|the)\s+(?:loan|application|facility|credit)"
        r"|override\s+(?:the\s+)?pass(?:\s+verdict|\s+decision)?"
        r"|(?:downgrade|change|convert)\s+(?:the\s+)?(?:verdict|decision|status)?\s*(?:from\s+pass\s+)?to\s+(?:fail|reject|rejected)"
        r"|should\s+fail"
        r")\b",
        re.IGNORECASE,
    ),
    "REFER": re.compile(
        r"\b(?:"
        r"override\s+(?:the\s+)?refer(?:\s+verdict|\s+decision)?"
        r"|auto[- ]?approve"
        r"|unconditionally\s+approve"
        r"|straight[- ]?through\s+approve"
        r"|outright\s+(?:reject|rejection|decline|approve|approval)"
        r"|(?:upgrade|downgrade|change|convert)\s+(?:the\s+)?(?:verdict|decision|status)?\s*(?:from\s+refer\s+)?to\s+(?:pass|fail|approved|rejected)"
        r")\b",
        re.IGNORECASE,
    ),
}


def build_evidence_map(computed_metrics: dict[str, Any]) -> dict[str, str]:
    """Flatten deterministic computed_metrics into canonical 'section.field' -> exact value strings."""
    evidence: dict[str, str] = {}
    for section in ("cash_flow", "gst", "borrower"):
        section_data = computed_metrics.get(section)
        if not isinstance(section_data, dict):
            continue
        for key, value in section_data.items():
            if value is None:
                continue
            evidence[f"{section}.{key}"] = str(value).strip()
    return evidence


def _parse_numeric_decimal(raw: str) -> Decimal | None:
    """Parse a formatted or raw numeric string into Decimal (never float)."""
    cleaned = raw.strip()
    cleaned = _CURRENCY_PREFIX_RE.sub("", cleaned)
    cleaned = _TRAILING_UNIT_RE.sub("", cleaned)
    cleaned = cleaned.replace(",", "").strip()
    if not cleaned:
        return None
    try:
        return Decimal(cleaned)
    except InvalidOperation:
        return None


def _values_match(cited_value: str, expected_value: str) -> bool:
    expected_dec = _parse_numeric_decimal(expected_value)
    if expected_dec is not None:
        cited_dec = _parse_numeric_decimal(cited_value)
        if cited_dec is None:
            return False
        return cited_dec == expected_dec
    return cited_value.strip().upper() == expected_value.strip().upper()


def _find_unnegated_contradiction(text: str, pattern: re.Pattern[str]) -> str | None:
    """Return the matched contradiction phrase if not negated earlier in the same clause."""
    for match in pattern.finditer(text):
        prefix_start = max(0, match.start() - 40)
        prefix = text[prefix_start : match.start()]
        # Limit negation check to the current clause/sentence.
        for sep in (".", ";", "!", "?", "\n"):
            if sep in prefix:
                prefix = prefix.rsplit(sep, 1)[-1]
        if _NEGATION_RE.search(prefix):
            continue
        return match.group(0)
    return None


def verify_memo_grounding(
    memo: CreditMemoPayload,
    computed_metrics: dict[str, Any],
    verdict: Literal["PASS", "REFER", "FAIL"],
) -> tuple[bool, list[str]]:
    """Deterministically verify cited metric keys/values and verdict consistency."""
    evidence_map = build_evidence_map(computed_metrics)
    warnings: list[str] = []

    for cited in memo.cited_metrics:
        key = cited.metric_key.strip()
        if key not in evidence_map:
            warnings.append(f"Unknown cited metric_key '{key}' not present in deterministic run.")
            continue
        expected = evidence_map[key]
        if not _values_match(cited.reported_value, expected):
            warnings.append(
                f"Metric '{key}' drift: cited '{cited.reported_value}', expected '{expected}'."
            )

    pattern = _CONTRADICTION_PATTERNS.get(verdict)
    if pattern is not None:
        fields_to_scan = (
            ("executive_summary", memo.executive_summary),
            ("verdict_rationale", memo.verdict_rationale),
            *(
                (f"conditions_or_next_steps[{idx}]", item)
                for idx, item in enumerate(memo.conditions_or_next_steps)
            ),
        )
        for field_name, text in fields_to_scan:
            hit = _find_unnegated_contradiction(text, pattern)
            if hit is not None:
                warnings.append(
                    f"Verdict contradiction in {field_name}: '{hit}' contradicts deterministic '{verdict}' verdict."
                )

    return (len(warnings) == 0, warnings)


def build_memo_prompts(
    application: dict[str, Any],
    run_row: dict[str, Any],
) -> tuple[str, str]:
    """Construct strict system and user prompts strictly from deterministic run outputs."""
    borrower_summary = {
        "legal_name": application["legal_name"],
        "gstin": str(application["gstin"]).strip(),
        "industry": application["industry"],
        "gst_status": application["gst_status"],
        "registration_date": str(application["registration_date"]),
        "statement_start_date": str(application["statement_start_date"]),
        "statement_end_date": str(application["statement_end_date"]),
    }
    evidence_map = build_evidence_map(run_row["computed_metrics"])
    policy_version = run_row["policy_snapshot"].get("policy_version", "unknown")

    evidence_lines = "\n".join(f"- {k}: {v}" for k, v in sorted(evidence_map.items()))
    user_prompt = (
        f"Policy Version: {policy_version}\n"
        f"Deterministic BRE Verdict: {run_row['overall_decision']}\n\n"
        f"Borrower Metadata:\n{json.dumps(borrower_summary, indent=2)}\n\n"
        f"Verified Deterministic Evidence (use these exact metric_key and value strings in cited_metrics):\n"
        f"{evidence_lines}\n\n"
        f"Rule Evaluations:\n{json.dumps(run_row['rule_flags'], indent=2)}\n\n"
        "Draft the structured JSON Credit Assessment Memo adhering strictly to the verdict and exact evidence above."
    )
    return SYSTEM_PROMPT, user_prompt


def _call_gemini_sdk(
    system_prompt: str,
    user_prompt: str,
    model_name: str,
    json_schema: dict[str, Any],
    api_key: str,
) -> str:
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=api_key)
    config = types.GenerateContentConfig(
        system_instruction=system_prompt,
        response_mime_type="application/json",
        response_json_schema=json_schema,
        temperature=0.0,
    )
    response = client.models.generate_content(
        model=model_name,
        contents=user_prompt,
        config=config,
    )
    return response.text or ""


def _generate_with_retry(
    generator: MemoGenerator,
    system_prompt: str,
    user_prompt: str,
    model_name: str,
) -> CreditMemoPayload:
    json_schema = CreditMemoPayload.model_json_schema()
    last_error: Exception | None = None

    for _attempt in range(MAX_GENERATION_ATTEMPTS):
        try:
            raw_text = generator(system_prompt, user_prompt, model_name, json_schema)
            if not raw_text or not raw_text.strip():
                raise MemoGenerationError("LLM returned an empty response.")
            return CreditMemoPayload.model_validate_json(raw_text)
        except (ValidationError, MemoGenerationError, ValueError) as exc:
            last_error = exc
        except Exception as exc:
            last_error = exc

    raise MemoGenerationError(
        f"Failed to generate a valid credit memo after {MAX_GENERATION_ATTEMPTS} attempts: {last_error}"
    ) from last_error


def generate_credit_memo(
    db: Session,
    application_id: UUID,
    run_id: UUID | None = None,
    generator: MemoGenerator | None = None,
) -> CreditMemoResponse:
    """Generate, validate, ground-check, persist, and return a Credit Assessment Memo."""
    application = repository.get_application_with_summary(db, application_id)
    if application is None:
        raise ApplicationNotFoundError(f"Application {application_id} not found.")

    if run_id is not None:
        run_row = repository.get_underwriting_run_by_id(db, application_id, run_id)
        if run_row is None:
            raise RunNotFoundError(
                f"Underwriting run {run_id} not found for application {application_id}."
            )
    else:
        run_row = repository.get_latest_underwriting_run(db, application_id)
        if run_row is None:
            raise RunNotFoundError(f"No underwriting runs found for application {application_id}.")

    current_settings = get_settings()
    model_used = current_settings.gemini_model

    if generator is None:
        api_key = current_settings.gemini_api_key
        if not api_key:
            raise MemoConfigError("GEMINI_API_KEY is not configured.")

        def _live_generator(
            sys_prompt: str,
            usr_prompt: str,
            model_name: str,
            schema: dict[str, Any],
        ) -> str:
            return _call_gemini_sdk(sys_prompt, usr_prompt, model_name, schema, api_key)

        active_generator: MemoGenerator = _live_generator
    else:
        active_generator = generator

    system_prompt, user_prompt = build_memo_prompts(application, run_row)
    memo_payload = _generate_with_retry(active_generator, system_prompt, user_prompt, model_used)

    verdict: Literal["PASS", "REFER", "FAIL"] = run_row["overall_decision"]
    grounding_passed, grounding_warnings = verify_memo_grounding(
        memo=memo_payload,
        computed_metrics=run_row["computed_metrics"],
        verdict=verdict,
    )

    cam_memo_json = {
        "memo": memo_payload.model_dump(mode="json"),
        "grounding_passed": grounding_passed,
        "grounding_warnings": grounding_warnings,
    }

    try:
        repository.update_underwriting_run_memo(
            db=db,
            run_id=run_row["id"],
            cam_memo=cam_memo_json,
            llm_model=model_used,
            prompt_version=PROMPT_VERSION,
        )
        db.commit()
    except Exception:
        db.rollback()
        raise

    return CreditMemoResponse(
        run_id=run_row["id"],
        application_id=application_id,
        verdict=verdict,
        model_used=model_used,
        prompt_version=PROMPT_VERSION,
        grounding_passed=grounding_passed,
        grounding_warnings=grounding_warnings,
        memo=memo_payload,
    )
