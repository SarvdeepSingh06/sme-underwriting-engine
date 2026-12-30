export type GstStatus = "ACTIVE" | "SUSPENDED" | "CANCELLED";
export type FilingFrequency = "MONTHLY" | "QRMP";
export type AccountType = "CURRENT" | "CC_OD";
export type Verdict = "PASS" | "REFER" | "FAIL";
export type RuleSeverity = "HARD_KNOCKOUT" | "SOFT_FLAG";

export interface BorrowerCreate {
  legal_name: string;
  gstin: string;
  pan: string;
  gst_status: GstStatus;
  registration_date: string;
  filing_frequency: FilingFrequency;
  industry: string;
}

export interface ApplicationDetailsCreate {
  requested_loan_amount: string;
  requested_tenure_months: number;
  account_type: AccountType;
  sanctioned_od_limit: string;
  opening_balance: string;
  statement_start_date: string;
  statement_end_date: string;
  promoter_cibil_score: number | null;
  max_dpd_12m: number;
  data_source: string;
}

export interface CreateApplicationRequest {
  borrower: BorrowerCreate;
  application: ApplicationDetailsCreate;
}

export interface CreateApplicationResponse {
  application_id: string;
  borrower_id: string;
}

export interface TamperMismatch {
  row_number: number;
  txn_date: string;
  expected_balance: string;
  actual_balance: string;
  delta: string;
}

export interface DatasetIngestStats {
  rows_parsed: number;
  rows_inserted: number;
  rows_skipped_duplicate: number;
}

export interface IngestResponse {
  application_id: string;
  rows_inserted: number;
  rows_skipped_duplicate: number;
  tamper_detected: boolean;
  tamper_mismatches: TamperMismatch[];
  tag_counts: Record<string, number>;
  bank_transactions: DatasetIngestStats;
  gstr1_sales: DatasetIngestStats;
  gstr_monthly_summary: DatasetIngestStats;
}

export interface CashFlowMetrics {
  statement_days: number;
  statement_months: number;
  average_bank_balance: string;
  proposed_emi: string;
  abb_to_proposed_emi_ratio: string;
  od_utilization_pct: string;
  total_credits: string;
  total_debits: string;
  total_operating_inflows: string;
  total_operating_outflows: string;
  adjusted_operating_inflows: string;
  adjusted_operating_outflows: string;
  monthly_avg_operating_inflow: string;
  monthly_avg_operating_outflow: string;
  monthly_avg_adjusted_inflow: string;
  net_operating_cash_flow: string;
  inward_bounce_count: number;
  outward_bounce_count: number;
  total_emi_outflow: string;
  monthly_avg_emi_outflow: string;
  emi_to_inflow_pct: string;
  cash_deposit_total: string;
  cash_deposit_ratio_pct: string;
  self_transfer_count: number;
  self_transfer_inflows: string;
  self_transfer_outflows: string;
  circular_pair_count: number;
  circular_flow_amount: string;
  balance_tamper_detected: boolean;
}

export interface GstReconciliationMetrics {
  gstr1_total_taxable_value: string;
  gstr3b_total_turnover: string;
  gstr2b_itc_available: string;
  gstr3b_itc_claimed: string;
  tax_paid_itc: string;
  tax_paid_cash: string;
  top_buyer_name: string | null;
  top_buyer_gstin: string | null;
  top_buyer_share_pct: string;
  top_3_buyers_share_pct: string;
  gst_bank_variance_pct: string;
  itc_mismatch_pct: string;
  cash_tax_ratio_pct: string;
  late_gst_filings_count: number;
}

export interface BorrowerFacts {
  gst_status: GstStatus;
  business_vintage_months: number;
  promoter_cibil_score: number | null;
  max_dpd_12m: number;
  account_type: AccountType;
  sanctioned_od_limit: string;
  requested_loan_amount: string;
  requested_tenure_months: number;
}

export interface ComputedMetrics {
  cash_flow: CashFlowMetrics;
  gst: GstReconciliationMetrics;
  borrower: BorrowerFacts;
}

export interface RuleEvaluation {
  rule_id: string;
  severity: RuleSeverity;
  passed: boolean;
  actual_value: string;
  threshold: string;
  reason: string;
}

export interface UnderwritingRunResponse {
  id: string;
  application_id: string;
  policy_snapshot: Record<string, unknown> & { policy_version?: string };
  computed_metrics: ComputedMetrics;
  rule_flags: RuleEvaluation[];
  overall_decision: Verdict;
  cam_memo: Record<string, unknown> | null;
  llm_model: string | null;
  prompt_version: string | null;
  created_at: string;
}

export interface CitedMetric {
  metric_key: string;
  reported_value: string;
}

export interface CreditMemoPayload {
  executive_summary: string;
  verdict_rationale: string;
  key_strengths: string[];
  key_risks: string[];
  conditions_or_next_steps: string[];
  cited_metrics: CitedMetric[];
}

export interface CreditMemoResponse {
  run_id: string;
  application_id: string;
  verdict: Verdict;
  model_used: string;
  prompt_version: string;
  grounding_passed: boolean;
  grounding_warnings: string[];
  memo: CreditMemoPayload;
}

export const API_BASE_URL = (
  import.meta.env.VITE_API_BASE_URL || "http://127.0.0.1:8000"
).replace(/\/+$/, "");

export class ApiError extends Error {
  status: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

async function parseErrorDetail(response: Response): Promise<string> {
  try {
    const data = await response.json();
    if (typeof data?.detail === "string") {
      return data.detail;
    }
    if (data?.detail) {
      return JSON.stringify(data.detail);
    }
  } catch {
    // Fall through to status text.
  }
  return response.statusText || `Request failed with HTTP ${response.status}`;
}

export async function createApplication(
  payload: CreateApplicationRequest
): Promise<CreateApplicationResponse> {
  const response = await fetch(`${API_BASE_URL}/applications`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!response.ok) {
    throw new ApiError(response.status, await parseErrorDetail(response));
  }
  return response.json() as Promise<CreateApplicationResponse>;
}

export async function ingestApplication(
  applicationId: string,
  files: {
    bankStatement: File;
    gstr1Sales: File;
    gstrMonthlySummary: File;
  }
): Promise<IngestResponse> {
  const formData = new FormData();
  formData.append("bank_statement", files.bankStatement);
  formData.append("gstr1_sales", files.gstr1Sales);
  formData.append("gstr_monthly_summary", files.gstrMonthlySummary);

  const response = await fetch(
    `${API_BASE_URL}/applications/${encodeURIComponent(applicationId)}/ingest`,
    {
      method: "POST",
      body: formData,
    }
  );
  if (!response.ok) {
    throw new ApiError(response.status, await parseErrorDetail(response));
  }
  return response.json() as Promise<IngestResponse>;
}

export async function underwriteApplication(
  applicationId: string
): Promise<UnderwritingRunResponse> {
  const response = await fetch(
    `${API_BASE_URL}/applications/${encodeURIComponent(applicationId)}/underwrite`,
    {
      method: "POST",
    }
  );
  if (!response.ok) {
    throw new ApiError(response.status, await parseErrorDetail(response));
  }
  return response.json() as Promise<UnderwritingRunResponse>;
}

export async function generateCreditMemo(
  applicationId: string,
  runId?: string
): Promise<CreditMemoResponse> {
  const query = runId ? `?run_id=${encodeURIComponent(runId)}` : "";
  const response = await fetch(
    `${API_BASE_URL}/applications/${encodeURIComponent(applicationId)}/memo${query}`,
    {
      method: "POST",
    }
  );
  if (!response.ok) {
    throw new ApiError(response.status, await parseErrorDetail(response));
  }
  return response.json() as Promise<CreditMemoResponse>;
}
