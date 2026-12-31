# SME Bank Statement & GST Underwriting Engine (v1.0)

A deterministic Indian MSME cash-flow underwriting backend and single-screen React workbench combining bank statement ingestion, running-balance tamper checks, GST reconciliation (GSTR-1 / 2B / 3B), a policy-driven Business Rules Engine (BRE), and a strictly grounded Gemini Credit Assessment Memo (CAM) narrator.

> **Core design principle:** Every number, ratio, total, balance, and credit verdict is computed deterministically in Python (`decimal.Decimal`) and PostgreSQL (`NUMERIC(14,2)`). The LLM never sees raw transactions and never makes or overrides credit decisions.

---

## Problem & Architecture

Indian MSME credit underwriting traditionally relies on manual spreadsheet analysis across multi-month bank statements and GST returns—slow, error-prone, and difficult to audit. This engine automates the end-to-end credit evaluation workflow while enforcing a hard architectural boundary between **deterministic financial math** and **probabilistic AI narration**.

```mermaid
flowchart TD
    UI["React + Vite Workbench<br/>(frontend/)"] --> API["FastAPI Thin Routes<br/>(backend/app/api/routes.py)"]

    subgraph DET["Deterministic Core (Zero LLM / Zero float)"]
        ING["CSV Ingestion, Tamper Check &<br/>SHA-256 Deduplication<br/>(services/ingestion.py + tagger.py)"]
        DB[("PostgreSQL / Supabase<br/>6 Tables, NUMERIC(14,2) & JSONB")]
        MET["Cash-Flow & GST Reconciliation<br/>Carry-Forward ABB, Circular Exclusion<br/>(services/metrics.py)"]
        POL[("default_policy.json<br/>(v1.0-sme-unsecured)")]
        BRE["Policy-Driven BRE<br/>6 Hard Knockouts + 10 Soft Flags<br/>FAIL > REFER > PASS<br/>(services/bre.py)"]

        ING -->|ON CONFLICT DO NOTHING| DB
        DB --> MET
        POL --> BRE
        MET --> BRE
        BRE -->|Immutable JSONB Snapshot| DB
    end

    subgraph AI["Constrained AI Narration Layer"]
        PROMPT["Strict Context Builder<br/>Metrics + Rule Flags + Verdict Only<br/>(No Raw bank_transactions)"]
        LLM["Gemini Structured JSON<br/>google-genai / gemini-3.5-flash-lite<br/>Retry Once on Invalid JSON"]
        VER["Post-Generation Grounding Verifier<br/>Exact Decimal Citations &<br/>Verdict Consistency Check<br/>(services/memo.py)"]

        PROMPT --> LLM --> VER
    end

    API --> ING
    API --> MET
    DB -->|Persisted underwriting_runs Snapshot| PROMPT
    VER -->|Persist cam_memo + grounding metadata| DB
    VER --> API
```

**Layered architecture (calls go downward only):**
- `backend/app/api/routes.py`: HTTP parsing, Pydantic validation, status codes only (no raw SQL or risk formulas).
- `backend/app/services/*`: Ingestion, compiled-regex tagging, metrics, BRE, underwriting orchestration, and memo generation/verification (no FastAPI imports or `HTTPException`).
- `backend/app/db/repository.py`: All database reads/writes (no HTTP logic or underwriting decisions).

---

## Engineering Invariants

- **Strict `Decimal`-only financial math:** All monetary values, percentages, and ratios run in Python `decimal.Decimal` (quantized to `0.01`, `ROUND_HALF_UP`) and PostgreSQL `NUMERIC(14,2)`. No Python `float` is used for money anywhere in the pipeline.
- **Calendar-day carry-forward ABB:** Average Bank Balance averages daily closing balances across every calendar day in `[statement_start_date, statement_end_date]` (carrying forward prior balances on zero-transaction days)—never transaction rows.
- **Idempotent ingestion via SHA-256 `row_hash`:** Re-uploading identical CSVs inserts zero duplicates via `ON CONFLICT DO NOTHING RETURNING id` (`bank_transactions` and `gstr1_sales` on `(application_id, row_hash)`; `gstr_monthly_summary` on `(application_id, return_period)`).
- **Running-balance tamper detection:** Every bank statement upload verifies `previous_balance + credit - debit == running_balance` chronologically and reports exact mismatches (`row_number`, `txn_date`, `expected_balance`, `actual_balance`, `delta`). Mismatches trigger the `balance_tamper_free` hard knockout during underwriting.
- **Policy-driven rules & immutable audit snapshots:** All 16 rules (6 `HARD_KNOCKOUT`, 10 `SOFT_FLAG`) load thresholds from [default_policy.json](backend/config/default_policy.json) (`v1.0-sme-unsecured`) with deterministic precedence (`FAIL > REFER > PASS`). Every run persists `policy_snapshot`, `computed_metrics`, and `rule_flags` as JSONB in `underwriting_runs`.
- **Zero raw transactions sent to the LLM:** Prompt construction in [memo.py](backend/app/services/memo.py) reads exclusively from the persisted `underwriting_runs` snapshot and borrower metadata—never `bank_transactions` or `gstr1_sales` rows.
- **Post-generation grounding verifier & graceful degradation:** Structured JSON responses from `google-genai` are validated with Pydantic v2 (retrying once on failure). A pure-Python guardrail checks every `cited_metrics` key/value with `Decimal` equality and scans narrative fields for verdict contradictions. Missing `GEMINI_API_KEY` (`503`) or upstream failures (`502`) degrade cleanly in the UI without breaking deterministic KPIs or BRE results.

---

## Visual Proof

All screenshots below are captured directly from the live React workbench connected to FastAPI, Supabase, and Gemini (`gemini-3.5-flash-lite`).

### 1. Healthy Profile (`PASS`)
Verdict banner (`Ledger Verified`, `132` rows inserted, `0` duplicates) and deterministic Cash-Flow & GST KPI grid:
![Healthy PASS Verdict Banner and KPI Grid](docs/screenshots/Screenshot%202026-12-31%20110929.png)

Deterministic BRE Audit Table (`0 failed · 16 passed`):
![Healthy PASS BRE Audit Table](docs/screenshots/Screenshot%202026-12-31%20110953.png)

Grounded Gemini Credit Assessment Memo (`Verified Grounded`, exact cited metric chips):
![Healthy PASS Grounded Credit Memo](docs/screenshots/Screenshot%202026-12-31%20111003.png)

### 2. Red-Flag Profile (`FAIL` + Live Tamper Detection)
`red_flag` CSVs evaluated against mismatched opening balance metadata demonstrate both real hard-knockout detection (`5 / 0` inward bounces, `3` circular pairs, `53.39%` GST-vs-bank variance, `23.00%` ITC mismatch) **and** expandable running-balance tamper detection (`delta = -₹6,90,000.00`):
![Red Flag FAIL Verdict Banner, Tamper Alert, and KPI Grid](docs/screenshots/Screenshot%202026-12-31%20111104.png)

Deterministic BRE Audit Table (`8 failed · 8 passed`, hard knockouts sorted at top):
![Red Flag FAIL BRE Audit Table](docs/screenshots/Screenshot%202026-12-31%20111116.png)

Grounded Gemini Credit Assessment Memo (`Verified Grounded`, verdict-consistent decline rationale):
![Red Flag FAIL Grounded Credit Memo](docs/screenshots/Screenshot%202026-12-31%20111127.png)

### 3. Live Idempotency Verification (Re-upload)
Re-uploading the exact same 3 CSV files returns `ROWS INSERTED: 0` and `ROWS SKIPPED DUPLICATE: 101` (`Bank 0/65 · G1 0/30 · Sum 0/6`) with all 4 pipeline steps completed:
![Idempotency Verification on Re-upload](docs/screenshots/Screenshot%202026-12-31%20111244.png)

---

## API Surface

| Method | Path | Purpose | Status Codes |
| :--- | :--- | :--- | :--- |
| `GET` | `/health` | Service and PostgreSQL readiness check (`SELECT 1`) | `200`, `503` |
| `POST` | `/applications` | Create borrower (or upsert by GSTIN) and loan application | `201`, `422` |
| `GET` | `/applications/{application_id}` | Fetch application/borrower metadata and row counts across all 3 data tables | `200`, `404` |
| `POST` | `/applications/{application_id}/ingest` | Multipart CSV upload (`bank_statement`, `gstr1_sales`, `gstr_monthly_summary`) with tamper check, regex tagging, and SHA-256 dedup | `200`, `400`, `404` |
| `POST` | `/applications/{application_id}/underwrite` | Run deterministic metrics, GST reconciliation, and BRE; persist immutable JSONB run snapshot | `200`, `400`, `404` |
| `GET` | `/applications/{application_id}/runs` | List persisted underwriting runs for an application (newest first) | `200`, `404` |
| `GET` | `/applications/{application_id}/runs/latest` | Fetch the most recent underwriting run | `200`, `404` |
| `POST` | `/applications/{application_id}/memo` | Generate, validate, ground-check, and persist Gemini CAM (optional `?run_id=` query param) | `200`, `404`, `502`, `503` |

---

## Synthetic Datasets

Deterministic 6-month datasets (`2026-06-01` to `2026-11-30`) generated via `scripts/generate_synthetic.py` (`random.seed(42)`, `Decimal`-only arithmetic). Each folder under `data/synthetic/` contains `metadata.json`, `bank_statement.csv`, `gstr1_sales.csv`, and `gstr_monthly_summary.csv`.

| Profile | Folder | Target Verdict | Key Characteristics |
| :--- | :--- | :--- | :--- |
| **Healthy** | `data/synthetic/healthy/` | `PASS` | `ACTIVE` GST, `67m` vintage, CIBIL `780`, `0` bounces, diversified buyers (`20.90%` top buyer), `4.45%` GST–bank variance, `-2.00%` ITC mismatch, all 16 rules pass |
| **Concentrated** | `data/synthetic/concentrated/` | `REFER` | `ACTIVE` GST, CIBIL `710`, `0` hard knockouts; `1` inward bounce, `52.24%` top buyer concentration, `88.80%` OD utilization (`CC_OD`), `24.71%` GST–bank variance |
| **Red Flag** | `data/synthetic/red_flag/` | `FAIL` | `5` inward bounces (hard knockout `> 3`), `3` circular debit/credit pairs, internal self-transfers, large GST–bank mismatch, `23.00%` ITC claimed excess over GSTR-2B, `4` late filings |

---

## Environment Variables

Copy `.env.example` to `.env` at the repository root:

| Variable | Required | Default | Description |
| :--- | :--- | :--- | :--- |
| `DATABASE_URL` | Yes | — | PostgreSQL / Supabase connection URI (`postgres://` and `postgresql://` auto-normalize to `postgresql+psycopg://`) |
| `GEMINI_API_KEY` | No (at startup) | `None` | Required only for live `POST /applications/{id}/memo` calls; deterministic endpoints work without it |
| `GEMINI_MODEL` | No | `gemini-3.5-flash-lite` | Model passed to `google-genai` for structured CAM generation |
| `CORS_ORIGINS` | No | `http://localhost:5173,http://127.0.0.1:5173` | Comma-separated allowed origins for `CORSMiddleware` |
| `VITE_API_BASE_URL` | No | `http://127.0.0.1:8000` | Backend base URL used by the React frontend |

---

## Local Quickstart & Test Commands (PowerShell)

### 1. Database Schema & Environment
1. Copy `.env.example` to `.env` and populate `DATABASE_URL` (plus optional `GEMINI_API_KEY`).
2. Apply [backend/db/schema.sql](backend/db/schema.sql) once to your PostgreSQL / Supabase database (creates all 6 tables: `borrowers`, `applications`, `bank_transactions`, `gstr1_sales`, `gstr_monthly_summary`, `underwriting_runs`).

### 2. Backend Setup, Synthetic Data & Tests
```powershell
# Create and activate virtual environment
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt

# (Optional) Regenerate deterministic synthetic datasets
.\.venv\Scripts\python.exe scripts\generate_synthetic.py

# Run full pytest suite (46 tests; default pytest never calls the live Gemini API)
Push-Location backend; ..\.venv\Scripts\pytest.exe -v; Pop-Location

# Start FastAPI server
Push-Location backend; ..\.venv\Scripts\uvicorn.exe app.main:app --reload --host 127.0.0.1 --port 8000; Pop-Location
```

### 3. Frontend Setup, Dev Server & Build
```powershell
Push-Location frontend
npm install
npm run dev      # Opens workbench at http://127.0.0.1:5173
npm run build    # Runs tsc --noEmit && vite build
Pop-Location
```

> **Windows path note:** `frontend/package.json` invokes `node ./node_modules/...` directly so folders containing `&` (like `SME&GST Engine`) work reliably in `cmd.exe` and PowerShell without shim-splitting errors.

---

## Scope Freeze (v1.0)
Intentionally excluded in v1: user authentication/OAuth, PDF OCR, microservices, Redis, Kafka, and vector databases.
