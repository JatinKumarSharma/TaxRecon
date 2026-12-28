import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import type { Bucket, ReconcileResult, ReconRow } from "../api/types";
import { exportFlaggedCsv, exportResultJson } from "../lib/export";
import {
  BUCKET_ORDER,
  bucketMeta,
  formatDate,
  formatDocType,
  formatPaise,
  formatScore,
  methodLabel,
} from "../lib/format";
import { BucketStamp, FlagChips } from "./Badges";
import { ArrowRightIcon, CloseIcon, DownloadIcon, SearchIcon } from "./Icons";
import { RowEvidence } from "./RowEvidence";

type TabKey = "all" | "review" | Bucket;

const TABS: { key: TabKey; label: string }[] = [
  { key: "all", label: "All rows" },
  { key: "review", label: "Needs review" },
  ...BUCKET_ORDER.map((bucket) => ({
    key: bucket as TabKey,
    label: bucketMeta[bucket].label,
  })),
];

function tabCount(result: ReconcileResult, key: TabKey): number {
  if (key === "all") return result.summary.rows;
  if (key === "review") return result.summary.exception_count;
  return result.summary.bucket_counts[key];
}

function supplierName(row: ReconRow): string {
  if (row.register) return row.register.party_name || "Supplier not named";
  if (row.bucket === "missing") return "Not in purchase register";
  return "Not named in GSTR-2B export";
}

function matchesQuery(row: ReconRow, query: string): boolean {
  if (!query) return true;
  const fields = [
    row.id,
    row.bucket,
    row.label.title,
    methodLabel(row),
    row.register?.party_name,
    row.gstr2b?.party_name,
    row.register?.gstin,
    row.gstr2b?.gstin,
    row.register?.invoice_no,
    row.gstr2b?.invoice_no,
    row.register?.invoice_key,
    row.gstr2b?.invoice_key,
    row.register?.invoice_date,
    row.gstr2b?.invoice_date,
    ...row.flags,
  ];
  return fields.some((field) => field && field.toLowerCase().includes(query));
}

function SummaryCards({ result }: { result: ReconcileResult }) {
  const { summary } = result;
  const matchedPairs = summary.bucket_counts.matched + summary.bucket_counts.matched_with_diff;
  const cards = [
    {
      term: "Exceptions to review",
      value: String(summary.exception_count),
      hint: "Every bucket except clean matches, plus flagged matches",
      accent: "text-open",
    },
    {
      term: "Matched pairs",
      value: String(matchedPairs),
      hint: `${summary.bucket_counts.matched} exact · ${summary.bucket_counts.matched_with_diff} tax-head diff`,
      accent: "text-matched",
    },
    {
      term: "Value usable in this pass",
      value: formatPaise(summary.eligible_taxable_paise),
      hint: "Paired lines only; tax-head diffs capped at the lower taxable value",
      accent: "text-ink",
    },
    {
      term: "Rows",
      value: String(summary.rows),
      hint: `${summary.register_lines} register lines · ${summary.gstr2b_lines} GSTR-2B lines`,
      accent: "text-ink",
    },
  ];

  return (
    <section aria-label="Summary">
      <dl className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        {cards.map((card) => (
          <div key={card.term} className="card p-4">
            <dt className="font-mono text-[10px] font-medium uppercase tracking-[0.14em] text-ink-faint">
              {card.term}
            </dt>
            <dd className={`mt-1.5 font-display text-3xl font-semibold leading-none tracking-tight tabular-nums ${card.accent}`}>
              {card.value}
            </dd>
            <dd className="mt-2 text-xs leading-snug text-ink-soft">{card.hint}</dd>
          </div>
        ))}
      </dl>
      <p className="mt-3 flex flex-wrap gap-x-2 gap-y-1 border-l-2 border-rule pl-3 text-xs leading-relaxed text-ink-soft">
        <span className="font-medium text-ink">Not counted above:</span>
        <span>
          {formatPaise(summary.unmatched_register_taxable_paise)} taxable value in the
          register has no accepted GSTR-2B counterpart;
        </span>
        <span>
          {formatPaise(summary.gstr2b_only_taxable_paise)} taxable value in GSTR-2B has no
          accepted register counterpart.
        </span>
      </p>
    </section>
  );
}

function RowActions({
  id,
  linkMode,
  onSelect,
  selected,
}: {
  id: string;
  linkMode: boolean;
  onSelect: (id: string) => void;
  selected: boolean;
}) {
  if (linkMode) {
    return (
      <Link
        to={`/demo/lines/${id}`}
        className="inline-flex items-center gap-1 whitespace-nowrap font-mono text-[11px] font-medium uppercase tracking-wider text-indigo underline decoration-indigo/30 underline-offset-4 hover:decoration-indigo"
      >
        Evidence
        <ArrowRightIcon className="size-3.5" />
      </Link>
    );
  }
  return (
    <button
      type="button"
      onClick={() => onSelect(id)}
      aria-pressed={selected}
      className="inline-flex items-center gap-1 whitespace-nowrap font-mono text-[11px] font-medium uppercase tracking-wider text-indigo underline decoration-indigo/30 underline-offset-4 hover:decoration-indigo"
    >
      {selected ? "Viewing" : "Evidence"}
      <ArrowRightIcon className="size-3.5" />
    </button>
  );
}

function InvoiceCell({ row }: { row: ReconRow }) {
  const primary = row.register?.invoice_no ?? row.gstr2b?.invoice_no ?? "—";
  const twoB = row.gstr2b?.invoice_no;
  const differs = Boolean(row.register && twoB && twoB !== row.register.invoice_no);
  const date = row.register?.invoice_date ?? row.gstr2b?.invoice_date ?? "";
  const docType = row.register?.doc_type ?? row.gstr2b?.doc_type ?? "";
  return (
    <div className="min-w-0">
      <p className="truncate font-mono text-[13px] font-medium text-ink">{primary}</p>
      {differs && (
        <p className="mt-0.5 truncate font-mono text-[11px] text-indigo">2B: {twoB}</p>
      )}
      <p className="mt-0.5 whitespace-nowrap text-xs text-ink-faint">
        {date ? formatDate(date) : "No date"}
        {docType && docType !== "invoice" ? ` · ${formatDocType(docType)}` : ""}
      </p>
    </div>
  );
}

export function ReconcileWorkspace({
  result,
  linkMode = false,
  footer,
}: {
  result: ReconcileResult;
  linkMode?: boolean;
  footer?: ReactNode;
}) {
  const [tab, setTab] = useState<TabKey>("all");
  const [query, setQuery] = useState("");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const panelRef = useRef<HTMLElement | null>(null);
  const lastTriggerRef = useRef<HTMLElement | null>(null);
  const focusPanelOnOpenRef = useRef(false);
  const restoreFocusOnCloseRef = useRef(false);

  useEffect(() => {
    setTab("all");
    setQuery("");
    setSelectedId(null);
    lastTriggerRef.current = null;
    focusPanelOnOpenRef.current = false;
    restoreFocusOnCloseRef.current = false;
  }, [result]);

  const selectedRow = useMemo(
    () => (selectedId ? result.rows.find((row) => row.id === selectedId) ?? null : null),
    [result.rows, selectedId]
  );

  useEffect(() => {
    if (linkMode) return;
    if (selectedRow) {
      const panel = panelRef.current;
      if (panel && focusPanelOnOpenRef.current) {
        focusPanelOnOpenRef.current = false;
        panel.focus({ preventScroll: true });
      }
      if (panel && selectedId) {
        const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
        panel.scrollIntoView({ behavior: reduce ? "auto" : "smooth", block: "start" });
      }
      return;
    }
    if (restoreFocusOnCloseRef.current) {
      restoreFocusOnCloseRef.current = false;
      const trigger = lastTriggerRef.current;
      lastTriggerRef.current = null;
      if (trigger?.isConnected) trigger.focus();
    }
  }, [selectedId, selectedRow, linkMode]);

  const normalizedQuery = query.trim().toLowerCase();
  const filtered = useMemo(() => {
    return result.rows.filter((row) => {
      const tabOk =
        tab === "all" ? true : tab === "review" ? row.is_exception : row.bucket === tab;
      return tabOk && matchesQuery(row, normalizedQuery);
    });
  }, [result.rows, tab, normalizedQuery]);

  const hasExceptions = result.summary.exception_count > 0;
  const showPanel = !linkMode && selectedRow !== null;

  const closePanel = () => {
    restoreFocusOnCloseRef.current = true;
    setSelectedId(null);
  };

  const selectRow = (id: string) => {
    if (selectedId === id) {
      closePanel();
      return;
    }
    const active = document.activeElement;
    if (
      active instanceof HTMLElement &&
      active !== panelRef.current &&
      !panelRef.current?.contains(active)
    ) {
      lastTriggerRef.current = active;
    }
    focusPanelOnOpenRef.current = true;
    setSelectedId(id);
  };

  return (
    <div className="space-y-6">
      <SummaryCards result={result} />

      <div className="space-y-6">
        {showPanel && selectedRow && (
          <section
            ref={panelRef}
            tabIndex={-1}
            aria-label={`Evidence for row ${selectedRow.id}`}
            className="card scroll-mt-24 p-4 outline-none sm:p-6"
          >
            <div className="mb-4 flex items-center justify-between gap-3 border-b border-rule-soft pb-3">
              <p className="eyebrow">Evidence panel</p>
              <button
                type="button"
                className="btn-ghost !px-2"
                onClick={closePanel}
                aria-label="Close evidence panel"
              >
                <CloseIcon className="size-3.5" />
                Close
              </button>
            </div>
            <RowEvidence row={selectedRow} variant="page" onOpenRow={selectRow} />
          </section>
        )}

        <div className="min-w-0">
          <div className="border border-rule bg-paper-raised shadow-card">
            <div className="border-b border-rule px-3 pt-3 sm:px-4">
              <div
                className="-mx-1 flex gap-1 overflow-x-auto pb-0"
                role="group"
                aria-label="Filter rows by bucket"
              >
                {TABS.map((item) => {
                  const active = tab === item.key;
                  return (
                    <button
                      key={item.key}
                      type="button"
                      aria-pressed={active}
                      onClick={() => setTab(item.key)}
                      className={`inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap border-b-2 px-2.5 pb-2.5 pt-1.5 font-mono text-[11px] font-medium uppercase tracking-wider transition-colors ${
                        active
                          ? "border-ink text-ink"
                          : "border-transparent text-ink-faint hover:text-ink"
                      }`}
                    >
                      {item.label}
                      <span
                        className={`rounded-sm px-1.5 py-0.5 text-[10px] tabular-nums ${
                          active ? "bg-ink text-paper" : "bg-paper-deep text-ink-soft"
                        }`}
                      >
                        {tabCount(result, item.key)}
                      </span>
                    </button>
                  );
                })}
              </div>
            </div>

            <div className="flex flex-col gap-3 border-b border-rule-soft px-3 py-3 sm:flex-row sm:items-center sm:justify-between sm:px-4">
              <div className="relative w-full sm:max-w-xs">
                <label htmlFor={`row-search-${linkMode ? "demo" : "upload"}`} className="sr-only">
                  Search rows
                </label>
                <SearchIcon className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-ink-faint" />
                <input
                  id={`row-search-${linkMode ? "demo" : "upload"}`}
                  type="search"
                  value={query}
                  onChange={(event) => setQuery(event.target.value)}
                  placeholder="Search supplier, GSTIN, invoice no…"
                  className="w-full rounded-sm border border-rule bg-paper py-2 pl-8 pr-3 text-sm text-ink placeholder:text-ink-faint/80 focus:border-indigo focus:outline-none focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-indigo"
                />
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  className="btn-secondary !px-3 !py-2"
                  onClick={() => exportFlaggedCsv(result)}
                  disabled={!hasExceptions}
                  title={
                    hasExceptions
                      ? "Download every exception row as CSV"
                      : "No exception rows in this result"
                  }
                >
                  <DownloadIcon className="size-3.5" />
                  Flagged CSV
                </button>
                <button
                  type="button"
                  className="btn-secondary !px-3 !py-2"
                  onClick={() => exportResultJson(result)}
                  title="Download the full result as JSON"
                >
                  <DownloadIcon className="size-3.5" />
                  Full JSON
                </button>
              </div>
            </div>

            <div className="flex flex-wrap items-center justify-between gap-2 px-4 pt-3">
              <p role="status" aria-live="polite" className="text-xs text-ink-soft">
                Showing <span className="font-mono font-medium text-ink">{filtered.length}</span>{" "}
                of <span className="font-mono font-medium text-ink">{result.summary.rows}</span>{" "}
                rows
                {normalizedQuery ? (
                  <>
                    {" "}
                    matching <span className="font-medium text-ink">“{query.trim()}”</span>
                  </>
                ) : null}
                .
              </p>
              {(tab !== "all" || normalizedQuery) && (
                <button
                  type="button"
                  className="btn-ghost"
                  onClick={() => {
                    setTab("all");
                    setQuery("");
                  }}
                >
                  Clear filters
                </button>
              )}
            </div>

            {filtered.length === 0 ? (
              <div className="px-4 pb-10 pt-8 text-center">
                <p className="font-display text-2xl">No rows on this view</p>
                <p className="mx-auto mt-2 max-w-sm text-sm text-ink-soft">
                  Nothing in this bucket matches the current search. Clear the filters to see
                  the full ledger again.
                </p>
                <button
                  type="button"
                  className="btn-secondary mt-4"
                  onClick={() => {
                    setTab("all");
                    setQuery("");
                  }}
                >
                  Clear filters
                </button>
              </div>
            ) : (
              <>
                {/* Desktop ledger table */}
                <div className="hidden overflow-x-auto px-1 pb-1 pt-3 lg:block">
                  <table className="w-full min-w-[980px] border-collapse text-left">
                    <caption className="sr-only">
                      Reconciled rows with bucket, supplier, invoice, taxable values and
                      matching rule
                    </caption>
                    <thead>
                      <tr className="border-y border-rule bg-paper/70">
                        {[
                          { label: "Status", align: "left" },
                          { label: "Supplier & GSTIN", align: "left" },
                          { label: "Invoice & date", align: "left" },
                          { label: "Register taxable", align: "right" },
                          { label: "GSTR-2B taxable", align: "right" },
                          { label: "Match rule", align: "left" },
                          { label: "Evidence", align: "right" },
                        ].map((col) => (
                          <th
                            key={col.label}
                            scope="col"
                            className={`px-3 py-2.5 font-mono text-[10px] font-semibold uppercase tracking-[0.12em] text-ink-faint ${
                              col.align === "right" ? "text-right" : ""
                            }`}
                          >
                            {col.label}
                          </th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {filtered.map((row) => {
                        const isSelected = selectedId === row.id && !linkMode;
                        return (
                          <tr
                            key={row.id}
                            className={`border-b border-rule-soft align-top transition-colors last:border-b-0 ${
                              isSelected ? "bg-indigo-soft/60" : "hover:bg-paper/70"
                            }`}
                          >
                            <td className="px-3 py-3">
                              <BucketStamp bucket={row.bucket} />
                              <FlagChips flags={row.flags} className="mt-1.5" />
                              <p className="mt-1.5 font-mono text-[10px] text-ink-faint">{row.id}</p>
                            </td>
                            <td className="max-w-[15rem] px-3 py-3">
                              <p className="text-sm font-medium leading-snug text-ink">
                                {supplierName(row)}
                              </p>
                              <p className="mt-1 break-all font-mono text-[11px] text-ink-faint">
                                {row.register?.gstin ?? row.gstr2b?.gstin ?? "—"}
                              </p>
                            </td>
                            <td className="max-w-[13rem] px-3 py-3">
                              <InvoiceCell row={row} />
                            </td>
                            <td className="whitespace-nowrap px-3 py-3 text-right font-mono text-[13px] tabular-nums text-ink">
                              {row.register ? formatPaise(row.register.taxable_paise) : <span className="text-ink-faint">—</span>}
                            </td>
                            <td className="whitespace-nowrap px-3 py-3 text-right font-mono text-[13px] tabular-nums text-ink">
                              {row.gstr2b ? formatPaise(row.gstr2b.taxable_paise) : <span className="text-ink-faint">—</span>}
                            </td>
                            <td className="whitespace-nowrap px-3 py-3">
                              <p className="font-mono text-[11px] text-ink-soft">{methodLabel(row)}</p>
                              {row.score !== null && (
                                <p className="mt-0.5 font-mono text-[10px] text-ink-faint">
                                  score {formatScore(row.score)}
                                </p>
                              )}
                            </td>
                            <td className="whitespace-nowrap px-3 py-3 text-right">
                              <RowActions
                                id={row.id}
                                linkMode={linkMode}
                                onSelect={selectRow}
                                selected={isSelected}
                              />
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>

                {/* Mobile / tablet cards */}
                <ul className="space-y-3 px-3 pb-3 pt-3 sm:px-4 lg:hidden">
                  {filtered.map((row) => {
                    const isSelected = selectedId === row.id && !linkMode;
                    const body = (
                      <>
                        <div className="flex items-start justify-between gap-3">
                          <div className="flex flex-wrap items-center gap-2">
                            <BucketStamp bucket={row.bucket} />
                            <span className="font-mono text-[10px] text-ink-faint">{row.id}</span>
                          </div>
                          <span className="font-mono text-[10px] text-ink-faint">
                            {methodLabel(row)}
                          </span>
                        </div>
                        <p className="mt-3 text-sm font-medium leading-snug text-ink">
                          {supplierName(row)}
                        </p>
                        <p className="mt-0.5 break-all font-mono text-[11px] text-ink-faint">
                          {row.register?.gstin ?? row.gstr2b?.gstin ?? "—"}
                        </p>
                        <div className="mt-3">
                          <InvoiceCell row={row} />
                        </div>
                        <dl className="mt-3 grid grid-cols-2 gap-px overflow-hidden border border-rule-soft bg-rule-soft">
                          <div className="bg-paper px-2.5 py-2">
                            <dt className="font-mono text-[10px] uppercase tracking-wider text-ink-faint">
                              Register taxable
                            </dt>
                            <dd className="mt-0.5 font-mono text-sm tabular-nums">
                              {row.register ? formatPaise(row.register.taxable_paise) : "—"}
                            </dd>
                          </div>
                          <div className="bg-paper px-2.5 py-2">
                            <dt className="font-mono text-[10px] uppercase tracking-wider text-ink-faint">
                              GSTR-2B taxable
                            </dt>
                            <dd className="mt-0.5 font-mono text-sm tabular-nums">
                              {row.gstr2b ? formatPaise(row.gstr2b.taxable_paise) : "—"}
                            </dd>
                          </div>
                        </dl>
                        <FlagChips flags={row.flags} className="mt-3" />
                        <span className="mt-3 inline-flex items-center gap-1 font-mono text-[11px] font-medium uppercase tracking-wider text-indigo underline decoration-indigo/30 underline-offset-4">
                          {linkMode ? "Open evidence" : isSelected ? "Viewing evidence" : "Open evidence"}
                          <ArrowRightIcon className="size-3.5" />
                        </span>
                      </>
                    );

                    const cardClass = `block rounded-sm border p-4 transition-colors ${
                      isSelected
                        ? "border-indigo/40 bg-indigo-soft/50"
                        : "border-rule bg-paper hover:border-ink/30"
                    }`;

                    return (
                      <li key={row.id}>
                        {linkMode ? (
                          <Link to={`/demo/lines/${row.id}`} className={cardClass}>
                            {body}
                          </Link>
                        ) : (
                          <button
                            type="button"
                            onClick={() => selectRow(row.id)}
                            aria-pressed={isSelected}
                            className={`${cardClass} w-full text-left`}
                          >
                            {body}
                          </button>
                        )}
                      </li>
                    );
                  })}
                </ul>
              </>
            )}
          </div>

          <details className="mt-4 border border-rule bg-paper-raised/70">
            <summary className="flex cursor-pointer list-none items-center justify-between gap-2 px-4 py-3 font-mono text-[11px] font-medium uppercase tracking-wider text-ink-soft hover:text-ink">
              Run settings &amp; engine details
              <span className="text-ink-faint" aria-hidden="true">
                +
              </span>
            </summary>
            <div className="border-t border-rule-soft px-4 py-4">
              <dl className="grid gap-x-8 gap-y-2 text-xs sm:grid-cols-2 lg:grid-cols-3">
                <div className="flex justify-between gap-3 border-b border-rule-soft pb-1.5">
                  <dt className="text-ink-faint">Engine</dt>
                  <dd className="font-mono text-ink">
                    v{result.engine.version} · {result.engine.tiers}
                  </dd>
                </div>
                <div className="flex justify-between gap-3 border-b border-rule-soft pb-1.5">
                  <dt className="text-ink-faint">AI model used</dt>
                  <dd className="font-mono text-ink">{result.engine.ai_used ? "yes" : "no"}</dd>
                </div>
                <div className="flex justify-between gap-3 border-b border-rule-soft pb-1.5">
                  <dt className="text-ink-faint">Files stored</dt>
                  <dd className="font-mono text-ink">{result.engine.files_stored ? "yes" : "no"}</dd>
                </div>
                <div className="flex justify-between gap-3 border-b border-rule-soft pb-1.5">
                  <dt className="text-ink-faint">T2 minimum score</dt>
                  <dd className="font-mono text-ink">{result.thresholds.t2_min_score}</dd>
                </div>
                <div className="flex justify-between gap-3 border-b border-rule-soft pb-1.5">
                  <dt className="text-ink-faint">T2 runner-up margin</dt>
                  <dd className="font-mono text-ink">{result.thresholds.t2_margin}</dd>
                </div>
                <div className="flex justify-between gap-3 border-b border-rule-soft pb-1.5">
                  <dt className="text-ink-faint">Date window</dt>
                  <dd className="font-mono text-ink">±{result.thresholds.date_window_days} days</dd>
                </div>
                <div className="flex justify-between gap-3 border-b border-rule-soft pb-1.5">
                  <dt className="text-ink-faint">Amount tolerance</dt>
                  <dd className="font-mono text-ink">
                    {formatPaise(result.thresholds.amount_tolerance_paise)}
                  </dd>
                </div>
                <div className="flex justify-between gap-3 border-b border-rule-soft pb-1.5">
                  <dt className="text-ink-faint">Tax-head tolerance</dt>
                  <dd className="font-mono text-ink">
                    {formatPaise(result.thresholds.tax_head_tolerance_paise)}
                  </dd>
                </div>
                <div className="flex justify-between gap-3 border-b border-rule-soft pb-1.5">
                  <dt className="text-ink-faint">Return period</dt>
                  <dd className="font-mono text-ink">{result.period}</dd>
                </div>
              </dl>
              <p className="mt-4 text-xs leading-relaxed text-ink-faint">{result.disclaimer}</p>
            </div>
          </details>

          {footer}
        </div>
      </div>
    </div>
  );
}
