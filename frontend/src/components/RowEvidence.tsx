import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import type { LinePayload, ReconRow, TaxHead } from "../api/types";
import {
  formatDate,
  formatDocType,
  formatPaise,
  formatScore,
  methodLabel,
} from "../lib/format";
import { BucketStamp, FlagChips } from "./Badges";
import { ArrowRightIcon } from "./Icons";

const TAX_HEADS: { key: TaxHead; label: string; field: keyof LinePayload }[] = [
  { key: "igst", label: "IGST", field: "igst_paise" },
  { key: "cgst", label: "CGST", field: "cgst_paise" },
  { key: "sgst", label: "SGST / UTGST", field: "sgst_paise" },
  { key: "cess", label: "Cess", field: "cess_paise" },
];

function Row({
  label,
  value,
  mono = false,
}: {
  label: string;
  value: ReactNode;
  mono?: boolean;
}) {
  return (
    <div className="flex items-baseline justify-between gap-4 border-b border-rule-soft/70 py-1.5 last:border-b-0">
      <dt className="text-[11px] uppercase tracking-wider text-ink-faint">{label}</dt>
      <dd className={`text-right text-sm ${mono ? "font-mono tabular-nums" : ""}`}>{value}</dd>
    </div>
  );
}

function SideCard({
  title,
  line,
  side,
}: {
  title: string;
  line: LinePayload | null;
  side: "register" | "gstr2b";
}) {
  if (!line) {
    return (
      <div className="border border-dashed border-rule bg-paper/60 p-4">
        <p className="eyebrow">{title}</p>
        <p className="mt-3 text-sm leading-relaxed text-ink-soft">
          No counterpart line on this side for this row. That absence is the reason for the
          bucket, not a parsing failure.
        </p>
      </div>
    );
  }

  return (
    <div className="border border-rule bg-paper p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="eyebrow">{title}</p>
        <span
          className={`inline-flex items-center gap-1 rounded-sm border px-1.5 py-0.5 font-mono text-[10px] uppercase tracking-wider ${
            line.gstin_valid
              ? "border-matched/25 bg-matched-bg/60 text-matched"
              : "border-open/30 bg-open-bg text-open"
          }`}
        >
          {line.gstin_valid ? "GSTIN valid" : "GSTIN invalid"}
        </span>
      </div>
      <dl className="mt-3">
        <Row label="Supplier" value={line.party_name || "Not provided in export"} />
        <Row label="GSTIN" value={line.gstin} mono />
        <Row label="PAN" value={line.pan ?? "—"} mono />
        <Row label="State code" value={line.state ? `${line.state}` : "—"} mono />
        <Row label="Invoice / note no." value={line.invoice_no} mono />
        <Row label="Normalised key" value={line.invoice_key || "—"} mono />
        <Row
          label="Document date"
          value={line.invoice_date ? formatDate(line.invoice_date) : "—"}
        />
        <Row label="Document type" value={formatDocType(line.doc_type)} />
        <Row label="Taxable value" value={formatPaise(line.taxable_paise)} mono />
        <Row label="IGST" value={formatPaise(line.igst_paise)} mono />
        <Row label="CGST" value={formatPaise(line.cgst_paise)} mono />
        <Row label="SGST / UTGST" value={formatPaise(line.sgst_paise)} mono />
        <Row label="Cess" value={formatPaise(line.cess_paise)} mono />
        <Row
          label="Invoice total"
          value={<strong className="font-semibold">{formatPaise(line.total_paise)}</strong>}
          mono
        />
        <Row label="Reverse charge" value={line.is_rcm ? "Yes" : "No"} />
        <Row label="Duplicate in file" value={line.is_duplicate ? "Yes" : "No"} />
        <Row
          label="Source record"
          value={side === "register" ? `Row ${line.source_row}` : `Record ${line.source_row}`}
          mono
        />
      </dl>
    </div>
  );
}

function RawBlock({ title, data }: { title: string; data: Record<string, unknown> }) {
  return (
    <details className="group border border-rule-soft bg-paper">
      <summary className="flex cursor-pointer list-none items-center justify-between gap-2 px-3 py-2 font-mono text-[11px] font-medium uppercase tracking-wider text-ink-soft marker:hidden hover:text-ink">
        {title}
        <span className="text-ink-faint transition-transform group-open:rotate-45" aria-hidden="true">
          +
        </span>
      </summary>
      <pre className="max-h-80 overflow-auto border-t border-rule-soft bg-paper-raised p-3 font-mono text-[11px] leading-relaxed text-ink-soft">
        {JSON.stringify(data, null, 2)}
      </pre>
    </details>
  );
}

function RelatedLines({
  ids,
  onOpenRow,
}: {
  ids: string[];
  onOpenRow?: (id: string) => void;
}) {
  if (ids.length === 0) return null;
  return (
    <div>
      <ul className="mt-2 flex flex-wrap gap-2">
        {ids.map((id) =>
          onOpenRow ? (
            <li key={id}>
              <button type="button" className="btn-secondary !px-2.5 !py-1.5" onClick={() => onOpenRow(id)}>
                {id}
                <ArrowRightIcon className="size-3.5" />
              </button>
            </li>
          ) : (
            <li key={id}>
              <Link to={`/demo/lines/${id}`} className="btn-secondary !px-2.5 !py-1.5">
                {id}
                <ArrowRightIcon className="size-3.5" />
              </Link>
            </li>
          )
        )}
      </ul>
      <p className="mt-2 text-xs leading-relaxed text-ink-faint">
        Linked as supporting context only. Following a link never changes buckets or totals.
      </p>
    </div>
  );
}

export function RowEvidence({
  row,
  variant = "panel",
  onOpenRow,
}: {
  row: ReconRow;
  variant?: "panel" | "page";
  onOpenRow?: (id: string) => void;
}) {
  const titleClass =
    variant === "page" ? "text-3xl sm:text-4xl" : "text-2xl";
  const hasTaxDiff = row.tax_diff !== null;
  const relatedLabel =
    row.bucket === "ambiguous"
      ? "Candidate lines sharing supplier GSTIN, invoice key and document type"
      : "Related line on the other side";

  return (
    <div className="space-y-5">
      <header>
        <div className="flex flex-wrap items-center gap-2">
          <BucketStamp bucket={row.bucket} />
          <span className="font-mono text-[11px] uppercase tracking-wider text-ink-faint">
            Row {row.id}
          </span>
        </div>
        <h2 className={`mt-3 font-display font-semibold leading-tight tracking-tight ${titleClass}`}>
          {row.label.title}
        </h2>
        <p className="mt-2 max-w-3xl text-sm leading-relaxed text-ink-soft">
          {row.label.explanation}
        </p>
        {row.flags.length > 0 && (
          <FlagChips flags={row.flags} className="mt-3" />
        )}
      </header>

      <div className="border-l-2 border-indigo bg-indigo-soft/50 px-4 py-3">
        <p className="font-mono text-[10px] font-semibold uppercase tracking-[0.14em] text-indigo">
          Suggested next step
        </p>
        <p className="mt-1 text-sm leading-relaxed text-ink">{row.label.action}</p>
      </div>

      <dl
        className={`grid grid-cols-2 gap-px overflow-hidden border border-rule bg-rule ${
          variant === "page" ? "sm:grid-cols-4" : ""
        }`}
      >
        {[
          { term: "Match rule", detail: methodLabel(row) },
          { term: "Tier", detail: row.tier !== null ? `T${row.tier}` : "—" },
          { term: "Score", detail: row.score !== null ? formatScore(row.score) : "—" },
          {
            term: "Value usable in this pass",
            detail: row.eligible_paise !== null ? formatPaise(row.eligible_paise) : "—",
          },
        ].map((item) => (
          <div key={item.term} className="bg-paper-raised px-3 py-2.5">
            <dt className="font-mono text-[10px] uppercase tracking-wider text-ink-faint">
              {item.term}
            </dt>
            <dd className="mt-0.5 font-mono text-sm font-medium tabular-nums text-ink">
              {item.detail}
            </dd>
          </div>
        ))}
      </dl>

      <section aria-label="Side-by-side evidence">
        <h3 className="eyebrow">The two sides</h3>
        <div className={`mt-2 grid gap-3 ${variant === "page" ? "lg:grid-cols-2" : ""}`}>
          <SideCard title="Purchase register" line={row.register} side="register" />
          <SideCard title="GSTR-2B" line={row.gstr2b} side="gstr2b" />
        </div>
      </section>

      {hasTaxDiff && row.tax_diff && (
        <section aria-label="Tax-head comparison">
          <div className="flex flex-wrap items-baseline justify-between gap-2">
            <h3 className="eyebrow">Tax-head difference</h3>
            <p className="text-xs text-ink-faint">Delta = GSTR-2B minus purchase register</p>
          </div>
          <div
            className="mt-2 overflow-x-auto border border-rule"
            role="region"
            aria-label="Tax-head comparison table"
            tabIndex={0}
          >
            <table className="w-full min-w-[380px] border-collapse text-left text-sm">
              <caption className="sr-only">
                Tax-head values on each side and their difference
              </caption>
              <thead>
                <tr className="border-b border-rule bg-paper">
                  <th scope="col" className="px-3 py-2 font-mono text-[10px] uppercase tracking-wider text-ink-faint">
                    Head
                  </th>
                  <th scope="col" className="px-3 py-2 text-right font-mono text-[10px] uppercase tracking-wider text-ink-faint">
                    Register
                  </th>
                  <th scope="col" className="px-3 py-2 text-right font-mono text-[10px] uppercase tracking-wider text-ink-faint">
                    GSTR-2B
                  </th>
                  <th scope="col" className="px-3 py-2 text-right font-mono text-[10px] uppercase tracking-wider text-ink-faint">
                    Delta
                  </th>
                </tr>
              </thead>
              <tbody>
                {TAX_HEADS.map((head) => {
                  const regValue = row.register ? (row.register[head.field] as number) : null;
                  const twoValue = row.gstr2b ? (row.gstr2b[head.field] as number) : null;
                  const delta = row.tax_diff?.[head.key] ?? 0;
                  return (
                    <tr key={head.key} className="border-b border-rule-soft last:border-b-0">
                      <th scope="row" className="px-3 py-2 font-medium text-ink">
                        {head.label}
                      </th>
                      <td className="px-3 py-2 text-right font-mono tabular-nums text-ink-soft">
                        {regValue !== null ? formatPaise(regValue) : "—"}
                      </td>
                      <td className="px-3 py-2 text-right font-mono tabular-nums text-ink-soft">
                        {twoValue !== null ? formatPaise(twoValue) : "—"}
                      </td>
                      <td
                        className={`px-3 py-2 text-right font-mono font-medium tabular-nums ${
                          delta !== 0 ? "text-diff" : "text-ink-faint"
                        }`}
                      >
                        {delta !== 0 ? formatPaise(delta, { signed: true }) : "₹0.00"}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          <p className="mt-2 text-xs leading-relaxed text-ink-faint">
            The invoice total is within tolerance, but the split across tax heads differs by
            more than ₹1.00. The engine caps the value usable in this pass at the lower of the
            two taxable values.
          </p>
        </section>
      )}

      {row.related_line_ids.length > 0 && (
        <section aria-label={relatedLabel}>
          <h3 className="eyebrow">{relatedLabel}</h3>
          <RelatedLines ids={row.related_line_ids} onOpenRow={onOpenRow} />
        </section>
      )}

      {(row.register || row.gstr2b) && (
        <section aria-label="Raw source data">
          <h3 className="eyebrow">Raw source data</h3>
          <div className={`mt-2 grid gap-2 ${variant === "page" ? "lg:grid-cols-2" : ""}`}>
            {row.register && <RawBlock title="Purchase register · raw row" data={row.register.raw} />}
            {row.gstr2b && <RawBlock title="GSTR-2B · raw record" data={row.gstr2b.raw} />}
          </div>
          <p className="mt-2 text-xs leading-relaxed text-ink-faint">
            Values are stored as text in the raw block so the original file content can be
            compared with the normalised figures above.
          </p>
        </section>
      )}
    </div>
  );
}
