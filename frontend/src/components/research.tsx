/**
 * Shared research-presentation system (Phase 15, v9.0).
 *
 * Every page that shows external research (Trends, Customer Voice,
 * Competitors) and the AI Analyst draw from ONE kit so the product reads as a
 * single professional tool instead of four different screens: page intro,
 * section cards, status pills, empty states, and — the
 * rule this kit enforces — external URLs are ALWAYS rendered through
 * <SourceLink> (a real anchor that opens in a new tab), never as plain text
 * the user clicks and nothing happens. Result cards always carry the summary
 * (the "half info from the source") next to the link, so the value does not
 * depend on the click.
 */

import type { ReactNode } from "react";
import { motion } from "framer-motion";

/** Safe external anchor: only http(s), new tab, no opener leak. */
export function SourceLink({
  href,
  children,
  className = "",
}: {
  href: string | null | undefined;
  children?: ReactNode;
  className?: string;
}) {
  if (!href) return null;
  // Validate outside the render path; a boolean flag keeps JSX out of try/catch
  // (react-hooks/error-boundaries) while preserving the same behaviour.
  let safeHref: string;
  let invalid = false;
  try {
    const parsed = new URL(href);
    if (
      (parsed.protocol !== "https:" && parsed.protocol !== "http:") ||
      parsed.username ||
      parsed.password
    ) {
      invalid = true;
      safeHref = "";
    } else {
      safeHref = parsed.toString();
    }
  } catch {
    invalid = true;
    safeHref = "";
  }
  if (invalid) {
    return (
      <span role="note" className="text-[11px] text-amber-300">
        source URL is invalid
      </span>
    );
  }
  return (
    <a
      href={safeHref}
      target="_blank"
      rel="noopener noreferrer"
      className={`inline-flex items-center gap-1 rounded-md border border-cyan-800/50 bg-cyan-950/30 px-2 py-1 text-xs font-medium text-cyan-200 transition hover:border-gold-500/50 hover:text-gold-200 ${className}`}
    >
      <svg aria-hidden viewBox="0 0 16 16" className="h-3 w-3 fill-current">
        <path d="M10 1h5v5h-1.5V3.56L7.53 9.5 6.47 8.44 12.4 2.5H10V1Z" />
        <path d="M12 8v5H3V4h5V2H3a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2h9a2 2 0 0 0 2-2V8h-2Z" />
      </svg>
      {children ?? "open source"}
    </a>
  );
}

export function Pill({
  tone = "neutral",
  children,
}: {
  tone?: "neutral" | "ok" | "warn" | "error" | "info" | "gold";
  children: ReactNode;
}) {
  const tones: Record<"neutral" | "ok" | "warn" | "error" | "info" | "gold", string> = {
    neutral: "border-navy-600 bg-navy-800 text-ink-300",
    ok: "border-emerald-700/60 bg-emerald-900/30 text-emerald-200",
    warn: "border-amber-700/60 bg-amber-900/30 text-amber-200",
    error: "border-rose-700/60 bg-rose-900/30 text-rose-200",
    info: "border-sky-700/60 bg-sky-900/30 text-sky-200",
    gold: "border-gold-500/40 bg-gold-500/10 text-gold-300",
  };
  return (
    <span
      className={`inline-flex items-center rounded-full border px-2 py-0.5 text-[11px] font-medium ${tones[tone]}`}
    >
      {children}
    </span>
  );
}

/** Shared page header with a concise subtitle and optional evidence limitation. */
export function PageIntro({
  title,
  subtitle,
  note,
  kicker = "Market intelligence workspace",
  actions,
}: {
  title: string;
  subtitle: string;
  note?: ReactNode;
  /** v10: per-page kicker line above the title. */
  kicker?: string;
  /** v10: hero action slot (buttons/chips), right-aligned. */
  actions?: ReactNode;
}) {
  return (
    <motion.header
      initial={{ opacity: 0, y: 14 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.5, ease: [0.22, 1, 0.36, 1] }}
      className="mp-hero mb-7 px-6 py-6 md:px-8 md:py-7"
    >
      <div className="mp-hero-body flex flex-wrap items-end justify-between gap-4">
        <div className="min-w-0">
          <p className="mp-hero-kicker">{kicker}</p>
          <h1 className="mp-hero-title mt-2.5">{title}</h1>
          <div className="mp-hero-underline" aria-hidden="true" />
          <p className="mp-page-subtitle mt-3">{subtitle}</p>
        </div>
        {actions !== undefined && <div className="flex shrink-0 flex-wrap items-center gap-2.5">{actions}</div>}
      </div>
      {note !== undefined ? (
        <p role="note" className="mp-hero-body mt-4 max-w-3xl rounded-xl border border-navy-600 bg-navy-900/70 px-4 py-3 text-xs leading-relaxed text-ink-300">
          {note}
        </p>
      ) : null}
    </motion.header>
  );
}

/** The standard bordered card used for sections and result lists. */
export function SectionCard({
  title,
  subtitle,
  action,
  children,
  ariaLabel,
  className = "",
}: {
  title?: string;
  subtitle?: string;
  action?: ReactNode;
  children: ReactNode;
  ariaLabel?: string;
  className?: string;
}) {
  return (
    <section
      aria-label={ariaLabel ?? title}
      className={`shadow-glow rounded-xl border border-navy-700 bg-navy-900/80 ${className}`}
    >
      {(title !== undefined || action !== undefined) && (
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-navy-700/70 px-4 py-3">
          <div>
            {title !== undefined && (
              <h2 className="text-sm font-semibold text-ink-100">{title}</h2>
            )}
            {subtitle !== undefined && (
              <p className="mt-0.5 text-xs text-ink-400">{subtitle}</p>
            )}
          </div>
          {action}
        </div>
      )}
      <div className="p-4">{children}</div>
    </section>
  );
}

export function EmptyState({
  title,
  hint,
}: {
  title: string;
  hint?: string;
}) {
  return (
    <div className="rounded-lg border border-dashed border-navy-600 bg-navy-900/40 px-4 py-8 text-center">
      <p className="text-sm font-medium text-ink-200">{title}</p>
      {hint !== undefined ? <p className="mt-1 text-xs text-ink-400">{hint}</p> : null}
    </div>
  );
}

/** The scraped real-page snapshot block (v8.3), rendered consistently. */
export function ScrapedBlock({
  scraped,
}: {
  scraped:
    | {
        title?: string;
        site_name?: string;
        prices?: string[];
        error?: string;
        renderer?: string;
      }
    | undefined
    | null;
}) {
  if (scraped === undefined || scraped === null) return null;
  if (scraped.error) {
    return (
      <p className="mt-1 text-[11px] text-amber-300/90">
        page fetch: {scraped.error.slice(0, 140)}
      </p>
    );
  }
  return (
    <p className="mt-1 text-[11px] text-emerald-300/90">
      {scraped.title ? <>scraped page: {scraped.title.slice(0, 120)}</> : null}
      {scraped.site_name ? ` · ${scraped.site_name}` : ""}
      {scraped.prices !== undefined && scraped.prices.length > 0
        ? ` · prices: ${scraped.prices.slice(0, 4).join(", ")}`
        : ""}
    </p>
  );
}

/**
 * One research result: title as a real link (when the source has one), the
 * summary text next to it, source + date meta, and optional extras (scraped
 * prices, stance, score). Used by Trends/Voice discovery rows and the
 * Competitors candidate evidence.
 */
export function ResultCard({
  title,
  url,
  snippet,
  meta,
  scraped,
  footer,
}: {
  title: string;
  url?: string | null;
  snippet?: string | null;
  meta?: ReactNode;
  scraped?: Parameters<typeof ScrapedBlock>[0]["scraped"];
  footer?: ReactNode;
}) {
  return (
    <article className="rounded-lg border border-navy-700/80 bg-navy-850/60 px-3 py-3 transition hover:border-navy-600">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <h3 className="max-w-xl text-sm font-medium leading-snug text-ink-100">
          {title}
        </h3>
        {url !== undefined && url !== null ? <SourceLink href={url} /> : null}
      </div>
      {snippet !== undefined && snippet !== null && snippet !== "" ? (
        <p className="mt-1.5 text-xs leading-relaxed text-ink-300">{snippet}</p>
      ) : null}
      {scraped !== undefined ? <ScrapedBlock scraped={scraped} /> : null}
      {meta !== undefined || footer !== undefined ? (
        <div className="mt-2 flex flex-wrap items-center gap-2 text-[11px] text-ink-400">
          {meta}
          {footer}
        </div>
      ) : null}
    </article>
  );
}

/** A tiny loading shimmer row (no spinner images, pure CSS). */
export function LoadingRows({ count = 3 }: { count?: number }) {
  return (
    <div className="flex flex-col gap-2" role="status" aria-label="Loading">
      {Array.from({ length: count }, (_, index) => (
        <div
          key={index}
          className="h-14 animate-pulse rounded-lg border border-navy-700/60 bg-navy-850/50"
        />
      ))}
    </div>
  );
}

/** Compact metric used by the research workspaces. Values must come from saved data. */
export function ResearchMetric({
  label,
  value,
  detail,
}: {
  label: string;
  value: string | number;
  detail?: string;
}) {
  return (
    <div className="min-w-0 rounded-xl border border-navy-700 bg-navy-900/70 px-4 py-3 transition duration-300 hover:-translate-y-0.5 hover:border-gold-500/30 hover:shadow-glow motion-reduce:transform-none motion-reduce:transition-none">
      <p className="text-[10px] font-semibold uppercase tracking-[0.14em] text-ink-500">{label}</p>
      <p className="mt-1 text-2xl font-semibold tabular-nums text-ink-100">{value}</p>
      {detail ? <p className="mt-1 text-[11px] leading-relaxed text-ink-400">{detail}</p> : null}
    </div>
  );
}

/** Structured report surface for evidence-backed, data-derived page briefs. */
export function IntelligenceBrief({
  eyebrow = "MARKETPULSE INTELLIGENCE BRIEF",
  title,
  summary,
  sections,
  caveat,
}: {
  eyebrow?: string;
  title: string;
  summary: string;
  sections: Array<{ title: string; body: ReactNode }>;
  caveat: string;
}) {
  return (
    <section className="overflow-hidden rounded-xl border border-gold-500/20 bg-gradient-to-br from-navy-900 via-navy-900 to-navy-850" aria-label={title}>
      <div className="border-b border-navy-700/80 px-5 py-4">
        <p className="text-[10px] font-semibold tracking-[0.18em] text-gold-300">{eyebrow}</p>
        <h2 className="mt-1 text-base font-semibold text-ink-100">{title}</h2>
        <p className="mt-2 max-w-5xl text-sm leading-relaxed text-ink-200">{summary}</p>
      </div>
      <div className="grid gap-0 divide-y divide-navy-700/70 md:grid-cols-3 md:divide-x md:divide-y-0">
        {sections.map((section) => (
          <div key={section.title} className="px-5 py-4">
            <h3 className="text-[11px] font-semibold uppercase tracking-[0.12em] text-ink-300">{section.title}</h3>
            <div className="mt-2 text-xs leading-relaxed text-ink-200">{section.body}</div>
          </div>
        ))}
      </div>
      <p className="border-t border-navy-700/80 bg-navy-950/40 px-5 py-3 text-[11px] leading-relaxed text-amber-200/90">Evidence note: {caveat}</p>
    </section>
  );
}
