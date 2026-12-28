import { useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { getDemoRun } from "../api/client";
import type { ReconcileResult } from "../api/types";
import { SyntheticBadge } from "../components/Badges";
import { exportRowJson } from "../lib/export";
import { formatPeriod } from "../lib/format";
import { ArrowRightIcon, DownloadIcon } from "../components/Icons";
import { RowEvidence } from "../components/RowEvidence";
import { ErrorState, LoadingState } from "../components/States";

export default function LineDetailPage() {
  const { lineId = "" } = useParams<{ lineId: string }>();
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

  const row = result?.rows.find((item) => item.id === lineId) ?? null;
  const index = row && result ? result.rows.findIndex((item) => item.id === row.id) : -1;
  const previous = index > 0 && result ? result.rows[index - 1] : undefined;
  const next = index >= 0 && result && index < result.rows.length - 1 ? result.rows[index + 1] : undefined;

  return (
    <div className="mx-auto max-w-5xl px-5 py-8 sm:px-8 sm:py-10">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <Link to="/demo" className="link-arrow text-sm">
          <span aria-hidden="true">←</span> Back to the synthetic demo
        </Link>
        <div className="flex flex-wrap items-center gap-2">
          <SyntheticBadge />
          {result && (
            <span className="font-mono text-[10px] uppercase tracking-wider text-ink-faint">
              {formatPeriod(result.period)}
            </span>
          )}
        </div>
      </div>

      {loading && (
        <div className="mt-8">
          <LoadingState message="Loading the synthetic ledger…" />
        </div>
      )}

      {!loading && error !== null && (
        <div className="mt-8">
          <ErrorState
            title="This line could not be loaded"
            message="The demo ledger did not load from the API. Try again; nothing was stored."
            onRetry={() => setRunKey((k) => k + 1)}
          />
        </div>
      )}

      {!loading && result && !row && (
        <div className="mt-8 border border-rule bg-paper-raised p-6 shadow-card sm:p-8">
          <p className="eyebrow">Not in the synthetic ledger</p>
          <h1 className="mt-2 font-display text-3xl font-semibold leading-tight sm:text-4xl">
            No line with ID <span className="font-mono text-2xl">{lineId || "(blank)"}</span>
          </h1>
          <p className="mt-3 max-w-xl text-sm leading-relaxed text-ink-soft">
            The demo ledger has {result.summary.rows} rows with IDs from register rows{" "}
            <span className="font-mono">r0001</span> and GSTR-2B rows <span className="font-mono">b0001</span>.
            Pick a row from the full ledger instead.
          </p>
          <Link to="/demo" className="btn-primary mt-5">
            View all rows
            <ArrowRightIcon className="size-4" />
          </Link>
        </div>
      )}

      {!loading && result && row && (
        <>
          <header className="mt-6 flex flex-col gap-4 border-b border-rule pb-6 sm:flex-row sm:items-end sm:justify-between">
            <div>
              <p className="eyebrow">Line detail · {row.label.title}</p>
              <h1 className="mt-1.5 font-display text-4xl font-semibold leading-none tracking-tight sm:text-5xl">
                {row.id}
              </h1>
              <p className="mt-3 max-w-xl text-sm leading-relaxed text-ink-soft">
                One row from the synthetic ledger, with both sides of the evidence and the rule
                that placed it.
              </p>
            </div>
            <button
              type="button"
              className="btn-secondary self-start sm:self-auto"
              onClick={() => exportRowJson(row, result.period)}
            >
              <DownloadIcon className="size-3.5" />
              Export row JSON
            </button>
          </header>

          <div className="mt-6">
            <RowEvidence row={row} variant="page" />
          </div>

          <nav
            aria-label="Adjacent rows"
            className="mt-10 flex flex-col gap-3 border-t border-rule pt-5 sm:flex-row sm:items-center sm:justify-between"
          >
            {previous ? (
              <Link to={`/demo/lines/${previous.id}`} className="btn-secondary">
                <span aria-hidden="true">←</span> {previous.id} · {previous.label.title}
              </Link>
            ) : (
              <span />
            )}
            {next ? (
              <Link to={`/demo/lines/${next.id}`} className="btn-secondary">
                {next.id} · {next.label.title} <span aria-hidden="true">→</span>
              </Link>
            ) : (
              <span />
            )}
          </nav>
        </>
      )}
    </div>
  );
}
