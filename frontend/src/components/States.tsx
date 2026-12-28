import type { ReactNode } from "react";
import { AlertIcon, RotateIcon } from "./Icons";

export function LoadingState({ message }: { message: string }) {
  return (
    <div
      role="status"
      aria-live="polite"
      className="flex flex-col items-center justify-center gap-3 border border-rule bg-paper-raised px-6 py-14 text-center"
    >
      <span
        className="inline-block size-6 animate-spin rounded-full border-2 border-rule border-t-indigo motion-reduce:animate-none"
        aria-hidden="true"
      />
      <p className="font-mono text-xs uppercase tracking-wider text-ink-soft">{message}</p>
    </div>
  );
}

export function ErrorState({
  title,
  message,
  onRetry,
  retryLabel = "Try again",
  children,
}: {
  title: string;
  message: string;
  onRetry?: () => void;
  retryLabel?: string;
  children?: ReactNode;
}) {
  return (
    <div role="alert" className="border border-open/30 bg-paper-raised p-6 shadow-card">
      <div className="flex items-start gap-3">
        <span className="mt-0.5 inline-flex size-8 shrink-0 items-center justify-center border border-open/30 bg-open-bg text-open">
          <AlertIcon className="size-4" />
        </span>
        <div className="min-w-0">
          <h2 className="font-display text-2xl">{title}</h2>
          <p className="mt-1.5 text-sm leading-relaxed text-ink-soft">{message}</p>
        </div>
      </div>
      {onRetry && (
        <button type="button" className="btn-secondary mt-5" onClick={onRetry}>
          <RotateIcon className="size-3.5" />
          {retryLabel}
        </button>
      )}
      {children}
    </div>
  );
}
