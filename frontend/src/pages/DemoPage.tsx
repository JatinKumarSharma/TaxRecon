import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { getDemoRun } from "../api/client";
import type { ReconcileResult } from "../api/types";
import { SyntheticBadge } from "../components/Badges";
import { DownloadIcon, RotateIcon } from "../components/Icons";
import { IngestReportCard } from "../components/IngestReportCard";
import { ReconcileWorkspace } from "../components/ReconcileWorkspace";
import { ErrorState, LoadingState } from "../components/States";
import { formatPeriod } from "../lib/format";

export default function DemoPage() {
  const [result, setResult] = useState<ReconcileResult | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [loading, setLoading] = useState(true);
  const [runKey, setRunKey] = useState(0);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError(null);
    getDemoRun()
      .then((data) => {
        if (!active) return;
        setResult(data);
        setLoading(false);
      })
      .catch((err: unknown) => {
        if (!active) return;
        setError(err);
        setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [runKey]);

  const reset = useCallback(() => {
    setResult(null);
    setRunKey((k) => k + 1);
  }, []);

  return (
    <div className="mx-auto max-w-6xl px-5 py-9 sm:px-8 sm:py-12">
      <div className="flex flex-col gap-6 lg:flex-row lg:items-end lg:justify-between">
        <div className="max-w-2xl">
          <div className="flex flex-wrap items-center gap-2.5">
            <p className="eyebrow">Synthetic demo</p>
            <SyntheticBadge />
          </div>
          <h1 className="mt-3 font-display text-4xl font-semibold leading-[1.05] tracking-tight sm:text-5xl">
            Follow the ledger, line by line.
          </h1>
          <p className="mt-4 max-w-xl text-base leading-relaxed text-ink-soft">
            {result?.demo_meta?.name ?? "Synthetic ledger"} for{" "}
            {formatPeriod(result?.period ?? "2026-10")}. The suppliers, GSTINs and invoices are
            invented; the parser, matching engine and explanations are the real ones.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Link to="/reconcile" className="btn-primary">
            Reconcile your own files
          </Link>
          <button type="button" className="btn-secondary" onClick={reset} disabled={loading}>
            <RotateIcon className="size-3.5" />
            Reset demo
          </button>
        </div>
      </div>

      <div className="mt-8">
        {loading && <LoadingState message="Running the deterministic engine on the synthetic ledger…" />}
        {!loading && error !== null && (
          <ErrorState
            title="The demo run did not load"
            message="The API did not return a reconciliation result. Nothing was stored; try the run again."
            onRetry={reset}
          />
        )}
        {!loading && result && (
          <>
            <div
              role="note"
              className="mb-6 flex flex-col gap-1.5 border border-rule border-l-2 border-l-indigo bg-paper-raised px-4 py-3 text-xs leading-relaxed text-ink-soft sm:flex-row sm:items-baseline sm:gap-2"
            >
              <span className="font-mono text-[10px] font-semibold uppercase tracking-[0.14em] text-indigo">
                Engine-only pass
              </span>
              <span>
                Deterministic matching T0–T2. No AI model is called, files are processed in
                memory and nothing is stored. This is not tax advice.
              </span>
            </div>

            <ReconcileWorkspace
              result={result}
              linkMode
              footer={
                <section aria-labelledby="demo-inputs-heading" className="mt-4">
                  <div className="flex flex-wrap items-center justify-between gap-3">
                    <h2 id="demo-inputs-heading" className="eyebrow">
                      Input files &amp; ingest reports
                    </h2>
                    <div className="flex flex-wrap items-center gap-2">
                      <a
                        href="/api/v1/demo/files/register.csv"
                        className="btn-ghost"
                        download
                      >
                        <DownloadIcon className="size-3.5" />
                        register.csv
                      </a>
                      <a
                        href="/api/v1/demo/files/gstr2b.json"
                        className="btn-ghost"
                        download
                      >
                        <DownloadIcon className="size-3.5" />
                        gstr2b.json
                      </a>
                    </div>
                  </div>
                  <div className="mt-3 grid gap-4 lg:grid-cols-2">
                    <IngestReportCard report={result.inputs.register} />
                    <IngestReportCard report={result.inputs.gstr2b} />
                  </div>
                </section>
              }
            />

            <div className="mt-8 flex flex-wrap items-center justify-between gap-4 border-t border-rule pt-6">
              <p className="max-w-xl text-xs leading-relaxed text-ink-faint">
                Want to see how the same data looks when it arrives as your own upload? Download
                the two sample files above and run them on the reconcile page.
              </p>
              <Link to="/reconcile" className="link-arrow text-sm">
                Run the sample files yourself
              </Link>
            </div>
          </>
        )}
      </div>
    </div>
  );
}
