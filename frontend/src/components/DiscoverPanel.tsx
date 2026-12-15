/**
 * DiscoverPanel (v8.2) — the real search behind Trends and Customer Voice.
 *
 * Until now those pages could only show what a human pasted in: the ingestion
 * seams existed but shipped with NO connector. This panel searches the FREE,
 * keyless provider chains (env-driven, swappable — see
 * `marketpulse/infrastructure/discovery/`) and shows the payloads as previews
 * with honest provenance ("Source: google_news", degraded reasons when every
 * provider failed). Saving is deliberate: the owner posts the previews through
 * the same owner-only ingest endpoints as manual entry.
 */

import { useState } from "react";

import {
  feedbackApi,
  trendsApi,
  type DiscoverFeedbackResponse,
  type DiscoverTrendsResponse,
} from "../lib/api";
import { explainError } from "../lib/explain";

export interface DiscoverProvenanceView {
  served_by: string | null;
  attempted: string[];
  notes: string[];
  degraded: boolean;
  note: string | null;
}

interface DiscoverPanelProps {
  kind: "trends" | "feedback";
  placeholder: string;
  onDiscovered: () => void;
  /** Renders one discovered row (payload preview) — page-specific columns. */
  renderRow: (payload: Record<string, unknown>, index: number) => React.ReactNode;
  /** Saves the previews through the page's existing ingest call. */
  saveAll: (payloads: Record<string, unknown>[]) => Promise<void>;
  canSave: boolean;
  discoverScope?: string | undefined;
  saving?: boolean;
}

export function DiscoverPanel({
  kind,
  placeholder,
  onDiscovered,
  renderRow,
  saveAll,
  canSave,
  saving,
  /** v9.8: the page's evidence scope (e.g. Customer Voice's category filter).
   * Sent with the discover request and required before saving: the ingest
   * validator refuses items with neither a product nor a category. */
  discoverScope,
}: DiscoverPanelProps) {
  const [query, setQuery] = useState("");
  const [busy, setBusy] = useState(false);
  const [savingState, setSavingState] = useState(saving === true);
  const [error, setError] = useState<string | null>(null);
  const [provenance, setProvenance] = useState<DiscoverProvenanceView | null>(null);
  const [payloads, setPayloads] = useState<Record<string, unknown>[]>([]);
  const [honesty, setHonesty] = useState<string | null>(null);
  const [hasSearched, setHasSearched] = useState(false);
  const [submittedQuery, setSubmittedQuery] = useState("");
  // v10.2: honest confirmation that the reviewed previews really reached the
  // workspace (the owner reported "searched but nothing saved" — the old panel
  // silently cleared its previews after saving, leaving no visible trace).
  const [savedCount, setSavedCount] = useState<number | null>(null);
  // Customer Voice's save needs a category scope; Trends saves unscoped.
  const scopeRequired = kind !== "trends";
  const scopeMissing = scopeRequired && !discoverScope;
  // v9: saved searches (client-side, per kind) — re-run a tracked topic with
  // one click, the way commercial monitoring tools pin their tracked queries.
  const SAVED_KEY = `marketpulse-saved-searches-${kind}`;
  const [saved, setSaved] = useState<string[]>(() => {
    try {
      const raw = window.localStorage.getItem(SAVED_KEY);
      const parsed: unknown = raw === null ? [] : JSON.parse(raw);
      return Array.isArray(parsed) ? parsed.filter((item): item is string => typeof item === "string").slice(0, 8) : [];
    } catch {
      return [];
    }
  });

  const persistSaved = (next: string[]): void => {
    setSaved(next);
    try { window.localStorage.setItem(SAVED_KEY, JSON.stringify(next)); } catch { /* private mode */ }
  };

  async function discover(): Promise<void> {
    const trimmed = query.trim();
    if (trimmed.length < 2 || busy) return;
    setBusy(true);
    setError(null);
    setSavedCount(null);
    setSubmittedQuery(trimmed);
    setHasSearched(false);
    try {
      if (kind === "trends") {
        const data: DiscoverTrendsResponse = await trendsApi.discover(trimmed);
        setPayloads(data.payloads as unknown as Record<string, unknown>[]);
        setProvenance(data.provenance);
        setHonesty(typeof data.honesty_label === "string" ? data.honesty_label : null);
      } else {
        const data: DiscoverFeedbackResponse = await feedbackApi.discover(trimmed, undefined, discoverScope);
        setPayloads(data.payloads as unknown as Record<string, unknown>[]);
        setProvenance(data.provenance);
        setHonesty(null);
      }
      setHasSearched(true);
      onDiscovered();
    } catch (err) {
      const explanation = explainError(err);
      setError(explanation.hint === null ? explanation.message : `${explanation.message} — ${explanation.hint}`);
    } finally {
      setBusy(false);
    }
  }

  async function save(): Promise<void> {
    if (payloads.length === 0) return;
    if (scopeRequired && !discoverScope) {
      setError("Choose a category scope first — saved evidence must be associated with a product or a category.");
      return;
    }
    setSavingState(true);
    setError(null);
    try {
      const count = payloads.length;
      await saveAll(payloads);
      setSavedCount(count);
      setPayloads([]);
      setProvenance(null);
      setHasSearched(false);
      onDiscovered(); // refresh the saved-evidence view after ingestion
    } catch (err) {
      setError(err instanceof Error ? err.message : "Saving failed");
    } finally {
      setSavingState(false);
    }
  }

  return (
    <section className="shadow-glow rounded-xl border border-navy-700 bg-navy-900/80">
      <div className="border-b border-navy-700/70 px-4 py-3">
        <div className="flex items-center justify-between gap-3">
          <h3 className="text-sm font-semibold text-ink-100">Start a new investigation</h3>
          <span className="rounded-full border border-sky-700/50 bg-sky-950/40 px-2 py-0.5 text-[10px] font-medium uppercase tracking-wide text-sky-200">External research</span>
        </div>
        <p className="mt-1 text-xs text-ink-400">
          {kind === "trends"
            ? "Weekly news-coverage counts from free, keyless APIs (GDELT / Google News). Coverage volume — not sales data."
            : "Public complaints and discussions from free, keyless APIs (Reddit / DuckDuckGo / Hacker News). Previews only; saving is a deliberate owner action."}
        </p>
      </div>
      <div className="p-4">
      <form
        className="flex gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          void discover();
        }}
      >
        <input
          value={query}
          onChange={(e) => {
            setQuery(e.target.value);
          }}
          placeholder={placeholder}
          className="min-w-0 flex-1 rounded-lg border border-navy-600 bg-navy-800 px-3.5 py-2.5 text-sm text-ink-100 placeholder:text-ink-500"
          aria-label="Discovery query"
        />
        <button
          type="button"
          title="Save this search to re-run it with one click"
          disabled={query.trim().length < 2 || saved.includes(query.trim())}
          onClick={() => { persistSaved([query.trim(), ...saved].slice(0, 8)); }}
          className="rounded-lg border border-navy-600 px-3 py-2.5 text-sm text-gold-300 transition hover:border-gold-500/50 disabled:opacity-40"
          aria-label="Save search"
        >
          ★
        </button>
        <button
          type="submit"
          disabled={busy || query.trim().length < 2}
          className="rounded-lg border border-gold-500/40 bg-gold-500/10 px-4 py-2.5 text-sm font-medium text-gold-300 transition hover:bg-gold-500/20 disabled:opacity-50"
        >
          {busy ? "Searching…" : "Search"}
        </button>
      </form>
      {saved.length > 0 && (
        <div className="mt-2 flex flex-wrap items-center gap-1.5">
          <span className="text-[11px] uppercase tracking-wide text-ink-500">saved:</span>
          {saved.map((item) => (
            <span key={item} className="inline-flex items-center overflow-hidden rounded-full border border-navy-600 bg-navy-800">
              <button
                type="button"
                className="px-2.5 py-1 text-xs text-ink-200 hover:text-ink-100"
                onClick={() => { setQuery(item); }}
                title={`Fill the search box with "${item}"`}
              >
                {item}
              </button>
              <button
                type="button"
                className="border-l border-navy-600 px-2 py-1 text-xs text-ink-500 hover:text-rose-300"
                onClick={() => { persistSaved(saved.filter((entry) => entry !== item)); }}
                aria-label={`Remove saved search ${item}`}
              >
                ×
              </button>
            </span>
          ))}
        </div>
      )}

      {error !== null && <p className="mt-3 text-sm text-red-300">{error}</p>}

      {savedCount !== null && (
        <p
          role="status"
          className="mt-3 rounded-lg border border-emerald-600/60 bg-emerald-600/10 p-3 text-sm text-emerald-200"
        >
          ✓ Saved {savedCount} result{savedCount === 1 ? "" : "s"} to your evidence library —
          they now appear in the stored-evidence list below and survive reloads.
        </p>
      )}

      {provenance !== null && (
        <div className="mt-3 rounded-lg border border-navy-700 bg-navy-850/60 p-3 text-xs text-ink-300">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p>
              {provenance.degraded
                ? `No external source answered. The pages below show your stored data only.`
                : `Source: ${String(provenance.served_by)} (free public API).`}
            </p>
            {honesty !== null && (
              <span className="rounded-full border border-gold-500/40 bg-gold-500/10 px-2 py-0.5 text-[11px] text-gold-300">
                {honesty}
              </span>
            )}
          </div>
          {/* v8.3: the EXACT text each provider searched + per-provider
              outcome, so the owner can see what the system actually did. */}
          <details className="mt-2">
            <summary className="cursor-pointer select-none text-ink-200">
              What was searched ({provenance.attempted.join(", ") || "no providers"})
            </summary>
            <ul className="mt-2 list-disc space-y-1 pl-5">
              {provenance.notes.length > 0
                ? provenance.notes.map((note, index) => (
                    <li key={index} className="break-words">{note}</li>
                  ))
                : <li>no provider attempts were recorded</li>}
            </ul>
          </details>
        </div>
      )}

      {hasSearched && (
        <section className="mt-4 rounded-xl border border-navy-700 bg-navy-950/70 p-3" aria-label="Current investigation results">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <p className="text-[10px] font-semibold uppercase tracking-[0.14em] text-ink-500">Current investigation</p>
              <h4 className="mt-0.5 text-sm font-semibold text-ink-100">{submittedQuery}</h4>
              <p className="mt-0.5 text-xs text-ink-400">{payloads.length} preview result{payloads.length === 1 ? "" : "s"} · not yet saved to your evidence library</p>
            </div>
            <button
              type="button"
              className="rounded-md border border-navy-600 px-3 py-1.5 text-xs text-ink-300 transition hover:border-rose-700 hover:text-rose-200"
              onClick={() => { setPayloads([]); setProvenance(null); setHasSearched(false); setSavedCount(null); }}
            >
              Clear results
            </button>
          </div>
          {payloads.length > 0 ? (
            <>
              <ul className="mt-3 max-h-80 space-y-2 overflow-y-auto pr-1">
                {payloads.map((payload, index) => (
                  <li key={`payload-${String(index)}`} className="relative pr-20">
                    {renderRow(payload, index)}
                    <button
                      type="button"
                      className="absolute right-2 top-2 rounded border border-rose-900/80 px-2 py-1 text-[11px] text-rose-300 hover:bg-rose-950/40"
                      onClick={() => { setPayloads((current) => current.filter((_, rowIndex) => rowIndex !== index)); }}
                      aria-label={`Remove preview result ${String(index + 1)}`}
                    >
                      Dismiss
                    </button>
                  </li>
                ))}
              </ul>
              {canSave && !scopeMissing && (
                <button
                  type="button"
                  onClick={() => void save()}
                  disabled={savingState || payloads.length === 0}
                  className="mt-3 rounded-lg border border-emerald-600/60 bg-emerald-600/20 px-4 py-2 text-sm font-medium text-emerald-200 transition hover:bg-emerald-600/30 disabled:opacity-50"
                >
                  {savingState ? "Saving…" : `Save ${String(payloads.length)} reviewed result${payloads.length === 1 ? "" : "s"}`}
                </button>
              )}
              {canSave && scopeMissing && (
                <p className="mt-3 rounded-lg border border-dashed border-navy-700 px-4 py-2.5 text-xs text-ink-400">
                  Saving is scoped: pick a category above first (Customer Voice stores evidence per
                  category), then save the previews you reviewed.
                </p>
              )}
            </>
          ) : (
            <p className="mt-3 rounded-lg border border-dashed border-navy-700 px-4 py-6 text-center text-sm text-ink-400">
              No matching public results were returned for this query. Try a narrower product, feature, brand, or customer-problem phrase. An empty search is not proof that the signal does not exist.
            </p>
          )}
        </section>
      )}
      </div>
    </section>
  );
}
