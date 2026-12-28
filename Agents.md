# AGENTS.md — SME Bank Statement & GST Underwriting Engine (v1)

## Project Overview
A production-grade Indian MSME cash-flow underwriting backend and single-screen underwriter dashboard.
Stack: Python 3.11+, FastAPI, Pydantic v2, PostgreSQL (SQLAlchemy 2.0 / psycopg), pytest, React + Vite (TypeScript).

## Non-Negotiable Engineering Invariants
1. **Deterministic Math vs. Probabilistic AI Boundary:**
   - NEVER use an LLM to compute financial metrics, ratios, totals, balances, or rule evaluations.
   - All arithmetic runs in deterministic Python (`decimal.Decimal`) and PostgreSQL (`NUMERIC(14,2)`). NEVER use Python `float` or SQL `DOUBLE PRECISION` for monetary amounts.
   - Restrict LLM calls strictly to: (a) batch classification of `UNCATEGORIZED` bank narrations missed by regex, and (b) drafting a strict-JSON Credit Assessment Memo (CAM) from pre-verified metrics and rule flags.

2. **Strict Layered Architecture (Calls Go Downward Only):**
   - `api/routes.py`: HTTP parsing, Pydantic validation, status codes only. NO raw SQL or risk formulas.
   - `services/*`: All ingestion, tagging, metrics, BRE, and LLM orchestration. NO `fastapi` imports or `HTTPException`.
   - `db/repository.py`: All database reads/writes. NO business decisions or HTTP logic.

3. **Data Integrity & Auditability:**
   - Enforce idempotency on `bank_transactions` and `gstr1_sales` using SHA-256 `row_hash` with `ON CONFLICT DO NOTHING`.
   - Average Bank Balance (ABB) MUST average daily closing balances across every calendar day in the statement window (carrying forward prior balances on zero-transaction days)—never average transaction rows.
   - Never hardcode credit risk thresholds in Python; load them from `policy.json` (or request override) and persist every underwriting run as an immutable JSONB snapshot in `underwriting_runs`.
   - Every LLM CAM response must pass Pydantic validation, verify cited `ref_id` values against provided evidence, retry once on failure, and degrade gracefully without breaking deterministic KPIs.

## Scope Guardrails (v1 Freeze)
- Do NOT add user authentication, OAuth, PDF OCR, microservices, Redis, Kafka, or vector databases in v1.
- Keep frontend minimal: single screen with sample-company switcher (`healthy`, `concentrated`, `red_flag`), CSV upload, KPI cards, policy flags, and cited CAM panel.

## Workflow & Verification
- Always produce an implementation plan and wait for approval before modifying multiple files.
- Keep diffs modular and small (one service or vertical slice per task).
- Run `pytest` after every backend change and ensure 100% of tests pass before finishing a task.