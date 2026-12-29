import { useEffect } from "react";
import { Link, NavLink, Outlet, useLocation } from "react-router-dom";

const NAV_ITEMS = [
  { to: "/", label: "Overview", end: true },
  { to: "/demo", label: "Demo", end: false },
  { to: "/reconcile", label: "Reconcile", end: false },
];

function BrandMark() {
  return (
    <span
      className="relative inline-flex size-7 shrink-0 items-center justify-center rounded-sm bg-ink sm:size-8"
      aria-hidden="true"
    >
      <svg viewBox="0 0 64 64" className="size-6" focusable="false">
        <path
          d="M15 21h34M15 31h34M15 41h24"
          stroke="#F3EDDF"
          strokeWidth="4"
          strokeLinecap="square"
          fill="none"
        />
        <rect x="42" y="38" width="14" height="14" fill="#B23A26" />
      </svg>
    </span>
  );
}

export default function App() {
  const location = useLocation();

  useEffect(() => {
    window.scrollTo({ top: 0, left: 0, behavior: "auto" });
  }, [location.pathname]);

  return (
    <div className="flex min-h-screen flex-col overflow-x-clip">
      <a
        href="#main-content"
        className="sr-only focus:not-sr-only focus:absolute focus:left-4 focus:top-3 focus:z-50 focus:rounded-sm focus:bg-ink focus:px-3 focus:py-2 focus:font-mono focus:text-xs focus:uppercase focus:tracking-wider focus:text-paper"
      >
        Skip to main content
      </a>

      <header className="sticky top-0 z-40 border-b border-rule bg-paper/90 backdrop-blur supports-[backdrop-filter]:bg-paper/80">
        <div className="mx-auto flex h-16 max-w-6xl items-center justify-between gap-1.5 px-3 sm:gap-4 sm:px-8">
          <Link
            to="/"
            className="group inline-flex shrink-0 items-center gap-1.5 rounded-sm text-ink sm:gap-2.5"
            aria-label="TaxRecon home"
          >
            <BrandMark />
            <span className="flex flex-col leading-none">
              <span className="font-display text-lg font-semibold tracking-tight sm:text-[1.35rem]">
                TaxRecon
              </span>
              <span className="mt-0.5 hidden font-mono text-[9px] uppercase tracking-[0.18em] text-ink-faint sm:block">
                ITC reconciliation ledger
              </span>
            </span>
          </Link>
          <nav aria-label="Primary" className="flex items-center gap-0 sm:gap-1">
            {NAV_ITEMS.map((item) => (
              <NavLink
                key={item.to}
                to={item.to}
                end={item.end}
                className={({ isActive }) =>
                  `whitespace-nowrap rounded-sm px-1.5 py-2 font-mono text-[10px] font-medium uppercase tracking-[0.03em] transition-colors sm:px-3 sm:text-[11px] sm:tracking-[0.12em] ${
                    isActive
                      ? "bg-ink text-paper"
                      : "text-ink-soft hover:bg-paper-deep hover:text-ink"
                  }`
                }
              >
                {item.label}
              </NavLink>
            ))}
          </nav>
        </div>
      </header>

      <main id="main-content" tabIndex={-1} className="flex-1 outline-none">
        <Outlet />
      </main>

      <footer className="border-t border-rule bg-paper-raised/70">
        <div className="mx-auto max-w-6xl px-5 py-9 sm:px-8">
          <div className="grid gap-8 md:grid-cols-[1.3fr_0.7fr]">
            <div>
              <div className="flex items-center gap-2.5">
                <BrandMark />
                <span className="font-display text-xl font-semibold tracking-tight">TaxRecon</span>
              </div>
              <p className="mt-3 max-w-xl text-xs leading-relaxed text-ink-soft">
                GST input tax credit reconciliation that shows its work. This is an engine-only,
                pre-alpha build: deterministic matching T0–T2, no AI diagnosis layer, and files
                processed in memory for a single response. Nothing here is tax or legal advice.
              </p>
            </div>
            <nav aria-label="Footer" className="grid grid-cols-2 gap-x-6 gap-y-2 text-xs">
              <Link to="/demo" className="text-ink-soft underline decoration-rule underline-offset-4 hover:text-ink">
                Synthetic demo
              </Link>
              <Link to="/reconcile" className="text-ink-soft underline decoration-rule underline-offset-4 hover:text-ink">
                Reconcile files
              </Link>
              <a
                href="/api/v1/demo/files/register.csv"
                className="text-ink-soft underline decoration-rule underline-offset-4 hover:text-ink"
              >
                Sample register
              </a>
              <a
                href="/api/v1/demo/files/gstr2b.json"
                className="text-ink-soft underline decoration-rule underline-offset-4 hover:text-ink"
              >
                Sample GSTR-2B
              </a>
              <a
                href="/api/v1/health"
                className="text-ink-soft underline decoration-rule underline-offset-4 hover:text-ink"
              >
                API health
              </a>
            </nav>
          </div>
          <div className="mt-8 flex flex-col gap-2 border-t border-rule-soft pt-4 font-mono text-[10px] uppercase tracking-[0.14em] text-ink-faint sm:flex-row sm:items-center sm:justify-between">
            <span>Engine-only preview · T0–T2</span>
            <span>Measured, not asserted.</span>
          </div>
        </div>
      </footer>
    </div>
  );
}
