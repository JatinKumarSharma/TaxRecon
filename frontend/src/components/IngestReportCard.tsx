import type { IngestIssue, IngestReport } from "../api/types";
import { formatFileSize } from "../lib/format";

function IssueTable({ issues, kind }: { issues: IngestIssue[]; kind: "error" | "warning" }) {
  if (issues.length === 0) return null;
  const isError = kind === "error";
  return (
    <div className="mt-3">
      <p className="font-mono text-[10px] font-semibold uppercase tracking-wider text-ink-soft">
        {isError ? "Rows rejected" : "Warnings"} ({issues.length})
      </p>
      <div
        className="mt-2 overflow-x-auto border border-rule-soft"
        role="region"
        aria-label={isError ? "Rejected row details table" : "Parser warnings table"}
        tabIndex={0}
      >
        <table className="w-full min-w-[420px] border-collapse text-left text-xs">
          <caption className="sr-only">
            {isError ? "Rejected row details" : "Parser warnings"}
          </caption>
          <thead>
            <tr className="border-b border-rule bg-paper">
              <th scope="col" className="py-1.5 pl-2 pr-3 font-mono text-[10px] uppercase tracking-wider text-ink-faint">
                Row
              </th>
              <th scope="col" className="py-1.5 pr-3 font-mono text-[10px] uppercase tracking-wider text-ink-faint">
                Column
              </th>
              <th scope="col" className="py-1.5 pr-3 font-mono text-[10px] uppercase tracking-wider text-ink-faint">
                Reason
              </th>
              <th scope="col" className="py-1.5 pr-2 font-mono text-[10px] uppercase tracking-wider text-ink-faint">
                Value
              </th>
            </tr>
          </thead>
          <tbody>
            {issues.map((issue, index) => (
              <tr key={`${issue.row}-${issue.column}-${index}`} className="border-b border-rule-soft last:border-b-0">
                <td className="py-1.5 pl-2 pr-3 font-mono">{issue.row}</td>
                <td className="py-1.5 pr-3 font-mono">{issue.column}</td>
                <td className={`py-1.5 pr-3 ${isError ? "text-open" : "text-diff"}`}>{issue.reason}</td>
                <td className="max-w-[16rem] break-words py-1.5 pr-2 font-mono text-ink-faint">
                  {issue.value || "—"}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

export function IngestReportCard({ report }: { report: IngestReport }) {
  const clean = report.rows_rejected === 0;
  return (
    <div className="border border-rule bg-paper-raised p-4 sm:p-5">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <p className="eyebrow">
            {report.kind === "register" ? "Purchase register" : "GSTR-2B"} · {report.format.toUpperCase()}
          </p>
          <p className="mt-1 break-all font-mono text-sm text-ink">{report.filename}</p>
        </div>
        <span
          className={`inline-flex items-center gap-1.5 rounded-sm border px-2 py-0.5 font-mono text-[10px] font-semibold uppercase tracking-wider ${
            clean
              ? "border-matched/30 bg-matched-bg text-matched"
              : "border-diff/30 bg-diff-bg text-diff"
          }`}
        >
          {report.rows_accepted} / {report.rows_total} accepted
        </span>
      </div>

      <dl className="mt-4 grid grid-cols-2 gap-3 sm:grid-cols-4">
        {[
          ["Total rows", String(report.rows_total)],
          ["Accepted", String(report.rows_accepted)],
          ["Rejected", String(report.rows_rejected)],
          ["Size", formatFileSize(report.size_bytes)],
        ].map(([label, value]) => (
          <div key={label} className="border-l border-rule-soft pl-3">
            <dt className="font-mono text-[10px] uppercase tracking-wider text-ink-faint">{label}</dt>
            <dd className="mt-0.5 font-mono text-sm tabular-nums text-ink">{value}</dd>
          </div>
        ))}
      </dl>

      <IssueTable issues={report.errors.slice(0, 12)} kind="error" />
      {report.errors_truncated && (
        <p className="mt-1 text-xs text-ink-soft">More row errors were truncated in this response.</p>
      )}
      <IssueTable issues={report.warnings.slice(0, 8)} kind="warning" />
      {report.warnings_truncated && (
        <p className="mt-1 text-xs text-ink-soft">More warnings were truncated in this response.</p>
      )}

      <p className="mt-4 break-all font-mono text-[10px] leading-relaxed text-ink-faint">
        SHA-256 {report.sha256}
      </p>
    </div>
  );
}
