import { Link } from "react-router-dom";
import { ArrowRightIcon } from "../components/Icons";

export default function NotFoundPage() {
  return (
    <div className="mx-auto max-w-3xl px-5 py-20 text-center sm:px-8 sm:py-28">
      <p className="eyebrow">Error 404</p>
      <p className="mt-4 font-display text-7xl font-semibold leading-none text-stamp sm:text-8xl">
        404
      </p>
      <h1 className="mt-5 font-display text-3xl font-semibold leading-tight sm:text-4xl">
        This page slipped off the ledger.
      </h1>
      <p className="mx-auto mt-4 max-w-md text-sm leading-relaxed text-ink-soft">
        The address does not match a page in this build. Head back to the overview or open the
        synthetic demo to see the engine at work.
      </p>
      <div className="mt-7 flex flex-wrap items-center justify-center gap-3">
        <Link to="/" className="btn-secondary">
          Back to overview
        </Link>
        <Link to="/demo" className="btn-primary">
          Open the synthetic demo
          <ArrowRightIcon className="size-4" />
        </Link>
      </div>
    </div>
  );
}
