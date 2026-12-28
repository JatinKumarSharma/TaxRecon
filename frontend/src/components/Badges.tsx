import type { Bucket } from "../api/types";
import { bucketMeta, flagLabel } from "../lib/format";

export function BucketStamp({
  bucket,
  className = "",
}: {
  bucket: Bucket;
  className?: string;
}) {
  const meta = bucketMeta[bucket];
  return (
    <span
      className={`inline-flex items-center gap-1.5 whitespace-nowrap rounded-sm border px-2 py-0.5 font-mono text-[10px] font-semibold uppercase tracking-[0.1em] ${meta.chipClass} ${className}`}
    >
      <span className={`size-1.5 rounded-full ${meta.dotClass}`} aria-hidden="true" />
      {meta.label}
    </span>
  );
}

export function FlagChips({
  flags,
  className = "",
}: {
  flags: string[];
  className?: string;
}) {
  if (flags.length === 0) return null;
  return (
    <ul className={`flex flex-wrap gap-1.5 ${className}`} aria-label="Flags">
      {flags.map((flag) => (
        <li
          key={flag}
          className="inline-flex items-center gap-1 rounded-sm border border-ink/15 bg-paper px-1.5 py-0.5 font-mono text-[10px] uppercase tracking-wider text-ink-soft"
        >
          <span className="size-1 rounded-full bg-stamp" aria-hidden="true" />
          {flagLabel(flag)}
        </li>
      ))}
    </ul>
  );
}

export function SyntheticBadge({ className = "" }: { className?: string }) {
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-sm border border-stamp/40 bg-open-bg px-2 py-1 font-mono text-[10px] font-semibold uppercase tracking-[0.14em] text-stamp ${className}`}
    >
      <span className="size-1.5 rounded-full bg-stamp" aria-hidden="true" />
      Synthetic demo data
    </span>
  );
}
