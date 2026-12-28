export type Bucket =
  | "matched"
  | "matched_with_diff"
  | "open"
  | "missing"
  | "ambiguous"
  | "rcm";

export interface IngestIssue {
  row: number;
  column: string;
  reason: string;
  value?: string;
}

export interface IngestReport {
  filename: string;
  kind: string;
  format: string;
  sha256: string;
  size_bytes: number;
  rows_total: number;
  rows_accepted: number;
  rows_rejected: number;
  errors: IngestIssue[];
  errors_truncated: boolean;
  warnings: IngestIssue[];
  warnings_truncated: boolean;
}

export interface LinePayload {
  line_id: string;
  side: "register" | "gstr2b";
  gstin: string;
  gstin_valid: boolean;
  pan: string | null;
  state: string | null;
  party_name: string;
  invoice_no: string;
  invoice_key: string;
  invoice_date: string;
  period: string;
  doc_type: string;
  taxable_paise: number;
  igst_paise: number;
  cgst_paise: number;
  sgst_paise: number;
  cess_paise: number;
  total_paise: number;
  is_rcm: boolean;
  is_duplicate: boolean;
  source_row: number;
  raw: Record<string, unknown>;
}

export interface RowLabel {
  code: string;
  title: string;
  explanation: string;
  action: string;
}

export type TaxHead = "igst" | "cgst" | "sgst" | "cess";
export type TaxDiff = Partial<Record<TaxHead, number>>;

export interface ReconRow {
  id: string;
  bucket: Bucket;
  tier: number | null;
  score: number | null;
  method: string;
  register: LinePayload | null;
  gstr2b: LinePayload | null;
  tax_diff: TaxDiff | null;
  eligible_paise: number | null;
  flags: string[];
  related_line_ids: string[];
  notes: string[];
  label: RowLabel;
  is_exception: boolean;
}

export interface ReconcileSummary {
  rows: number;
  register_lines: number;
  gstr2b_lines: number;
  bucket_counts: Record<Bucket, number>;
  tier_counts: Record<"t0" | "t1" | "t2", number>;
  eligible_taxable_paise: number;
  unmatched_register_taxable_paise: number;
  gstr2b_only_taxable_paise: number;
  exception_count: number;
}

export interface ReconcileResult {
  demo: boolean;
  period: string;
  disclaimer: string;
  demo_meta?: { name: string; synthetic: boolean };
  engine: {
    version: string;
    tiers: string;
    ai_used: boolean;
    files_stored: boolean;
  };
  thresholds: {
    t2_min_score: number;
    t2_margin: number;
    date_window_days: number;
    amount_tolerance_paise: number;
    tax_head_tolerance_paise: number;
  };
  inputs: {
    register: IngestReport;
    gstr2b: IngestReport;
  };
  summary: ReconcileSummary;
  rows: ReconRow[];
}

export interface ShowcaseMetrics {
  title: string;
  measured_on: string;
  source_report: string;
  gold_set: {
    file: string;
    cases: number;
    expected_pairs: number;
    kind: string;
  };
  matching: {
    matched_pairs: number;
    expected_pairs: number;
    wrong_pairs: number;
    precision: number;
    recall: number;
    false_matches: number;
    gate_pass: boolean;
    gates: {
      precision_min: number;
      recall_min: number;
      false_matches_max: number;
    };
  };
  scope: {
    shipped: string[];
    not_shipped: string[];
  };
}

export interface RejectedRow {
  row: number;
  reasons: string[];
}

export interface IngestErrorDetails {
  report?: IngestReport;
  rejected_rows?: RejectedRow[];
  missing_columns?: string[];
  available_columns?: string[];
  expected_columns?: string[];
  limit_bytes?: number;
  limit?: number;
  period?: string;
  accepted?: string[];
  filename?: string;
}

export interface ApiErrorPayload {
  code: string;
  message: string;
  details?: IngestErrorDetails | null;
  request_id: string;
}
