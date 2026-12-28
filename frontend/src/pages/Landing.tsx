import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { getShowcaseMetrics } from "../api/client";
import type { ShowcaseMetrics } from "../api/types";
import { BucketStamp, SyntheticBadge } from "../components/Badges";
import { ArrowRightIcon, CheckIcon, CloseIcon, DownloadIcon } from "../components/Icons";
import { BUCKET_ORDER, bucketMeta, formatPeriod } from "../lib/format";

const HERO_ROWS: {
  supplier: string;
  invoice: string;
  amount: string;
  bucket: (typeof BUCKET_ORDER)[number];
}[] = [
  {
    supplier: "Bharat Weaves Pvt Ltd",
    invoice: "INV/0101/26-27",
    amount: "₹11,800.00",
    bucket: "matched",
  },
  {
    supplier: "Bharat Weaves Pvt Ltd",
    invoice: "INV/0201/26-27",
    amount: "₹23,600.00",
    bucket: "matched_with_diff",
  },
  {
    supplier: "Kaveri Packaging LLP",
    invoice: "INV/0401/26-27",
    amount: "₹14,160.00",
    bucket: "open",
  },
  {
    supplier: "Sabarmati Polymers",
    invoice: "INV/0601/26-27",
    amount: "₹10,620.00",
    bucket: "ambiguous",
  },
];

const STEPS = [
  {
    n: "01",
    title: "Read the files",
    text: "Purchase register as CSV or XLSX, GSTR-2B as JSON. Rows that fail validation are reported with row, column and reason.",
  },
  {
    n: "02",
    title: "Normalise",
    text: "Amounts become integer paise. Invoice keys, document types, GSTIN state codes and check digits are normalised and validated.",
  },
  {
    n: "03",
    title: "Match in tiers",
    text: "T0 exact key and total. T1 invoice-key variants. T2 fuzzy scoring on supplier, amount, date and key similarity. No tier reaches past its threshold.",
  },
  {
    n: "04",
    title: "Assign a bucket",
    text: "Every line lands in matched, tax-head diff, in register only, in 2B only, ambiguous or RCM. Ambiguity and same-PAN hints never auto-accept.",
  },
  {
    n: "05",
    title: "Explain and flag",
    text: "Each row carries the rule used, the score, flags, the raw source row and a suggested next step for a human reviewer.",
  },
  {
    n: "06",
    title: "Export the evidence",
    text: "Download every exception as CSV or the full result as JSON. Files stay in memory for the request; nothing is stored.",
  },
];

function MetricValue({ value, pending }: { value: string; pending: boolean }) {
  if (pending) {
    return (
      <span
        className="inline-block h-9 w-24 animate-pulse rounded-sm bg-paper-deep align-middle motion-reduce:animate-none"
        aria-hidden="true"
      />
    );
  }
  return <>{value}</>;
}

export default function Landing() {
  const [metrics, setMetrics] = useState<ShowcaseMetrics | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let active = true;
    getShowcaseMetrics()
      .then((data) => {
        if (active) setMetrics(data);
      })
      .catch(() => {
        if (active) setFailed(true);
      });
    return () => {
      active = false;
    };
  }, []);

  const pending = metrics === null && !failed;
  const m = metrics?.matching;
  const pct = (value: number | undefined) =>
    value === undefined ? "—" : `${Math.round(value * 100)}%`;

  return (
    <div>
      {/* Hero */}
      <section className="relative overflow-hidden border-b border-rule">
        <div
          className="pointer-events-none absolute inset-0 opacity-60"
          style={{
            backgroundImage:
              "repeating-linear-gradient(to bottom, transparent 0, transparent 31px, rgba(22,35,29,0.055) 31px, rgba(22,35,29,0.055) 32px)",
            maskImage: "linear-gradient(to bottom, black, transparent 92%)",
            WebkitMaskImage: "linear-gradient(to bottom, black, transparent 92%)",
          }}
          aria-hidden="true"
        />
        <div className="relative mx-auto grid max-w-6xl gap-12 px-5 pb-16 pt-12 sm:px-8 sm:pb-20 sm:pt-16 lg:grid-cols-[1.08fr_0.92fr] lg:items-center lg:gap-14 lg:pt-20">
          <div>
            <p className="eyebrow">GST input tax credit reconciliation · engine-only build</p>
            <h1 className="mt-4 font-display text-[2.6rem] font-semibold leading-[1.04] tracking-[-0.02em] sm:text-6xl lg:text-[4.2rem]">
              Your GSTR-2B and books disagree.{" "}
              <em className="font-medium text-stamp">See exactly where.</em>
            </h1>
            <p className="mt-6 max-w-xl text-base leading-relaxed text-ink-soft sm:text-lg">
              TaxRecon reconciles a purchase register against GSTR-2B line by line, puts every
              line in a named bucket, and shows the rule, source row and next step behind it.
              No AI model is called. Nothing is stored.
            </p>
            <div className="mt-7 flex flex-wrap items-center gap-3">
              <Link to="/demo" className="btn-primary !px-5 !py-3">
                Open the synthetic demo
                <ArrowRightIcon className="size-4" />
              </Link>
              <Link to="/reconcile" className="btn-secondary !px-5 !py-3">
                Reconcile your own files
              </Link>
            </div>
            <p className="mt-4 max-w-lg text-xs leading-relaxed text-ink-faint">
              Pre-alpha, deliberately narrow: deterministic matching T0–T2 only. No filing, no
              legal or tax advice, no account and no data retention.
            </p>
          </div>

          {/* Ledger excerpt */}
          <div className="relative">
            <div
              className="absolute -inset-3 -rotate-1 rounded-sm border border-rule/70 bg-paper-deep/50"
              aria-hidden="true"
            />
            <div className="relative overflow-hidden rounded-sm border border-ink/20 bg-paper-raised shadow-card-lift">
              <div className="flex flex-wrap items-center justify-between gap-3 border-b border-rule bg-paper-deep/60 px-4 py-3 sm:px-5">
                <div>
                  <p className="font-mono text-[10px] uppercase tracking-[0.16em] text-ink-faint">
                    Demo ledger · {formatPeriod("2026-10")}
                  </p>
                  <p className="mt-0.5 font-display text-lg font-semibold leading-tight">
                    Sharma Textiles &amp; Trading
                  </p>
                </div>
                <SyntheticBadge />
              </div>
              <div className="ledger-paper px-4 py-2 sm:px-5">
                <ul className="divide-y divide-rule/70">
                  {HERO_ROWS.map((row) => (
                    <li key={row.invoice} className="flex items-center justify-between gap-3 py-3.5">
                      <div className="min-w-0">
                        <p className="truncate text-[13px] font-medium leading-tight">{row.supplier}</p>
                        <p className="mt-1 font-mono text-[11px] text-ink-faint">
                          {row.invoice} · <span className="tabular-nums">{row.amount}</span>
                        </p>
                      </div>
                      <BucketStamp bucket={row.bucket} />
                    </li>
                  ))}
                </ul>
              </div>
              <div className="flex flex-wrap items-center justify-between gap-2 border-t border-rule bg-paper px-4 py-3 sm:px-5">
                <p className="text-xs text-ink-soft">
                  Excerpt from the bundled synthetic fixture. 19 rows in full, 12 need review.
                </p>
                <Link to="/demo" className="link-arrow whitespace-nowrap text-xs">
                  See all 19 lines
                  <ArrowRightIcon className="size-3.5" />
                </Link>
              </div>
            </div>
          </div>
        </div>
      </section>

      {/* Measured evidence */}
      <section aria-labelledby="evidence-heading" className="border-b border-rule bg-paper-raised/70">
        <div className="mx-auto max-w-6xl px-5 py-10 sm:px-8 sm:py-12">
          <div className="flex flex-wrap items-end justify-between gap-x-6 gap-y-2">
            <div>
              <p className="eyebrow">Measured, not asserted</p>
              <h2 id="evidence-heading" className="mt-1 font-display text-2xl font-semibold sm:text-3xl">
                Engine match gate
              </h2>
            </div>
            {metrics && (
              <p className="text-xs leading-relaxed text-ink-faint sm:text-right">
                Source: <span className="font-mono">{metrics.source_report}</span>
                <br />
                Report dated {metrics.measured_on} ·{" "}
                {metrics.gold_set.kind.toLowerCase()}
              </p>
            )}
          </div>

          {failed ? (
            <p role="status" className="mt-5 border-l-2 border-diff bg-diff-bg/50 px-3 py-2 text-sm text-ink-soft">
              Live metrics could not be loaded right now. The committed report lives at{" "}
              <span className="font-mono text-xs">evals/reports/engine-spike.json</span> in the
              repository.
            </p>
          ) : (
            <dl className="mt-6 grid grid-cols-2 gap-px overflow-hidden rounded-sm border border-rule bg-rule lg:grid-cols-4">
              <div className="bg-paper-raised p-4 sm:p-5">
                <dt className="font-mono text-[10px] font-medium uppercase tracking-[0.14em] text-ink-faint">
                  Synthetic match cases
                </dt>
                <dd className="mt-2 font-display text-4xl font-semibold leading-none tabular-nums">
                  <MetricValue value={metrics ? String(metrics.gold_set.cases) : "—"} pending={pending} />
                </dd>
                <dd className="mt-2 text-xs text-ink-soft">
                  {metrics
                    ? `${metrics.gold_set.expected_pairs} expected pairs · ${metrics.gold_set.kind.toLowerCase()}`
                    : "Loading the committed eval report…"}
                </dd>
              </div>
              <div className="bg-paper-raised p-4 sm:p-5">
                <dt className="font-mono text-[10px] font-medium uppercase tracking-[0.14em] text-ink-faint">
                  Expected pairs matched
                </dt>
                <dd className="mt-2 font-display text-4xl font-semibold leading-none tabular-nums text-matched">
                  <MetricValue
                    value={m ? `${m.matched_pairs} / ${m.expected_pairs}` : "—"}
                    pending={pending}
                  />
                </dd>
                <dd className="mt-2 text-xs text-ink-soft">
                  Precision {pending ? "…" : pct(m?.precision)} · recall {pending ? "…" : pct(m?.recall)}
                </dd>
              </div>
              <div className="bg-paper-raised p-4 sm:p-5">
                <dt className="font-mono text-[10px] font-medium uppercase tracking-[0.14em] text-ink-faint">
                  False matches
                </dt>
                <dd className="mt-2 font-display text-4xl font-semibold leading-none tabular-nums">
                  <MetricValue value={m ? String(m.false_matches) : "—"} pending={pending} />
                </dd>
                <dd className="mt-2 text-xs text-ink-soft">
                  Gate: {m ? m.false_matches === m.gates.false_matches_max ? "0 allowed" : "fail" : "…"} ·
                  wrong pairs {pending ? "…" : m?.wrong_pairs}
                </dd>
              </div>
              <div className="bg-paper-raised p-4 sm:p-5">
                <dt className="font-mono text-[10px] font-medium uppercase tracking-[0.14em] text-ink-faint">
                  Gate result
                </dt>
                <dd className="mt-2 font-display text-4xl font-semibold leading-none">
                  <MetricValue
                    value={m ? (m.gate_pass ? "PASS" : "FAIL") : "—"}
                    pending={pending}
                  />
                </dd>
                <dd className="mt-2 text-xs text-ink-soft">
                  Precision ≥ {m ? pct(m.gates.precision_min) : "…"} · recall ≥{" "}
                  {m ? pct(m.gates.recall_min) : "…"}
                </dd>
              </div>
            </dl>
          )}
        </div>
      </section>

      {/* How it works */}
      <section id="how-it-works" className="border-b border-rule">
        <div className="mx-auto max-w-6xl px-5 py-14 sm:px-8 sm:py-16">
          <div className="max-w-2xl">
            <p className="eyebrow">How a run works</p>
            <h2 className="mt-2 font-display text-3xl font-semibold leading-tight sm:text-4xl">
              Six steps from two files to a reviewable ledger.
            </h2>
            <p className="mt-4 text-base leading-relaxed text-ink-soft">
              The orchestrator is plain Python. Each step has a narrow job, and every bucket can
              be traced back to the rows that produced it.
            </p>
          </div>
          <ol className="mt-9 grid gap-px overflow-hidden rounded-sm border border-rule bg-rule sm:grid-cols-2 lg:grid-cols-3">
            {STEPS.map((step) => (
              <li key={step.n} className="bg-paper-raised p-5 sm:p-6">
                <div className="flex items-baseline gap-3">
                  <span className="font-mono text-sm font-semibold text-stamp">{step.n}</span>
                  <h3 className="font-display text-xl font-semibold leading-tight">{step.title}</h3>
                </div>
                <p className="mt-3 text-sm leading-relaxed text-ink-soft">{step.text}</p>
              </li>
            ))}
          </ol>
        </div>
      </section>

      {/* Buckets */}
      <section className="border-b border-rule bg-paper-raised/60">
        <div className="mx-auto max-w-6xl px-5 py-14 sm:px-8 sm:py-16">
          <div className="flex flex-wrap items-end justify-between gap-4">
            <div className="max-w-2xl">
              <p className="eyebrow">Reading the ledger</p>
              <h2 className="mt-2 font-display text-3xl font-semibold leading-tight sm:text-4xl">
                Six buckets. No line gets a vague answer.
              </h2>
            </div>
            <Link to="/demo" className="link-arrow text-sm">
              Try them in the synthetic demo
              <ArrowRightIcon className="size-4" />
            </Link>
          </div>
          <ul className="mt-8 grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {BUCKET_ORDER.map((bucket) => (
              <li key={bucket} className="card flex flex-col gap-3 p-4">
                <div>
                  <BucketStamp bucket={bucket} />
                </div>
                <p className="text-sm leading-relaxed text-ink-soft">{bucketMeta[bucket].summary}</p>
              </li>
            ))}
          </ul>
        </div>
      </section>

      {/* Honest scope */}
      <section className="border-b border-rule">
        <div className="mx-auto max-w-6xl px-5 py-14 sm:px-8 sm:py-16">
          <div className="max-w-2xl">
            <p className="eyebrow">Scope, plainly</p>
            <h2 className="mt-2 font-display text-3xl font-semibold leading-tight sm:text-4xl">
              What this build does — and what waits.
            </h2>
            <p className="mt-4 text-base leading-relaxed text-ink-soft">
              TaxRecon is pre-alpha. This deployment is a focused slice built to be inspected,
              not a finished compliance product. If something is not listed on the left, assume
              it is not shipped.
            </p>
          </div>

          {metrics ? (
            <div className="mt-8 grid gap-4 lg:grid-cols-2">
              <div className="card p-5 sm:p-6">
                <h3 className="font-display text-2xl font-semibold">In this build</h3>
                <ul className="mt-4 space-y-2.5">
                  {metrics.scope.shipped.map((item) => (
                    <li key={item} className="flex items-start gap-2.5 text-sm leading-relaxed text-ink">
                      <span className="mt-0.5 inline-flex size-4 shrink-0 items-center justify-center rounded-full bg-matched-bg text-matched">
                        <CheckIcon className="size-3" />
                      </span>
                      {item}
                    </li>
                  ))}
                </ul>
              </div>
              <div className="card p-5 sm:p-6">
                <h3 className="font-display text-2xl font-semibold">Not in this build yet</h3>
                <ul className="mt-4 space-y-2.5">
                  {metrics.scope.not_shipped.map((item) => (
                    <li key={item} className="flex items-start gap-2.5 text-sm leading-relaxed text-ink-soft">
                      <span className="mt-0.5 inline-flex size-4 shrink-0 items-center justify-center rounded-full bg-paper-deep text-ink-faint">
                        <CloseIcon className="size-2.5" />
                      </span>
                      {item}
                    </li>
                  ))}
                </ul>
              </div>
            </div>
          ) : failed ? (
            <p className="mt-6 text-sm text-ink-soft">
              Scope lists could not be loaded from the API. The API is required to run the demo
              and uploads.
            </p>
          ) : (
            <div className="mt-8 grid gap-4 lg:grid-cols-2" aria-hidden="true">
              <div className="h-64 animate-pulse rounded-sm border border-rule bg-paper-raised motion-reduce:animate-none" />
              <div className="h-64 animate-pulse rounded-sm border border-rule bg-paper-raised motion-reduce:animate-none" />
            </div>
          )}

          <p className="mt-5 max-w-3xl border-l-2 border-diff bg-diff-bg/40 px-3.5 py-2.5 text-xs leading-relaxed text-ink-soft">
            <span className="font-medium text-ink">Why no AI diagnosis?</span> The LLM layer is
            intentionally absent. There is no diagnosis gold set or agent yet, so shipping
            generated advice would mean asking you to trust output nobody can measure. The
            matching engine comes first, with its own gate.
          </p>
        </div>
      </section>

      {/* CTA */}
      <section className="mx-auto max-w-6xl px-5 py-14 sm:px-8 sm:py-16">
        <div className="overflow-hidden rounded-sm border border-ink bg-ink text-paper shadow-card-lift">
          <div
            className="px-6 py-9 sm:px-10 sm:py-12"
            style={{
              backgroundImage:
                "repeating-linear-gradient(to bottom, transparent 0, transparent 31px, rgba(243,237,223,0.07) 31px, rgba(243,237,223,0.07) 32px)",
            }}
          >
            <div className="grid gap-8 lg:grid-cols-[1.2fr_0.8fr] lg:items-center">
              <div>
                <p className="font-mono text-[11px] font-medium uppercase tracking-[0.18em] text-paper/60">
                  Two ways in
                </p>
                <h2 className="mt-3 max-w-xl font-display text-3xl font-semibold leading-tight text-paper sm:text-4xl">
                  Inspect the synthetic ledger, or bring your own two files.
                </h2>
                <p className="mt-4 max-w-xl text-sm leading-relaxed text-paper/75">
                  The demo runs the real engine on invented suppliers and invoices. Uploads run
                  the same engine in memory: a purchase register (CSV or XLSX) and a GSTR-2B
                  JSON export for one return period.
                </p>
              </div>
              <div className="flex flex-col gap-3">
                <Link to="/demo" className="btn-primary !border-paper !bg-paper !px-5 !py-3 !text-ink hover:!bg-paper-deep">
                  Open the synthetic demo
                  <ArrowRightIcon className="size-4" />
                </Link>
                <Link
                  to="/reconcile"
                  className="inline-flex items-center justify-center gap-2 rounded-sm border border-paper/40 px-5 py-3 font-mono text-xs font-medium uppercase tracking-wider text-paper transition-colors hover:border-paper hover:bg-paper/10"
                >
                  Reconcile your files
                </Link>
                <a
                  href="/api/v1/demo/files/register.csv"
                  className="inline-flex items-center justify-center gap-2 px-2 py-1.5 font-mono text-[11px] uppercase tracking-wider text-paper/70 underline decoration-paper/30 underline-offset-4 hover:text-paper"
                >
                  <DownloadIcon className="size-3.5" />
                  Sample register CSV
                </a>
                <a
                  href="/api/v1/demo/files/gstr2b.json"
                  className="inline-flex items-center justify-center gap-2 px-2 py-1.5 font-mono text-[11px] uppercase tracking-wider text-paper/70 underline decoration-paper/30 underline-offset-4 hover:text-paper"
                >
                  <DownloadIcon className="size-3.5" />
                  Sample GSTR-2B JSON
                </a>
              </div>
            </div>
          </div>
        </div>
      </section>
    </div>
  );
}
