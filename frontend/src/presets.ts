import type { CreateApplicationRequest } from "./api";

export type PresetKey = "healthy" | "concentrated" | "red_flag";

export interface CompanyPreset {
  key: PresetKey;
  label: string;
  targetVerdict: "PASS" | "REFER" | "FAIL";
  subtitle: string;
  payload: CreateApplicationRequest;
}

// Values mirrored verbatim from data/synthetic/{healthy,concentrated,red_flag}/metadata.json
export const COMPANY_PRESETS: Record<PresetKey, CompanyPreset> = {
  healthy: {
    key: "healthy",
    label: "Healthy",
    targetVerdict: "PASS",
    subtitle: "Kaveri Precision Tools Pvt Ltd",
    payload: {
      borrower: {
        legal_name: "Kaveri Precision Tools Pvt Ltd",
        gstin: "27AABCK4512M1Z6",
        pan: "AABCK4512M",
        gst_status: "ACTIVE",
        registration_date: "2021-04-15",
        filing_frequency: "MONTHLY",
        industry: "Precision Engineering & CNC Machining",
      },
      application: {
        requested_loan_amount: "2500000.00",
        requested_tenure_months: 24,
        account_type: "CURRENT",
        sanctioned_od_limit: "0.00",
        opening_balance: "950000.00",
        statement_start_date: "2026-06-01",
        statement_end_date: "2026-11-30",
        promoter_cibil_score: 780,
        max_dpd_12m: 0,
        data_source: "SYNTHETIC_SEED",
      },
    },
  },
  concentrated: {
    key: "concentrated",
    label: "Concentrated",
    targetVerdict: "REFER",
    subtitle: "Shree Ganesh Polymers LLP",
    payload: {
      borrower: {
        legal_name: "Shree Ganesh Polymers LLP",
        gstin: "24ABGFS7821C1Z9",
        pan: "ABGFS7821C",
        gst_status: "ACTIVE",
        registration_date: "2022-03-10",
        filing_frequency: "MONTHLY",
        industry: "Plastic Moulding & Industrial Packaging",
      },
      application: {
        requested_loan_amount: "2000000.00",
        requested_tenure_months: 24,
        account_type: "CC_OD",
        sanctioned_od_limit: "2500000.00",
        opening_balance: "-2320000.00",
        statement_start_date: "2026-06-01",
        statement_end_date: "2026-11-30",
        promoter_cibil_score: 710,
        max_dpd_12m: 0,
        data_source: "SYNTHETIC_SEED",
      },
    },
  },
  red_flag: {
    key: "red_flag",
    label: "Red Flag",
    targetVerdict: "FAIL",
    subtitle: "Apex Infra Trading Co",
    payload: {
      borrower: {
        legal_name: "Apex Infra Trading Co",
        gstin: "27AABCA6678K1Z1",
        pan: "AABCA6678K",
        gst_status: "ACTIVE",
        registration_date: "2023-01-20",
        filing_frequency: "MONTHLY",
        industry: "Construction Material Trading",
      },
      application: {
        requested_loan_amount: "3500000.00",
        requested_tenure_months: 24,
        account_type: "CURRENT",
        sanctioned_od_limit: "0.00",
        opening_balance: "260000.00",
        statement_start_date: "2026-06-01",
        statement_end_date: "2026-11-30",
        promoter_cibil_score: 665,
        max_dpd_12m: 15,
        data_source: "SYNTHETIC_SEED",
      },
    },
  },
};
