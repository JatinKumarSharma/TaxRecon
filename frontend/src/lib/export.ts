import type { ReconcileResult, ReconRow, TaxDiff, TaxHead } from "../api/types";
import { methodLabel } from "./format";

const TAX_HEADS: TaxHead[] = ["igst", "cgst", "sgst", "cess"];

function paiseToDecimal(paise: number | null | undefined): string {
  if (paise == null) return "";
  const sign = paise < 0 ? "-" : "";
  const abs = Math.abs(Math.round(paise));
  return `${sign}${Math.floor(abs / 100)}.${String(abs % 100).padStart(2, "0")}`;
}

function csvEscape(value: unknown): string {
  const text = value == null ? "" : String(value);
  if (/[",\n\r]/.test(text)) {
    return `"${text.replace(/"/g, '""')}"`;
  }
  return text;
}

function triggerDownload(filename: string, content: string, mime: string): void {
  const blob = new Blob([content], { type: mime });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  URL.revokeObjectURL(url);
}

function diffValue(diff: TaxDiff | null, head: TaxHead): string {
  if (!diff) return "";
  return paiseToDecimal(diff[head]);
}

export function exportFlaggedCsv(result: ReconcileResult): void {
  const rows = result.rows.filter((row) => row.is_exception);
  const header = [
    "id",
    "bucket",
    "label",
    "supplier_gstin",
    "supplier_name",
    "invoice_no",
    "invoice_date",
    "doc_type",
    "register_taxable",
    "gstr2b_taxable",
    "delta_igst",
    "delta_cgst",
    "delta_sgst",
    "delta_cess",
    "match_rule",
    "flags",
    "recommended_action",
    "explanation",
  ];
  const lines = rows.map((row) => {
    const gstin = row.register?.gstin ?? row.gstr2b?.gstin ?? "";
    const supplier = row.register?.party_name ?? row.gstr2b?.party_name ?? "";
    const invoiceNo = row.register?.invoice_no ?? row.gstr2b?.invoice_no ?? "";
    const invoiceDate = row.register?.invoice_date ?? row.gstr2b?.invoice_date ?? "";
    const docType = row.register?.doc_type ?? row.gstr2b?.doc_type ?? "";
    return [
      row.id,
      row.bucket,
      row.label.code,
      gstin,
      supplier,
      invoiceNo,
      invoiceDate,
      docType,
      paiseToDecimal(row.register?.taxable_paise),
      paiseToDecimal(row.gstr2b?.taxable_paise),
      diffValue(row.tax_diff, "igst"),
      diffValue(row.tax_diff, "cgst"),
      diffValue(row.tax_diff, "sgst"),
      diffValue(row.tax_diff, "cess"),
      methodLabel(row),
      row.flags.join("; "),
      row.label.action,
      row.label.explanation,
    ]
      .map(csvEscape)
      .join(",");
  });
  const csv = [header.join(","), ...lines].join("\n") + "\n";
  const period = result.period || "result";
  triggerDownload(`taxrecon-flagged-${period}.csv`, csv, "text/csv;charset=utf-8");
}

export function exportResultJson(result: ReconcileResult): void {
  const period = result.period || "result";
  triggerDownload(
    `taxrecon-result-${period}.json`,
    JSON.stringify(result, null, 2) + "\n",
    "application/json"
  );
}

export function exportRowJson(row: ReconRow, period: string): void {
  const payload = {
    period,
    engine: { tiers: "T0-T2", ai_used: false },
    row,
    tax_heads: TAX_HEADS,
  };
  triggerDownload(
    `taxrecon-line-${row.id}.json`,
    JSON.stringify(payload, null, 2) + "\n",
    "application/json"
  );
}
