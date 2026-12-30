import { useMemo, useState } from "react";
import {
  API_BASE_URL,
  ApiError,
  type AccountType,
  type ApplicationDetailsCreate,
  type BorrowerCreate,
  type CreditMemoResponse,
  type FilingFrequency,
  type GstStatus,
  type IngestResponse,
  type RuleEvaluation,
  type UnderwritingRunResponse,
  createApplication,
  generateCreditMemo,
  ingestApplication,
  underwriteApplication,
} from "./api";
import {
  formatFileSize,
  formatINR,
  formatPct,
  formatRatio,
  formatRuleLabel,
} from "./format";
import { COMPANY_PRESETS, type PresetKey } from "./presets";

type PipelineStep = "idle" | "creating" | "ingesting" | "underwriting" | "memo" | "done" | "error";

const STEP_LABELS: { id: "creating" | "ingesting" | "underwriting" | "memo"; text: string }[] = [
  { id: "creating", text: "Creating application..." },
  { id: "ingesting", text: "Ingesting & verifying ledger..." },
  { id: "underwriting", text: "Running BRE..." },
  { id: "memo", text: "Generating grounded credit memo..." },
];

const STEP_ORDER: Record<string, number> = {
  creating: 1,
  ingesting: 2,
  underwriting: 3,
  memo: 4,
  done: 5,
};

function sortRulesFailedFirst(rules: RuleEvaluation[]): RuleEvaluation[] {
  return [...rules].sort((a, b) => {
    if (a.passed !== b.passed) return a.passed ? 1 : -1;
    if (a.severity !== b.severity) return a.severity === "HARD_KNOCKOUT" ? -1 : 1;
    return a.rule_id.localeCompare(b.rule_id);
  });
}

function getNumeric(value: string | undefined | null): number {
  const n = Number(value ?? 0);
  return Number.isFinite(n) ? n : 0;
}

export default function App() {
  const [activePreset, setActivePreset] = useState<PresetKey>("healthy");
  const [borrower, setBorrower] = useState<BorrowerCreate>(() => ({
    ...COMPANY_PRESETS.healthy.payload.borrower,
  }));
  const [application, setApplication] = useState<ApplicationDetailsCreate>(() => ({
    ...COMPANY_PRESETS.healthy.payload.application,
  }));

  const [bankFile, setBankFile] = useState<File | null>(null);
  const [gstr1File, setGstr1File] = useState<File | null>(null);
  const [summaryFile, setSummaryFile] = useState<File | null>(null);

  const [pipelineStep, setPipelineStep] = useState<PipelineStep>("idle");
  const [isReuploading, setIsReuploading] = useState(false);
  const [pipelineError, setPipelineError] = useState<string | null>(null);
  const [memoError, setMemoError] = useState<string | null>(null);

  const [applicationId, setApplicationId] = useState<string | null>(null);
  const [ingestResult, setIngestResult] = useState<IngestResponse | null>(null);
  const [runResult, setRunResult] = useState<UnderwritingRunResponse | null>(null);
  const [memoResult, setMemoResult] = useState<CreditMemoResponse | null>(null);
  const [showTamperDetails, setShowTamperDetails] = useState(false);

  const sortedRules = useMemo(
    () => (runResult ? sortRulesFailedFirst(runResult.rule_flags) : []),
    [runResult]
  );

  const isBusy =
    pipelineStep === "creating" ||
    pipelineStep === "ingesting" ||
    pipelineStep === "underwriting" ||
    pipelineStep === "memo" ||
    isReuploading;

  const filesReady = Boolean(bankFile && gstr1File && summaryFile);

  function applyPreset(key: PresetKey) {
    const preset = COMPANY_PRESETS[key];
    setActivePreset(key);
    setBorrower({ ...preset.payload.borrower });
    setApplication({ ...preset.payload.application });
    setPipelineError(null);
    setMemoError(null);
  }

  function updateBorrower<K extends keyof BorrowerCreate>(key: K, value: BorrowerCreate[K]) {
    setBorrower((prev) => ({ ...prev, [key]: value }));
  }

  function updateApplication<K extends keyof ApplicationDetailsCreate>(
    key: K,
    value: ApplicationDetailsCreate[K]
  ) {
    setApplication((prev) => ({ ...prev, [key]: value }));
  }

  async function handleRunUnderwriting() {
    if (!bankFile || !gstr1File || !summaryFile) {
      setPipelineError(
        "Please select all three CSV files: bank_statement.csv, gstr1_sales.csv, and gstr_monthly_summary.csv."
      );
      return;
    }

    setPipelineError(null);
    setMemoError(null);
    setRunResult(null);
    setMemoResult(null);
    setIngestResult(null);
    setShowTamperDetails(false);

    try {
      setPipelineStep("creating");
      const created = await createApplication({ borrower, application });
      setApplicationId(created.application_id);

      setPipelineStep("ingesting");
      const ingested = await ingestApplication(created.application_id, {
        bankStatement: bankFile,
        gstr1Sales: gstr1File,
        gstrMonthlySummary: summaryFile,
      });
      setIngestResult(ingested);

      setPipelineStep("underwriting");
      const run = await underwriteApplication(created.application_id);
      setRunResult(run);

      setPipelineStep("memo");
      try {
        const memo = await generateCreditMemo(created.application_id, run.id);
        setMemoResult(memo);
      } catch (err) {
        const message =
          err instanceof ApiError
            ? `Credit memo unavailable (HTTP ${err.status}): ${err.message}`
            : "Credit memo generation failed unexpectedly.";
        setMemoError(message);
      }

      setPipelineStep("done");
    } catch (err) {
      const message =
        err instanceof ApiError
          ? `HTTP ${err.status}: ${err.message}`
          : err instanceof Error
            ? err.message
            : "Unexpected error during underwriting pipeline.";
      setPipelineError(message);
      setPipelineStep("error");
    }
  }

  async function handleReupload() {
    if (!applicationId || !bankFile || !gstr1File || !summaryFile) {
      return;
    }
    setPipelineError(null);
    setIsReuploading(true);
    try {
      const reingested = await ingestApplication(applicationId, {
        bankStatement: bankFile,
        gstr1Sales: gstr1File,
        gstrMonthlySummary: summaryFile,
      });
      setIngestResult(reingested);
    } catch (err) {
      const message =
        err instanceof ApiError
          ? `Re-upload failed (HTTP ${err.status}): ${err.message}`
          : "Re-upload failed unexpectedly.";
      setPipelineError(message);
    } finally {
      setIsReuploading(false);
    }
  }

  const cf = runResult?.computed_metrics.cash_flow;
  const gst = runResult?.computed_metrics.gst;
  const br = runResult?.computed_metrics.borrower;
  const verdict = runResult?.overall_decision;
  const verdictClass = verdict ? verdict.toLowerCase() : "";
  const policyVersion =
    typeof runResult?.policy_snapshot?.policy_version === "string"
      ? runResult.policy_snapshot.policy_version
      : "—";

  const activeOrder = STEP_ORDER[pipelineStep] ?? 0;

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="brand">
          <h1>SME Bank Statement &amp; GST Underwriting Workbench</h1>
          <p>Deterministic cash-flow BRE with SHA-256 idempotency and grounded Gemini CAM</p>
        </div>
        <div className="topbar-meta">
          <span className="meta-pill mono">
            <span className="meta-dot" />
            API: {API_BASE_URL}
          </span>
          {applicationId && (
            <span className="meta-pill mono" title={applicationId}>
              App: {applicationId.slice(0, 8)}…
            </span>
          )}
        </div>
      </header>

      {/* Intake & Upload Bar */}
      <section className="card">
        <div className="card-header">
          <div>
            <h2 className="card-title">Intake &amp; Document Upload</h2>
            <span className="card-subtitle">
              Select a preset matching <code className="mono">data/synthetic/*/metadata.json</code>{" "}
              and upload its 3 CSV files
            </span>
          </div>
          <div className="preset-bar">
            <span className="preset-label">Presets:</span>
            {(["healthy", "concentrated", "red_flag"] as PresetKey[]).map((key) => {
              const preset = COMPANY_PRESETS[key];
              return (
                <button
                  key={key}
                  type="button"
                  className={`preset-btn ${activePreset === key ? "active" : ""}`}
                  onClick={() => applyPreset(key)}
                  disabled={isBusy}
                >
                  <span>{preset.label}</span>
                  <span className={`preset-tag ${preset.targetVerdict.toLowerCase()}`}>
                    {preset.targetVerdict}
                  </span>
                </button>
              );
            })}
          </div>
        </div>

        <div className="form-section-label">Borrower Metadata</div>
        <div className="form-grid">
          <div className="field span-2">
            <label htmlFor="legal_name">Legal Name</label>
            <input
              id="legal_name"
              value={borrower.legal_name}
              onChange={(e) => updateBorrower("legal_name", e.target.value)}
            />
          </div>
          <div className="field">
            <label htmlFor="gstin">GSTIN</label>
            <input
              id="gstin"
              className="mono"
              maxLength={15}
              value={borrower.gstin}
              onChange={(e) => updateBorrower("gstin", e.target.value.toUpperCase())}
            />
          </div>
          <div className="field">
            <label htmlFor="pan">PAN</label>
            <input
              id="pan"
              className="mono"
              maxLength={10}
              value={borrower.pan}
              onChange={(e) => updateBorrower("pan", e.target.value.toUpperCase())}
            />
          </div>
          <div className="field">
            <label htmlFor="gst_status">GST Status</label>
            <select
              id="gst_status"
              value={borrower.gst_status}
              onChange={(e) => updateBorrower("gst_status", e.target.value as GstStatus)}
            >
              <option value="ACTIVE">ACTIVE</option>
              <option value="SUSPENDED">SUSPENDED</option>
              <option value="CANCELLED">CANCELLED</option>
            </select>
          </div>
          <div className="field">
            <label htmlFor="registration_date">Registration Date</label>
            <input
              id="registration_date"
              type="date"
              value={borrower.registration_date}
              onChange={(e) => updateBorrower("registration_date", e.target.value)}
            />
          </div>
          <div className="field">
            <label htmlFor="filing_frequency">Filing Frequency</label>
            <select
              id="filing_frequency"
              value={borrower.filing_frequency}
              onChange={(e) =>
                updateBorrower("filing_frequency", e.target.value as FilingFrequency)
              }
            >
              <option value="MONTHLY">MONTHLY</option>
              <option value="QRMP">QRMP</option>
            </select>
          </div>
          <div className="field span-2">
            <label htmlFor="industry">Industry</label>
            <input
              id="industry"
              value={borrower.industry}
              onChange={(e) => updateBorrower("industry", e.target.value)}
            />
          </div>
        </div>

        <div className="form-section-label">Loan Application &amp; Statement Window</div>
        <div className="form-grid">
          <div className="field">
            <label htmlFor="requested_loan_amount">Requested Loan (INR)</label>
            <input
              id="requested_loan_amount"
              className="mono"
              value={application.requested_loan_amount}
              onChange={(e) => updateApplication("requested_loan_amount", e.target.value)}
            />
          </div>
          <div className="field">
            <label htmlFor="requested_tenure_months">Tenure (Months)</label>
            <input
              id="requested_tenure_months"
              type="number"
              className="mono"
              min={1}
              value={application.requested_tenure_months}
              onChange={(e) =>
                updateApplication("requested_tenure_months", Number(e.target.value) || 0)
              }
            />
          </div>
          <div className="field">
            <label htmlFor="account_type">Account Type</label>
            <select
              id="account_type"
              value={application.account_type}
              onChange={(e) => updateApplication("account_type", e.target.value as AccountType)}
            >
              <option value="CURRENT">CURRENT</option>
              <option value="CC_OD">CC_OD</option>
            </select>
          </div>
          <div className="field">
            <label htmlFor="sanctioned_od_limit">Sanctioned OD Limit</label>
            <input
              id="sanctioned_od_limit"
              className="mono"
              value={application.sanctioned_od_limit}
              onChange={(e) => updateApplication("sanctioned_od_limit", e.target.value)}
            />
          </div>
          <div className="field">
            <label htmlFor="opening_balance">Opening Balance</label>
            <input
              id="opening_balance"
              className="mono"
              value={application.opening_balance}
              onChange={(e) => updateApplication("opening_balance", e.target.value)}
            />
          </div>
          <div className="field">
            <label htmlFor="statement_start_date">Statement Start</label>
            <input
              id="statement_start_date"
              type="date"
              value={application.statement_start_date}
              onChange={(e) => updateApplication("statement_start_date", e.target.value)}
            />
          </div>
          <div className="field">
            <label htmlFor="statement_end_date">Statement End</label>
            <input
              id="statement_end_date"
              type="date"
              value={application.statement_end_date}
              onChange={(e) => updateApplication("statement_end_date", e.target.value)}
            />
          </div>
          <div className="field">
            <label htmlFor="promoter_cibil_score">Promoter CIBIL</label>
            <input
              id="promoter_cibil_score"
              type="number"
              className="mono"
              min={300}
              max={900}
              value={application.promoter_cibil_score ?? ""}
              onChange={(e) =>
                updateApplication(
                  "promoter_cibil_score",
                  e.target.value === "" ? null : Number(e.target.value)
                )
              }
            />
          </div>
          <div className="field">
            <label htmlFor="max_dpd_12m">Max DPD (12m)</label>
            <input
              id="max_dpd_12m"
              type="number"
              className="mono"
              min={0}
              value={application.max_dpd_12m}
              onChange={(e) => updateApplication("max_dpd_12m", Number(e.target.value) || 0)}
            />
          </div>
        </div>

        <div className="form-section-label">Required CSV Files</div>
        <div className="upload-grid">
          <label className={`file-box ${bankFile ? "ready" : ""}`}>
            <span className="file-box-title">bank_statement.csv</span>
            <span className="file-box-meta">
              {bankFile
                ? `${bankFile.name} (${formatFileSize(bankFile.size)})`
                : "Click to choose bank statement CSV"}
            </span>
            <input
              type="file"
              accept=".csv,text/csv"
              onChange={(e) => setBankFile(e.target.files?.[0] ?? null)}
            />
          </label>

          <label className={`file-box ${gstr1File ? "ready" : ""}`}>
            <span className="file-box-title">gstr1_sales.csv</span>
            <span className="file-box-meta">
              {gstr1File
                ? `${gstr1File.name} (${formatFileSize(gstr1File.size)})`
                : "Click to choose GSTR-1 sales CSV"}
            </span>
            <input
              type="file"
              accept=".csv,text/csv"
              onChange={(e) => setGstr1File(e.target.files?.[0] ?? null)}
            />
          </label>

          <label className={`file-box ${summaryFile ? "ready" : ""}`}>
            <span className="file-box-title">gstr_monthly_summary.csv</span>
            <span className="file-box-meta">
              {summaryFile
                ? `${summaryFile.name} (${formatFileSize(summaryFile.size)})`
                : "Click to choose GSTR-2B/3B summary CSV"}
            </span>
            <input
              type="file"
              accept=".csv,text/csv"
              onChange={(e) => setSummaryFile(e.target.files?.[0] ?? null)}
            />
          </label>
        </div>

        <div className="action-bar">
          <div className="action-buttons">
            <button
              type="button"
              className="btn btn-primary"
              disabled={!filesReady || isBusy}
              onClick={handleRunUnderwriting}
            >
              {pipelineStep !== "idle" && pipelineStep !== "done" && pipelineStep !== "error" ? (
                <>
                  <span className="spinner" />
                  Processing…
                </>
              ) : (
                "Run Underwriting"
              )}
            </button>
            <button
              type="button"
              className="btn btn-secondary"
              disabled={!applicationId || !filesReady || isBusy}
              onClick={handleReupload}
            >
              {isReuploading ? (
                <>
                  <span className="spinner" />
                  Re-uploading…
                </>
              ) : (
                "Re-upload CSVs (Verify Idempotency)"
              )}
            </button>
          </div>

          {pipelineStep !== "idle" && (
            <div className="stepper" aria-live="polite">
              {STEP_LABELS.map((step, idx) => {
                const order = idx + 1;
                const isActive = pipelineStep === step.id;
                const isDone =
                  activeOrder > order && !(step.id === "memo" && memoError);
                const isWarn = step.id === "memo" && Boolean(memoError);
                const cls = isActive
                  ? "active"
                  : isWarn
                    ? "warn"
                    : isDone
                      ? "done"
                      : "";
                return (
                  <span key={step.id} className={`step-chip ${cls}`}>
                    {isActive && <span className="spinner" />}
                    {step.text}
                  </span>
                );
              })}
            </div>
          )}
        </div>

        {pipelineError && (
          <div className="alert alert-error" role="alert">
            <strong>Pipeline Error:</strong> {pipelineError}
          </div>
        )}
      </section>

      {!runResult && !ingestResult && (
        <section className="card empty-state">
          <h2>Ready to Underwrite</h2>
          <p>
            Choose a preset above, attach the 3 CSV files, and click{" "}
            <strong>Run Underwriting</strong> to inspect deterministic KPIs, BRE flags, and the
            grounded Gemini credit memo.
          </p>
        </section>
      )}

      {/* Section 1: Verdict & Integrity Banner */}
      {(runResult || ingestResult) && (
        <section className="card">
          <div className="verdict-banner">
            <div className={`verdict-badge ${verdictClass || "neutral"}`}>
              <span className="verdict-badge-label">BRE Decision</span>
              <span className="verdict-badge-value">{verdict ?? "—"}</span>
            </div>

            <div className="banner-stats">
              <div className="banner-stat">
                <span className="banner-stat-label">Policy Version</span>
                <span className="banner-stat-value">{policyVersion}</span>
              </div>
              <div className="banner-stat">
                <span className="banner-stat-label">Rows Inserted</span>
                <span className="banner-stat-value">
                  {ingestResult ? ingestResult.rows_inserted : "—"}
                </span>
              </div>
              <div className="banner-stat">
                <span className="banner-stat-label">Rows Skipped Duplicate</span>
                <span className="banner-stat-value">
                  {ingestResult ? ingestResult.rows_skipped_duplicate : "—"}
                </span>
              </div>
              {ingestResult && (
                <div className="banner-stat">
                  <span className="banner-stat-label">Table Breakdown (I / S)</span>
                  <span className="banner-stat-value" style={{ fontSize: "12.5px" }}>
                    Bank {ingestResult.bank_transactions.rows_inserted}/
                    {ingestResult.bank_transactions.rows_skipped_duplicate} · G1{" "}
                    {ingestResult.gstr1_sales.rows_inserted}/
                    {ingestResult.gstr1_sales.rows_skipped_duplicate} · Sum{" "}
                    {ingestResult.gstr_monthly_summary.rows_inserted}/
                    {ingestResult.gstr_monthly_summary.rows_skipped_duplicate}
                  </span>
                </div>
              )}
            </div>

            <div className="integrity-block">
              {ingestResult && (
                <span
                  className={`status-badge ${ingestResult.tamper_detected ? "fail" : "pass"}`}
                >
                  {ingestResult.tamper_detected ? "Tamper Detected" : "Ledger Verified"}
                </span>
              )}
              {ingestResult?.tamper_detected && (
                <button
                  type="button"
                  className="btn-link"
                  onClick={() => setShowTamperDetails((v) => !v)}
                >
                  {showTamperDetails
                    ? "Hide mismatch details"
                    : `Show ${ingestResult.tamper_mismatches.length} mismatch(es)`}
                </button>
              )}
            </div>
          </div>

          {ingestResult?.tamper_detected && showTamperDetails && (
            <div className="mismatch-panel">
              <div className="table-wrap">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>Row #</th>
                      <th>Date</th>
                      <th>Expected Balance</th>
                      <th>Actual Balance</th>
                      <th>Delta</th>
                    </tr>
                  </thead>
                  <tbody>
                    {ingestResult.tamper_mismatches.map((m) => (
                      <tr key={`${m.row_number}-${m.txn_date}`} className="row-fail-hard">
                        <td className="mono">{m.row_number}</td>
                        <td className="mono">{m.txn_date}</td>
                        <td className="mono">{formatINR(m.expected_balance)}</td>
                        <td className="mono">{formatINR(m.actual_balance)}</td>
                        <td className="mono">{formatINR(m.delta)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </section>
      )}

      {/* Section 2: Cash-Flow & GST Metrics Grid */}
      {cf && gst && br && (
        <section className="card">
          <div className="card-header">
            <h2 className="card-title">Cash-Flow &amp; GST Reconciliation Metrics</h2>
            <span className="card-subtitle mono">
              {cf.statement_days} calendar days ({cf.statement_months}m) · {br.account_type} · CIBIL{" "}
              {br.promoter_cibil_score ?? "N/A"} · Vintage {br.business_vintage_months}m
            </span>
          </div>

          <div className="kpi-grid">
            <div className="kpi-card">
              <span className="kpi-label">Average Bank Balance (ABB)</span>
              <span className="kpi-value">{formatINR(cf.average_bank_balance)}</span>
              <span className="kpi-sub mono">
                Coverage: {formatRatio(cf.abb_to_proposed_emi_ratio)} · Proposed EMI{" "}
                {formatINR(cf.proposed_emi)}
              </span>
            </div>

            <div className="kpi-card">
              <span className="kpi-label">Monthly Avg Operating Inflow</span>
              <span className="kpi-value">{formatINR(cf.monthly_avg_operating_inflow)}</span>
              <span className="kpi-sub mono">
                Adjusted: {formatINR(cf.monthly_avg_adjusted_inflow)}/mo
              </span>
            </div>

            <div className="kpi-card">
              <span className="kpi-label">Monthly Avg Operating Outflow</span>
              <span className="kpi-value">{formatINR(cf.monthly_avg_operating_outflow)}</span>
              <span className="kpi-sub mono">
                Total: {formatINR(cf.total_operating_outflows)}
              </span>
            </div>

            <div className="kpi-card">
              <span className="kpi-label">Net Operating Cash Flow</span>
              <span
                className={`kpi-value ${getNumeric(cf.net_operating_cash_flow) < 0 ? "danger" : ""}`}
              >
                {formatINR(cf.net_operating_cash_flow)}
              </span>
              <span className="kpi-sub mono">
                Adj Inflows: {formatINR(cf.adjusted_operating_inflows)}
              </span>
            </div>

            <div className="kpi-card">
              <span className="kpi-label">Inward / Outward Bounces</span>
              <span
                className={`kpi-value ${
                  cf.inward_bounce_count > 3
                    ? "danger"
                    : cf.inward_bounce_count > 0
                      ? "warn"
                      : ""
                }`}
              >
                {cf.inward_bounce_count} / {cf.outward_bounce_count}
              </span>
              <span className="kpi-sub">6-month statement window</span>
            </div>

            <div className="kpi-card">
              <span className="kpi-label">Total EMI Outflow</span>
              <span className="kpi-value">{formatINR(cf.total_emi_outflow)}</span>
              <span className="kpi-sub mono">
                {formatINR(cf.monthly_avg_emi_outflow)}/mo · EMI/Inflow{" "}
                {formatPct(cf.emi_to_inflow_pct)}
              </span>
            </div>

            <div className="kpi-card">
              <span className="kpi-label">Self-Transfer Exclusions</span>
              <span className="kpi-value">{cf.self_transfer_count} txns</span>
              <span className="kpi-sub mono">
                In {formatINR(cf.self_transfer_inflows)} · Out{" "}
                {formatINR(cf.self_transfer_outflows)}
              </span>
            </div>

            <div className="kpi-card">
              <span className="kpi-label">Circular-Flow Exclusions</span>
              <span className={`kpi-value ${cf.circular_pair_count > 1 ? "danger" : ""}`}>
                {cf.circular_pair_count} pair(s)
              </span>
              <span className="kpi-sub mono">Amount: {formatINR(cf.circular_flow_amount)}</span>
            </div>

            <div className="kpi-card">
              <span className="kpi-label">Top Buyer Share %</span>
              <span
                className={`kpi-value ${getNumeric(gst.top_buyer_share_pct) > 35 ? "warn" : ""}`}
              >
                {formatPct(gst.top_buyer_share_pct)}
              </span>
              <span className="kpi-sub">
                {gst.top_buyer_name ?? "—"} · Top 3: {formatPct(gst.top_3_buyers_share_pct)}
              </span>
            </div>

            <div className="kpi-card">
              <span className="kpi-label">GST-vs-Bank Variance %</span>
              <span
                className={`kpi-value ${getNumeric(gst.gst_bank_variance_pct) > 20 ? "warn" : ""}`}
              >
                {formatPct(gst.gst_bank_variance_pct)}
              </span>
              <span className="kpi-sub mono">
                GSTR-3B: {formatINR(gst.gstr3b_total_turnover)}
              </span>
            </div>

            <div className="kpi-card">
              <span className="kpi-label">ITC Mismatch % (3B vs 2B)</span>
              <span
                className={`kpi-value ${getNumeric(gst.itc_mismatch_pct) > 5 ? "danger" : ""}`}
              >
                {formatPct(gst.itc_mismatch_pct)}
              </span>
              <span className="kpi-sub mono">
                2B {formatINR(gst.gstr2b_itc_available)} · 3B{" "}
                {formatINR(gst.gstr3b_itc_claimed)}
              </span>
            </div>

            <div className="kpi-card">
              <span className="kpi-label">OD Util / Filing Discipline</span>
              <span
                className={`kpi-value ${getNumeric(cf.od_utilization_pct) > 85 ? "warn" : ""}`}
              >
                {formatPct(cf.od_utilization_pct)}
              </span>
              <span className="kpi-sub mono">
                Late GST: {gst.late_gst_filings_count} · Cash Tax{" "}
                {formatPct(gst.cash_tax_ratio_pct)}
              </span>
            </div>
          </div>
        </section>
      )}

      {/* Section 3: Deterministic BRE Audit Table */}
      {runResult && (
        <section className="card">
          <div className="card-header">
            <h2 className="card-title">Deterministic BRE Audit Table</h2>
            <span className="card-subtitle mono">
              {sortedRules.filter((r) => !r.passed).length} failed ·{" "}
              {sortedRules.filter((r) => r.passed).length} passed (failed rules sorted first)
            </span>
          </div>

          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>Rule ID</th>
                  <th>Severity</th>
                  <th>Actual Value</th>
                  <th>Threshold</th>
                  <th>Status</th>
                  <th>Reason</th>
                </tr>
              </thead>
              <tbody>
                {sortedRules.map((rule) => {
                  const rowClass = !rule.passed
                    ? rule.severity === "HARD_KNOCKOUT"
                      ? "row-fail-hard"
                      : "row-fail"
                    : "";
                  return (
                    <tr key={rule.rule_id} className={rowClass}>
                      <td>
                        <div className="mono" style={{ fontWeight: 700 }}>
                          {rule.rule_id}
                        </div>
                        <div style={{ fontSize: "10.5px", color: "var(--ink-muted)" }}>
                          {formatRuleLabel(rule.rule_id)}
                        </div>
                      </td>
                      <td>
                        <span
                          className={`severity-pill ${
                            rule.severity === "HARD_KNOCKOUT" ? "hard" : "soft"
                          }`}
                        >
                          {rule.severity}
                        </span>
                      </td>
                      <td className="mono">{rule.actual_value}</td>
                      <td className="mono">{rule.threshold}</td>
                      <td>
                        <span className={`status-badge ${rule.passed ? "pass" : "fail"}`}>
                          {rule.passed ? "PASS" : "FAIL"}
                        </span>
                      </td>
                      <td>{rule.reason}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {/* Section 4: Grounded Gemini Credit Memo Panel */}
      {(runResult || memoResult || memoError) && (
        <section className="card">
          <div className="card-header">
            <div>
              <h2 className="card-title">Grounded Gemini Credit Assessment Memo</h2>
              {memoResult && (
                <span className="card-subtitle mono">
                  Model: {memoResult.model_used} · Prompt: {memoResult.prompt_version} · Verdict:{" "}
                  {memoResult.verdict}
                </span>
              )}
            </div>
            {memoResult && (
              <span
                className={`status-badge ${memoResult.grounding_passed ? "pass" : "refer"}`}
              >
                {memoResult.grounding_passed ? "Verified Grounded" : "Grounding Warnings"}
              </span>
            )}
          </div>

          {memoError && (
            <div className="alert alert-warn" role="alert">
              <strong>Non-blocking Memo Error:</strong> {memoError} Deterministic metrics and BRE
              audit results above remain valid.
            </div>
          )}

          {memoResult && !memoResult.grounding_passed && memoResult.grounding_warnings.length > 0 && (
            <div className="alert alert-warn" role="alert">
              <strong>Grounding Verification Warnings:</strong>
              <ul className="warnings-list">
                {memoResult.grounding_warnings.map((w, idx) => (
                  <li key={idx}>{w}</li>
                ))}
              </ul>
            </div>
          )}

          {memoResult && (
            <>
              <div className="memo-section">
                <h3>Executive Summary</h3>
                <p className="memo-prose">{memoResult.memo.executive_summary}</p>
              </div>

              <div className="memo-section">
                <h3>Verdict Rationale</h3>
                <p className="memo-prose">{memoResult.memo.verdict_rationale}</p>
              </div>

              <div className="memo-columns">
                <div className="memo-section">
                  <h3>Key Strengths</h3>
                  <ul className="memo-list">
                    {memoResult.memo.key_strengths.map((item, idx) => (
                      <li key={idx}>{item}</li>
                    ))}
                  </ul>
                </div>

                <div className="memo-section">
                  <h3>Key Risks</h3>
                  <ul className="memo-list">
                    {memoResult.memo.key_risks.map((item, idx) => (
                      <li key={idx}>{item}</li>
                    ))}
                  </ul>
                </div>
              </div>

              <div className="memo-section">
                <h3>Conditions &amp; Next Steps</h3>
                <ul className="memo-list">
                  {memoResult.memo.conditions_or_next_steps.map((item, idx) => (
                    <li key={idx}>{item}</li>
                  ))}
                </ul>
              </div>

              <div className="memo-section">
                <h3>Cited Deterministic Metrics</h3>
                <div className="chip-grid">
                  {memoResult.memo.cited_metrics.map((c, idx) => (
                    <span key={`${c.metric_key}-${idx}`} className="metric-chip">
                      <span className="metric-chip-key">{c.metric_key}</span>
                      <span className="metric-chip-val">{c.reported_value}</span>
                    </span>
                  ))}
                </div>
              </div>
            </>
          )}

          {!memoResult && !memoError && pipelineStep === "memo" && (
            <p className="card-subtitle">Generating structured credit memo from BRE output…</p>
          )}
        </section>
      )}
    </div>
  );
}
