/** Card, page header, status badge and the empty/error states every view needs. */

import type { ReactNode } from "react";
import { motion } from "framer-motion";

export function Card({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <section className={"mp-card " + (className ?? "")}>
      {children}
    </section>
  );
}

export function PageHeader({
  title,
  subtitle,
  note,
  kicker = "Market intelligence workspace",
}: {
  title: string;
  subtitle?: string | undefined;
  note?: string | undefined;
  /** v10: per-page kicker line above the title. */
  kicker?: string;
}) {
  return (
    <motion.header
      initial={{ opacity: 0, y: 14 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.5, ease: [0.22, 1, 0.36, 1] }}
      className="mp-hero mb-7 px-6 py-6 md:px-8 md:py-7"
    >
      <div className="mp-hero-body">
        <p className="mp-hero-kicker">{kicker}</p>
        <h1 className="mp-hero-title mt-2.5">{title}</h1>
        <div className="mp-hero-underline" aria-hidden="true" />
        {subtitle !== undefined && <p className="mp-page-subtitle mt-3">{subtitle}</p>}
        {note !== undefined && (
          <p className="mt-3 max-w-3xl rounded-md border border-navy-700 bg-navy-800/60 px-3 py-2 text-sm text-ink-300">
            {note}
          </p>
        )}
      </div>
    </motion.header>
  );
}

/** "Showing first 50 of 132" — one honest line for every capped list. */
export function ListLimitNote({
  shown,
  total,
  noun = "rows",
}: {
  shown: number;
  total: number | undefined;
  noun?: string;
}) {
  if (total !== undefined && total <= shown) return null;
  return (
    <p className="mt-2 text-xs text-ink-400">
      {total !== undefined
        ? `Showing the first ${String(shown)} ${noun} of ${String(total)}. Refine your filters to see more.`
        : `Showing the first ${String(shown)} ${noun}. Refine your filters to narrow the list.`}
    </p>
  );
}

export type StatusTone = "ok" | "warn" | "error" | "info";

const TONES: Record<StatusTone, string> = {
  ok: "bg-navy-800 text-status-ok border-status-ok/40",
  warn: "bg-navy-800 text-status-warn border-status-warn/40",
  error: "bg-navy-800 text-status-error border-status-error/40",
  info: "bg-navy-800 text-status-info border-status-info/40",
};

/** Status is ALWAYS text + color (never color alone — accessibility). */
export function StatusBadge({ tone, label }: { tone: StatusTone; label: string }) {
  return (
    <span className={"inline-block rounded-full border px-2.5 py-0.5 text-xs font-medium " + TONES[tone]}>
      {label}
    </span>
  );
}

export function EmptyState({ title, hint }: { title: string; hint?: string }) {
  return (
    <div className="mp-empty-state">
      <p className="font-medium text-ink-200">{title}</p>
      {hint !== undefined && <p className="mt-1 text-sm text-ink-400">{hint}</p>}
    </div>
  );
}

export function ErrorState({ message, onRetry }: { message: string; onRetry?: () => void }) {
  return (
    <div role="alert" className="mp-card border-status-error/40">
      <p className="font-medium text-ink-200">{message}</p>
      {onRetry !== undefined && (
        <button
          type="button"
          className="mt-3 rounded-md border border-navy-600 px-3 py-1.5 text-sm text-ink-200 hover:bg-navy-800"
          onClick={onRetry}
        >
          Try again
        </button>
      )}
    </div>
  );
}
