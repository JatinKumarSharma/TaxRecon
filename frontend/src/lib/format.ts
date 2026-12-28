import type { Bucket, ReconRow } from "../api/types";

export const BUCKET_ORDER: Bucket[] = [
  "matched",
  "matched_with_diff",
  "open",
  "missing",
  "ambiguous",
  "rcm",
];

export const bucketMeta: Record<
  Bucket,
  { label: string; chipClass: string; dotClass: string; summary: string }
> = {
  matched: {
    label: "Matched",
    chipClass: "border-matched/30 bg-matched-bg text-matched",
    dotClass: "bg-matched",
    summary: "Supported by a counterpart on all checked fields.",
  },
  matched_with_diff: {
    label: "Tax-head diff",
    chipClass: "border-diff/30 bg-diff-bg text-diff",
    dotClass: "bg-diff",
    summary: "Invoice matched, but the tax-head split differs beyond ₹1.",
  },
  open: {
    label: "Not in 2B",
    chipClass: "border-open/30 bg-open-bg text-open",
    dotClass: "bg-open",
    summary: "In the purchase register, with no matching GSTR-2B line.",
  },
  missing: {
    label: "Not in register",
    chipClass: "border-missing/30 bg-missing-bg text-missing",
    dotClass: "bg-missing",
    summary: "In GSTR-2B, with no matching purchase-register line.",
  },
  ambiguous: {
    label: "Ambiguous",
    chipClass: "border-ambiguous/30 bg-ambiguous-bg text-ambiguous",
    dotClass: "bg-ambiguous",
    summary: "More than one plausible counterpart, or scores too close to call.",
  },
  rcm: {
    label: "RCM excluded",
    chipClass: "border-rcm/30 bg-rcm-bg text-rcm",
    dotClass: "bg-rcm",
    summary: "Marked reverse charge; excluded from this matching pass.",
  },
};

const MONTHS = [
  "Jan",
  "Feb",
  "Mar",
  "Apr",
  "May",
  "Jun",
  "Jul",
  "Aug",
  "Sep",
  "Oct",
  "Nov",
  "Dec",
];

function groupIndian(value: number): string {
  const digits = String(value);
  if (digits.length <= 3) return digits;
  const lastThree = digits.slice(-3);
  let rest = digits.slice(0, -3);
  const parts: string[] = [];
  while (rest.length > 2) {
    parts.unshift(rest.slice(-2));
    rest = rest.slice(0, -2);
  }
  if (rest) parts.unshift(rest);
  return `${parts.join(",")},${lastThree}`;
}

export function formatPaise(paise: number, options: { signed?: boolean } = {}): string {
  const rounded = Math.round(paise);
  const sign = rounded < 0 ? "−" : options.signed && rounded > 0 ? "+" : "";
  const abs = Math.abs(rounded);
  const rupees = Math.floor(abs / 100);
  const fraction = String(abs % 100).padStart(2, "0");
  return `${sign}₹${groupIndian(rupees)}.${fraction}`;
}

export function formatPeriod(period: string): string {
  const [year, month] = period.split("-");
  const monthIndex = Number(month) - 1;
  const name = MONTHS[monthIndex];
  if (!year || !name) return period;
  return `${name} ${year}`;
}

export function formatDate(iso: string): string {
  const parts = iso.split("-");
  if (parts.length !== 3) return iso;
  const year = Number(parts[0]);
  const monthIndex = Number(parts[1]) - 1;
  const day = Number(parts[2]);
  const month = MONTHS[monthIndex];
  if (!year || !month || !day) return iso;
  return `${day} ${month} ${year}`;
}

export function formatFileSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export function formatDocType(docType: string): string {
  return docType
    .split("_")
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(" ");
}

export function formatScore(score: number): string {
  const pct = score <= 1 ? score * 100 : score;
  return `${Math.round(pct)}%`;
}

export function methodLabel(row: Pick<ReconRow, "method">): string {
  const method = row.method;
  if (method === "t0_exact") return "T0 exact";
  if (method.startsWith("t1_variant")) return "T1 key variant";
  if (method === "t2_fuzzy") return "T2 fuzzy";
  if (method === "pan_penalty") return "T2 PAN penalty";
  if (method === "multiple_candidates") return "Tied candidates";
  if (method === "no_counterpart") return "No counterpart";
  if (method === "no_register_line") return "No register line";
  if (method === "rcm_excluded") return "RCM excluded";
  return method || "Rule";
}

export function flagLabel(flag: string): string {
  const labels: Record<string, string> = {
    duplicate_in_register: "Duplicate in register",
    duplicate_in_gstr2b: "Duplicate in GSTR-2B",
    invalid_gstin_in_register: "Invalid GSTIN in register",
    invalid_gstin_in_gstr2b: "Invalid GSTIN in GSTR-2B",
    same_pan_other_side: "Same PAN on other side",
  };
  return (
    labels[flag] ??
    flag
      .split("_")
      .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
      .join(" ")
  );
}

export function primaryInvoice(row: ReconRow): string {
  return row.register?.invoice_no ?? row.gstr2b?.invoice_no ?? row.id;
}

export function primaryDate(row: ReconRow): string {
  return row.register?.invoice_date ?? row.gstr2b?.invoice_date ?? "";
}

export function primarySupplier(row: ReconRow): string {
  return row.register?.party_name || row.gstr2b?.party_name || "Unknown supplier";
}

export function primaryGstin(row: ReconRow): string {
  return row.register?.gstin ?? row.gstr2b?.gstin ?? "";
}

export function primaryTaxable(row: ReconRow): number {
  return row.register?.taxable_paise ?? row.gstr2b?.taxable_paise ?? 0;
}
