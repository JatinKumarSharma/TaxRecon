import { ApiError } from "../api/client";
import { AlertIcon } from "./Icons";
import { IngestReportCard } from "./IngestReportCard";

function describeError(error: unknown): { message: string; title: string } {
  if (error instanceof ApiError) {
    if (error.code === "ingest_rejected") {
      return { title: "We couldn't accept that file", message: error.message };
    }
    if (error.code === "validation_error") {
      return {
        title: "The request was incomplete",
        message: "Both files and a return period are required.",
      };
    }
    return { title: "Reconciliation failed", message: error.message };
  }
  if (error instanceof Error && error.name === "TypeError") {
    return {
      title: "Could not reach the TaxRecon API",
      message: "Check your connection and try again. Nothing was stored.",
    };
  }
  if (error instanceof Error) {
    return { title: "Something went wrong", message: error.message };
  }
  return { title: "Something went wrong", message: "An unexpected error occurred." };
}

export function ErrorPanel({ error }: { error: unknown }) {
  const { title, message } = describeError(error);
  const apiError = error instanceof ApiError ? error : null;
  const details = apiError?.details ?? null;
  const report = details?.report;
  const rejectedRows = details?.rejected_rows ?? [];
  const missingColumns = details?.missing_columns ?? [];
  const availableColumns = details?.available_columns ?? [];

  return (
    <div
      role="alert"
      className="border border-open/35 bg-paper-raised p-5 shadow-card sm:p-6"
    >
      <div className="flex items-start gap-3">
        <span className="mt-0.5 inline-flex size-8 shrink-0 items-center justify-center border border-open/30 bg-open-bg text-open">
          <AlertIcon className="size-4" />
        </span>
        <div className="min-w-0">
          <p className="eyebrow text-open">Rejected</p>
          <h3 className="mt-1 font-display text-2xl">{title}</h3>
          <p className="mt-1.5 text-sm leading-relaxed text-ink-soft">{message}</p>
          {apiError?.requestId && (
            <p className="mt-2 break-all font-mono text-[10px] text-ink-faint">
              Request ID {apiError.requestId} · code {apiError.code}
            </p>
          )}
        </div>
      </div>

      {missingColumns.length > 0 && (
        <div className="mt-5 border border-rule bg-paper p-4">
          <p className="text-sm font-medium">Missing required register columns</p>
          <ul className="mt-2 flex flex-wrap gap-1.5">
            {missingColumns.map((column) => (
              <li
                key={column}
                className="rounded-sm border border-open/30 bg-open-bg px-2 py-0.5 font-mono text-xs text-open"
              >
                {column}
              </li>
            ))}
          </ul>
          {availableColumns.length > 0 && (
            <p className="mt-3 text-xs leading-relaxed text-ink-soft">
              Header columns found: <span className="font-mono">{availableColumns.join(", ")}</span>
            </p>
          )}
        </div>
      )}

      {report && (
        <div className="mt-5">
          <IngestReportCard report={report} />
        </div>
      )}

      {rejectedRows.length > 0 && !report && (
        <div className="mt-5 border border-rule bg-paper p-4">
          <p className="text-sm font-medium">Rejected rows</p>
          <ul className="mt-2 space-y-1.5 text-xs">
            {rejectedRows.map((item) => (
              <li key={item.row} className="flex gap-2">
                <span className="font-mono text-ink-faint">Row {item.row}</span>
                <span className="text-open">{item.reasons.join("; ")}</span>
              </li>
            ))}
          </ul>
        </div>
      )}

      <p className="mt-5 text-xs text-ink-faint">
        Fix the file and run it again. Uploaded files are processed in memory and never stored.
      </p>
    </div>
  );
}
