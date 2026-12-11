import { useMutation, useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { Pill } from "./research";
import { insightsApi, type InsightsCapabilities, type PageSummary } from "../lib/api";

/**
 * AISummaryCard — the v9.5 page-level AI summary.
 *
 * Every page mounts one under its header with its OWN loaded data as the
 * payload; the card renders the LLM (or honestly-labeled deterministic)
 * summary of exactly what the page shows. Mode honesty: the pill says which
 * writer produced the text. Refresh re-requests (cache is server-side);
 * collapse keeps long summaries tidy. Accessible: aria-live on the summary
 * text, aria-expanded on the toggle, keyboard-focusable refresh.
 *
 * v9.7: the payload may be a row ARRAY (what most pages actually load), an
 * object, or null while loading. It is normalized to the object shape the
 * API expects — the v9.6 card shipped arrays straight into a backend that
 * only accepted objects, so EVERY page's summary died with a 422 (the
 * "AI summary completely not working" live report).
 */
function normalizePayload(raw: unknown): Record<string, unknown> {
  if (raw === null || raw === undefined) return {};
  if (Array.isArray(raw)) return { items: raw };
  if (typeof raw === "object") return raw as Record<string, unknown>;
  return { value: raw };
}

export function AISummaryCard({
  page,
  title,
  payload,
  disabled = false,
}: {
  page: string;
  title: string;
  // The page's own data (a typed row array, a single object, or null while
  // loading). The card serializes whatever it receives; the server bounds it.
  payload: unknown;
  disabled?: boolean;
}) {
  const [collapsed, setCollapsed] = useState(false);
  // The mode pill is decorative: a capabilities failure must NEVER take the
  // page down (degraded = assume deterministic until told otherwise).
  const capabilities = useQuery<InsightsCapabilities>({
    queryKey: ["insights-capabilities"],
    queryFn: insightsApi.capabilities,
    staleTime: 5 * 60 * 1000,
    retry: false,
    throwOnError: false,
  });
  const summary = useMutation({
    mutationFn: async (): Promise<PageSummary> =>
      insightsApi.summary({
        page,
        title,
        payload: normalizePayload(payload),
      }),
  });

  // Ask for a summary once the page has data (payload flips from null).
  const requestedRef = useRef(false);
  useEffect(() => {
    if (disabled || payload === null || requestedRef.current) return;
    requestedRef.current = true;
    summary.mutate();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [disabled, payload]);

  const mode: string = summary.data?.mode ?? capabilities.data?.mode ?? "deterministic";
  const isLLM = mode === "llm";

  return (
    <section
      aria-label={`AI summary — ${title}`}
      className="rounded-xl border border-gold-500/25 bg-gradient-to-br from-navy-900/90 to-navy-850 p-4 shadow-glow"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <span aria-hidden className="text-base">✦</span>
          <h2 className="text-sm font-semibold tracking-wide text-gold-300 uppercase">AI summary</h2>
          <Pill tone={isLLM ? "ok" : "warn"}>{isLLM ? "LLM" : "Deterministic"}</Pill>
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => {
              summary.mutate();
            }}
            disabled={summary.isPending || disabled}
            className="rounded-md border border-navy-600 px-2.5 py-1 text-xs text-ink-200 hover:bg-navy-800 disabled:opacity-50"
            aria-label="Refresh the AI summary"
          >
            {summary.isPending ? "Summarizing…" : "Refresh"}
          </button>
          <button
            type="button"
            onClick={() => {
              setCollapsed((value) => !value);
            }}
            aria-expanded={!collapsed}
            className="rounded-md border border-navy-600 px-2.5 py-1 text-xs text-ink-200 hover:bg-navy-800"
          >
            {collapsed ? "Show" : "Hide"}
          </button>
        </div>
      </div>
      {!collapsed && (
        <div className="mt-3" aria-live="polite">
          {summary.isPending && <p className="text-sm text-ink-400">Analyzing this page…</p>}
          {summary.isError && (
            <p className="text-sm text-ink-400" role="status">
              The summary is unavailable right now — the page data below is unaffected.
            </p>
          )}
          {summary.data && (
            <>
              <p className="whitespace-pre-line text-sm leading-relaxed text-ink-50">
                {summary.data.summary}
              </p>
              {(summary.data.highlights ?? []).length > 0 && (
                <ul className="mt-2 space-y-1">
                  {(summary.data.highlights ?? []).map((highlight) => (
                    <li key={highlight} className="flex gap-2 text-sm text-ink-200">
                      <span aria-hidden className="text-gold-400">•</span>
                      <span>{highlight}</span>
                    </li>
                  ))}
                </ul>
              )}
              {(summary.data.evidence_notes ?? []).length > 0 && (
                <p className="mt-2 border-t border-navy-700 pt-2 text-xs text-ink-400">
                  {(summary.data.evidence_notes ?? []).join(" · ")}
                </p>
              )}
            </>
          )}
        </div>
      )}
    </section>
  );
}
