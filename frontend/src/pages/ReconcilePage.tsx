import {
  useEffect,
  useRef,
  useState,
  type DragEvent,
  type FormEvent,
} from "react";
import { getDemoFile, reconcileFiles } from "../api/client";
import type { ReconcileResult } from "../api/types";
import { ErrorPanel } from "../components/ErrorPanel";
import { CheckIcon, DownloadIcon, RotateIcon, UploadIcon } from "../components/Icons";
import { IngestReportCard } from "../components/IngestReportCard";
import { ReconcileWorkspace } from "../components/ReconcileWorkspace";
import { formatFileSize, formatPeriod } from "../lib/format";

const MAX_BYTES = 5 * 1024 * 1024;
const DEMO_PERIOD = "2026-10";
const PERIOD_RE = /^\d{4}-(0[1-9]|1[0-2])$/;

type FieldKey = "register" | "gstr2b" | "period";
type FieldErrors = Partial<Record<FieldKey, string>>;

function currentPeriod(): string {
  const now = new Date();
  return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}`;
}

function validateFile(
  file: File,
  label: string,
  extensions: string[]
): string | null {
  const lower = file.name.toLowerCase();
  if (!extensions.some((ext) => lower.endsWith(ext))) {
    return `${label} must be a ${extensions.join(" or ")} file.`;
  }
  if (file.size === 0) {
    return `${label} is empty.`;
  }
  if (file.size > MAX_BYTES) {
    return `${label} is larger than the 5 MB limit (${formatFileSize(file.size)}).`;
  }
  return null;
}

function FilePicker({
  id,
  title,
  description,
  accept,
  file,
  error,
  disabled,
  onPick,
  onRemove,
}: {
  id: string;
  title: string;
  description: string;
  accept: string;
  file: File | null;
  error?: string;
  disabled: boolean;
  onPick: (file: File | null) => void;
  onRemove: () => void;
}) {
  const [dragging, setDragging] = useState(false);

  const handleDrop = (event: DragEvent<HTMLLabelElement>) => {
    event.preventDefault();
    setDragging(false);
    if (disabled) return;
    const dropped = event.dataTransfer.files[0];
    if (dropped) onPick(dropped);
  };

  return (
    <div>
      <div className="flex items-baseline justify-between gap-2">
        <label htmlFor={id} className="field-label">
          {title}
        </label>
        {file && (
          <button
            type="button"
            className="btn-ghost !px-1.5 !py-0.5"
            onClick={onRemove}
            disabled={disabled}
          >
            Remove
          </button>
        )}
      </div>
      <input
        id={id}
        type="file"
        accept={accept}
        disabled={disabled}
        className="peer sr-only"
        aria-describedby={`${id}-hint${error ? ` ${id}-error` : ""}`}
        aria-invalid={error ? true : undefined}
        onChange={(event) => {
          onPick(event.target.files?.[0] ?? null);
          event.target.value = "";
        }}
      />
      <label
        htmlFor={id}
        onDragOver={(event) => {
          event.preventDefault();
          if (!disabled) setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={handleDrop}
        className={`mt-2 flex min-h-[8.5rem] cursor-pointer flex-col items-center justify-center rounded-sm border border-dashed px-4 py-5 text-center transition-colors peer-focus-visible:outline peer-focus-visible:outline-2 peer-focus-visible:outline-offset-2 peer-focus-visible:outline-indigo ${
          error
            ? "border-open bg-open-bg/40"
            : dragging
              ? "border-indigo bg-indigo-soft/60"
              : file
                ? "border-matched/50 bg-matched-bg/40 hover:border-matched"
                : "border-rule bg-paper hover:border-ink/50 hover:bg-paper-deep/40"
        } ${disabled ? "cursor-not-allowed opacity-70" : ""}`}
      >
        {file ? (
          <>
            <span className="inline-flex size-8 items-center justify-center rounded-full bg-matched-bg text-matched">
              <CheckIcon className="size-4" />
            </span>
            <span className="mt-2 max-w-full break-all font-mono text-xs font-medium text-ink">
              {file.name}
            </span>
            <span className="mt-1 font-mono text-[10px] uppercase tracking-wider text-ink-faint">
              {formatFileSize(file.size)} · selected
            </span>
            <span className="mt-2 text-[11px] text-ink-soft">
              Drop a replacement or click to browse
            </span>
          </>
        ) : (
          <>
            <span className="inline-flex size-8 items-center justify-center rounded-full border border-rule bg-paper-raised text-ink-soft">
              <UploadIcon className="size-4" />
            </span>
            <span className="mt-2 text-sm font-medium text-ink">Choose a file or drop it here</span>
            <span id={`${id}-hint`} className="mt-1.5 text-xs leading-relaxed text-ink-faint">
              {description}
            </span>
          </>
        )}
      </label>
      {file && (
        <p id={`${id}-hint`} className="mt-1.5 text-xs text-ink-faint">
          {description}
        </p>
      )}
      {error && (
        <p id={`${id}-error`} role="alert" className="mt-1.5 text-xs font-medium text-open">
          {error}
        </p>
      )}
    </div>
  );
}

export default function ReconcilePage() {
  const [registerFile, setRegisterFile] = useState<File | null>(null);
  const [gstr2bFile, setGstr2bFile] = useState<File | null>(null);
  const [period, setPeriod] = useState<string>(currentPeriod);
  const [fieldErrors, setFieldErrors] = useState<FieldErrors>({});
  const [apiError, setApiError] = useState<unknown>(null);
  const [result, setResult] = useState<ReconcileResult | null>(null);
  const [busy, setBusy] = useState<"run" | "sample" | null>(null);
  const resultRef = useRef<HTMLElement | null>(null);
  const formRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!result) return;
    const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    resultRef.current?.scrollIntoView({
      behavior: reduce ? "auto" : "smooth",
      block: "start",
    });
  }, [result]);

  const clearApiError = () => {
    if (apiError !== null) setApiError(null);
  };

  const pickRegister = (file: File | null) => {
    clearApiError();
    setRegisterFile(file);
    setFieldErrors((prev) => ({
      ...prev,
      register: file ? validateFile(file, "Purchase register", [".csv", ".xlsx"]) ?? undefined : undefined,
    }));
  };

  const pickGstr2b = (file: File | null) => {
    clearApiError();
    setGstr2bFile(file);
    setFieldErrors((prev) => ({
      ...prev,
      gstr2b: file ? validateFile(file, "GSTR-2B", [".json"]) ?? undefined : undefined,
    }));
  };

  const runFiles = async (
    reg: File,
    two: File,
    runPeriod: string,
    mode: "run" | "sample"
  ) => {
    setBusy(mode);
    setApiError(null);
    setResult(null);
    try {
      const data = await reconcileFiles(reg, two, runPeriod);
      setResult(data);
    } catch (err: unknown) {
      setApiError(err);
    } finally {
      setBusy(null);
    }
  };

  const handleSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (busy) return;
    const errors: FieldErrors = {};
    if (!registerFile) {
      errors.register = "Choose a purchase register file (.csv or .xlsx).";
    } else {
      const problem = validateFile(registerFile, "Purchase register", [".csv", ".xlsx"]);
      if (problem) errors.register = problem;
    }
    if (!gstr2bFile) {
      errors.gstr2b = "Choose a GSTR-2B JSON file (.json).";
    } else {
      const problem = validateFile(gstr2bFile, "GSTR-2B", [".json"]);
      if (problem) errors.gstr2b = problem;
    }
    const cleanPeriod = period.trim();
    if (!PERIOD_RE.test(cleanPeriod)) {
      errors.period = "Enter a return period as YYYY-MM, for example 2026-10.";
    }
    setFieldErrors(errors);
    if (Object.keys(errors).length > 0) {
      const first = (["register", "gstr2b", "period"] as FieldKey[]).find((key) => errors[key]);
      if (first) {
        window.requestAnimationFrame(() => {
          document.getElementById(first === "register" ? "register-file" : first === "gstr2b" ? "gstr2b-file" : "period")?.focus();
        });
      }
      return;
    }
    if (!registerFile || !gstr2bFile) return;
    void runFiles(registerFile, gstr2bFile, cleanPeriod, "run");
  };

  const handleSample = async () => {
    if (busy) return;
    setBusy("sample");
    setApiError(null);
    setResult(null);
    setFieldErrors({});
    setPeriod(DEMO_PERIOD);
    try {
      const [reg, two] = await Promise.all([
        getDemoFile("register.csv"),
        getDemoFile("gstr2b.json"),
      ]);
      setRegisterFile(reg);
      setGstr2bFile(two);
      const data = await reconcileFiles(reg, two, DEMO_PERIOD);
      setResult(data);
    } catch (err: unknown) {
      setApiError(err);
    } finally {
      setBusy(null);
    }
  };

  const resetForm = () => {
    setRegisterFile(null);
    setGstr2bFile(null);
    setPeriod(currentPeriod());
    setFieldErrors({});
    setApiError(null);
    setResult(null);
    formRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
  };

  const disabled = busy !== null;

  return (
    <div className="mx-auto max-w-6xl px-5 py-9 sm:px-8 sm:py-12">
      <div className="max-w-3xl">
        <p className="eyebrow">Reconcile your files</p>
        <span id="reconcile-form" className="sr-only" aria-hidden="true">
          Reconciliation form
        </span>
        <h1 className="mt-3 font-display text-4xl font-semibold leading-[1.05] tracking-tight sm:text-5xl">
          Bring the two files. Watch the ledger explain itself.
        </h1>
        <p className="mt-4 text-base leading-relaxed text-ink-soft">
          Upload a purchase register and a GSTR-2B JSON export for one return period. The
          deterministic engine runs the same T0–T2 pass as the demo and returns every row with
          its bucket, evidence and next step.
        </p>
      </div>

      <div
        role="note"
        className="mt-6 flex flex-col gap-1.5 border border-rule border-l-2 border-l-indigo bg-paper-raised px-4 py-3 text-xs leading-relaxed text-ink-soft sm:flex-row sm:items-baseline sm:gap-3"
      >
        <span className="shrink-0 font-mono text-[10px] font-semibold uppercase tracking-[0.14em] text-indigo">
          Before you upload
        </span>
        <span>
          Files are processed in memory for this request and are not stored. Limit 5 MB per
          file. No AI model is called and the result is not tax advice. Prefer the synthetic
          sample files while this is pre-alpha.
        </span>
      </div>

      <div ref={formRef} className="mt-8 grid gap-6 lg:grid-cols-[minmax(0,1fr)_22rem] lg:items-start">
        <div className="min-w-0 space-y-5">
          <form
            onSubmit={handleSubmit}
            noValidate
            aria-label="Reconcile purchase register against GSTR-2B"
            className="card p-5 sm:p-6"
          >
            <div className="border-b border-rule-soft pb-4">
              <label htmlFor="period" className="field-label">
                Return period
              </label>
              <div className="mt-2 flex flex-col gap-2 sm:flex-row sm:items-center">
                <input
                  id="period"
                  name="period"
                  type="month"
                  value={period}
                  disabled={disabled}
                  onChange={(event) => {
                    clearApiError();
                    setPeriod(event.target.value);
                    setFieldErrors((prev) => ({ ...prev, period: undefined }));
                  }}
                  aria-describedby="period-hint"
                  aria-invalid={fieldErrors.period ? true : undefined}
                  className={`w-full rounded-sm border bg-paper px-3 py-2 font-mono text-sm text-ink focus:border-indigo focus:outline-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo sm:w-52 ${
                    fieldErrors.period ? "border-open" : "border-rule"
                  }`}
                />
                <p id="period-hint" className="text-xs leading-relaxed text-ink-faint">
                  Format YYYY-MM. Invoices dated outside this period by more than one month are
                  kept with a warning.
                </p>
              </div>
              {fieldErrors.period && (
                <p role="alert" className="mt-1.5 text-xs font-medium text-open">
                  {fieldErrors.period}
                </p>
              )}
            </div>

            <div className="mt-5 grid gap-5 md:grid-cols-2">
              <FilePicker
                id="register-file"
                title="Purchase register"
                description="CSV or XLSX · up to 5 MB and 5,000 rows"
                accept=".csv,.xlsx,text/csv,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                file={registerFile}
                error={fieldErrors.register}
                disabled={disabled}
                onPick={pickRegister}
                onRemove={() => pickRegister(null)}
              />
              <FilePicker
                id="gstr2b-file"
                title="GSTR-2B export"
                description="JSON · up to 5 MB and 5,000 rows"
                accept=".json,application/json"
                file={gstr2bFile}
                error={fieldErrors.gstr2b}
                disabled={disabled}
                onPick={pickGstr2b}
                onRemove={() => pickGstr2b(null)}
              />
            </div>

            <div className="mt-6 flex flex-col gap-3 border-t border-rule-soft pt-5 sm:flex-row sm:flex-wrap sm:items-center">
              <button type="submit" className="btn-primary !px-5 !py-3" disabled={disabled}>
                {busy === "run" ? (
                  <>
                    <span
                      className="inline-block size-3.5 animate-spin rounded-full border-2 border-paper/40 border-t-paper motion-reduce:animate-none"
                      aria-hidden="true"
                    />
                    Reconciling…
                  </>
                ) : (
                  "Run reconciliation"
                )}
              </button>
              <button
                type="button"
                className="btn-secondary !px-4 !py-3"
                onClick={() => void handleSample()}
                disabled={disabled}
              >
                {busy === "sample" ? (
                  <>
                    <span
                      className="inline-block size-3.5 animate-spin rounded-full border-2 border-ink/25 border-t-ink motion-reduce:animate-none"
                      aria-hidden="true"
                    />
                    Loading sample files…
                  </>
                ) : (
                  "Run with sample files (Oct 2026)"
                )}
              </button>
              {(registerFile || gstr2bFile || result || apiError !== null) && (
                <button
                  type="button"
                  className="btn-ghost sm:ml-auto"
                  onClick={resetForm}
                  disabled={disabled}
                >
                  <RotateIcon className="size-3.5" />
                  Clear form
                </button>
              )}
            </div>
            <p role="status" aria-live="polite" className="sr-only">
              {busy === "run"
                ? "Reconciliation is running."
                : busy === "sample"
                  ? "Loading sample files and running reconciliation."
                  : ""}
            </p>
          </form>
        </div>

        <aside className="space-y-4">
          <div className="card p-5">
            <h2 className="font-display text-xl font-semibold">What the parsers expect</h2>
            <div className="mt-4 space-y-4 text-xs leading-relaxed text-ink-soft">
              <div>
                <p className="font-mono text-[10px] font-semibold uppercase tracking-wider text-ink">
                  Purchase register
                </p>
                <p className="mt-1">
                  A header row in the first 10 rows. Required columns (common aliases accepted):
                  <span className="font-medium text-ink">
                    {" "}
                    GSTIN, invoice number, invoice date, taxable value, total
                  </span>
                  . Optional: IGST, CGST, SGST/UTGST, cess, supplier name, document type and RCM
                  flag.
                </p>
              </div>
              <div>
                <p className="font-mono text-[10px] font-semibold uppercase tracking-wider text-ink">
                  GSTR-2B JSON
                </p>
                <p className="mt-1">
                  An object containing{" "}
                  <span className="font-mono text-[11px] text-ink">data.docdata.b2b</span> and/or{" "}
                  <span className="font-mono text-[11px] text-ink">data.docdata.cdnr</span>{" "}
                  entries. Credit and debit notes use{" "}
                  <span className="font-mono text-[11px] text-ink">ntty</span> C or D. GSTR-2B
                  Excel files are not supported yet.
                </p>
              </div>
              <div>
                <p className="font-mono text-[10px] font-semibold uppercase tracking-wider text-ink">
                  Row checks
                </p>
                <p className="mt-1">
                  Total must equal taxable value plus taxes within ₹1.00. More than 5% invalid
                  rows rejects the file and lists row, column and reason. A GSTIN that fails
                  format, state or check-digit validation keeps its row but raises a warning and
                  a flag.
                </p>
              </div>
            </div>
          </div>

          <div className="card p-5">
            <h2 className="font-display text-xl font-semibold">No files handy?</h2>
            <p className="mt-2 text-xs leading-relaxed text-ink-soft">
              Download the synthetic sample files, or let TaxRecon fetch them and run the full
              pass for you.
            </p>
            <div className="mt-4 flex flex-col gap-2">
              <a href="/api/v1/demo/files/register.csv" className="btn-secondary" download>
                <DownloadIcon className="size-3.5" />
                Sample register CSV
              </a>
              <a href="/api/v1/demo/files/gstr2b.json" className="btn-secondary" download>
                <DownloadIcon className="size-3.5" />
                Sample GSTR-2B JSON
              </a>
            </div>
            <p className="mt-3 text-[11px] leading-relaxed text-ink-faint">
              The samples use invented suppliers and GSTINs for October 2026. Selecting them
              here sets the period to 2026-10.
            </p>
          </div>
        </aside>
      </div>

      {apiError !== null && (
        <div className="mt-8">
          <ErrorPanel error={apiError} />
        </div>
      )}

      {result && (
        <section
          ref={resultRef}
          aria-labelledby="result-heading"
          className="mt-10 scroll-mt-24 border-t border-rule pt-8"
        >
          <div className="flex flex-col gap-4 sm:flex-row sm:items-end sm:justify-between">
            <div>
              <p className="eyebrow">
                Result · {result.demo ? "synthetic sample files" : "your upload"}
              </p>
              <h2
                id="result-heading"
                className="mt-1 font-display text-3xl font-semibold leading-tight sm:text-4xl"
              >
                Reconciliation for {formatPeriod(result.period)}
              </h2>
              <p className="mt-2 break-all text-xs leading-relaxed text-ink-soft">
                <span className="font-mono">{result.inputs.register.filename}</span> +{" "}
                <span className="font-mono">{result.inputs.gstr2b.filename}</span> · engine v
                {result.engine.version} · {result.engine.tiers}
              </p>
            </div>
            <button
              type="button"
              className="btn-ghost self-start sm:self-auto"
              onClick={resetForm}
            >
              <RotateIcon className="size-3.5" />
              Clear form &amp; result
            </button>
          </div>

          <p className="mt-4 border-l-2 border-rule pl-3 text-xs leading-relaxed text-ink-soft">
            {result.disclaimer}
          </p>

          <div className="mt-6">
            <ReconcileWorkspace
              result={result}
              footer={
                <section aria-labelledby="upload-inputs-heading" className="mt-4">
                  <h3 id="upload-inputs-heading" className="eyebrow">
                    Ingest reports
                  </h3>
                  <div className="mt-3 grid gap-4 lg:grid-cols-2">
                    <IngestReportCard report={result.inputs.register} />
                    <IngestReportCard report={result.inputs.gstr2b} />
                  </div>
                </section>
              }
            />
          </div>
        </section>
      )}
    </div>
  );
}
