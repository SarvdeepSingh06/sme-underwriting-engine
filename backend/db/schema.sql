CREATE EXTENSION IF NOT EXISTS "pgcrypto";

-- 1. Legal SME Entity
CREATE TABLE borrowers (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    legal_name TEXT NOT NULL,
    gstin CHAR(15) UNIQUE NOT NULL,
    pan CHAR(10) NOT NULL,
    gst_status TEXT NOT NULL CHECK (gst_status IN ('ACTIVE', 'SUSPENDED', 'CANCELLED')),
    registration_date DATE NOT NULL,
    filing_frequency TEXT NOT NULL CHECK (filing_frequency IN ('MONTHLY', 'QRMP')),
    industry TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 2. Specific Loan Application + Bank Metadata + Optional Bureau Stub
CREATE TABLE applications (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    borrower_id UUID NOT NULL REFERENCES borrowers(id) ON DELETE CASCADE,
    requested_loan_amount NUMERIC(14,2) NOT NULL CHECK (requested_loan_amount > 0),
    requested_tenure_months INT NOT NULL CHECK (requested_tenure_months > 0),
    account_type TEXT NOT NULL CHECK (account_type IN ('CURRENT', 'CC_OD')),
    sanctioned_od_limit NUMERIC(14,2) NOT NULL DEFAULT 0.00,
    opening_balance NUMERIC(14,2) NOT NULL,
    statement_start_date DATE NOT NULL,
    statement_end_date DATE NOT NULL,
    promoter_cibil_score INT CHECK (promoter_cibil_score BETWEEN 300 AND 900),
    max_dpd_12m INT DEFAULT 0,
    data_source TEXT NOT NULL DEFAULT 'CSV_UPLOAD',
    consent_timestamp TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 3. Normalized Bank Transactions (Idempotent + Audit-Tagged)
CREATE TABLE bank_transactions (
    id BIGSERIAL PRIMARY KEY,
    application_id UUID NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
    txn_date DATE NOT NULL,
    narration TEXT NOT NULL,
    debit NUMERIC(14,2) NOT NULL DEFAULT 0.00 CHECK (debit >= 0),
    credit NUMERIC(14,2) NOT NULL DEFAULT 0.00 CHECK (credit >= 0),
    running_balance NUMERIC(14,2) NOT NULL,
    category TEXT NOT NULL DEFAULT 'UNCATEGORIZED',
    categorized_by TEXT NOT NULL DEFAULT 'UNSET' CHECK (categorized_by IN ('UNSET', 'REGEX', 'LLM', 'MANUAL')),
    counterparty_name TEXT,
    is_bounce BOOLEAN NOT NULL DEFAULT FALSE,
    row_hash CHAR(64) NOT NULL,
    UNIQUE (application_id, row_hash)
);

CREATE INDEX idx_bank_txns_app_date ON bank_transactions (application_id, txn_date);

-- 4. GSTR-1 Invoice-Level Outward B2B Sales
CREATE TABLE gstr1_sales (
    id BIGSERIAL PRIMARY KEY,
    application_id UUID NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
    return_period CHAR(7) NOT NULL, -- 'YYYY-MM'
    buyer_gstin CHAR(15) NOT NULL,
    buyer_name TEXT NOT NULL,
    invoice_number TEXT NOT NULL,
    invoice_date DATE NOT NULL,
    taxable_value NUMERIC(14,2) NOT NULL,
    tax_amount NUMERIC(14,2) NOT NULL DEFAULT 0.00,
    row_hash CHAR(64) NOT NULL,
    UNIQUE (application_id, row_hash)
);

CREATE INDEX idx_gstr1_app_period ON gstr1_sales (application_id, return_period);

-- 5. Monthly GSTR-2B & GSTR-3B Summary
CREATE TABLE gstr_monthly_summary (
    id BIGSERIAL PRIMARY KEY,
    application_id UUID NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
    return_period CHAR(7) NOT NULL, -- 'YYYY-MM'
    gstr3b_turnover NUMERIC(14,2) NOT NULL,
    gstr2b_itc_available NUMERIC(14,2) NOT NULL,
    gstr3b_itc_claimed NUMERIC(14,2) NOT NULL,
    tax_paid_itc NUMERIC(14,2) NOT NULL DEFAULT 0.00,
    tax_paid_cash NUMERIC(14,2) NOT NULL DEFAULT 0.00,
    due_date DATE NOT NULL,
    actual_filing_date DATE NOT NULL,
    UNIQUE (application_id, return_period)
);

-- 6. Immutable Underwriting Run Snapshots (Full Audit Lineage)
CREATE TABLE underwriting_runs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    application_id UUID NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
    policy_snapshot JSONB NOT NULL,
    computed_metrics JSONB NOT NULL,
    rule_flags JSONB NOT NULL,
    overall_decision TEXT NOT NULL CHECK (overall_decision IN ('PASS', 'REFER', 'FAIL')),
    cam_memo JSONB,
    llm_model TEXT,
    prompt_version TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);