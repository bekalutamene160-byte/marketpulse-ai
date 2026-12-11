/**
 * Customer Voice page (Phase 10, blueprint §10.3 + §13.6): the DERIVED themes
 * (inference — stance, sample size, method, small-sample badges) visibly
 * SEPARATE from the OBSERVED evidence (the underlying items), with the §14
 * privacy controls honored (text only where the source permits reuse). The
 * page states its limitations: reviews are public signals, not surveys.
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import {
  catalogueApi,
  feedbackApi,
  type FeedbackItemRow,
  type ThemeRow,
} from "../../lib/api";
import { messageOf } from "../../lib/format";
import { DiscoverPanel } from "../../components/DiscoverPanel";
import { IntelligenceBrief, PageIntro, Pill, ResearchMetric, ResultCard, SourceLink } from "../../components/research";
import { AISummaryCard } from "../../components/AISummaryCard";
import { downloadCsv, downloadText } from "../../lib/csv";
import { jsonbString } from "../../lib/jsonb";
import { ChartCard, DistributionBarChart, StatCard } from "../../components/ui/Wow";

const STANCE_CLASS: Record<string, string> = {
  positive: "bg-emerald-900/40 text-emerald-200",
  negative: "bg-rose-900/40 text-rose-200",
  mixed: "bg-amber-900/40 text-amber-200",
  neutral: "bg-navy-800 text-ink-200",
};

function ThemeCard({ theme, items }: { theme: ThemeRow; items: FeedbackItemRow[] }) {
  const evidence = items.filter((item) => theme.evidence_item_ids.includes(item.id));
  return (
    <li className="rounded-md border border-navy-700 bg-navy-900/40 p-3">
      <div className="flex flex-col gap-1 md:flex-row md:items-baseline md:justify-between">
        <div className="min-w-0">
          <p className="text-sm font-medium text-ink-100">{theme.theme}</p>
          <p className="text-xs text-ink-300">
            {String(theme.sample_size)} item(s) · method {theme.method} v
            {String(theme.extractor_version)} · confidence {theme.confidence}
          </p>
        </div>
        <div className="flex items-center gap-2">
          <span
            className={`rounded px-2 py-0.5 text-[11px] uppercase tracking-wide ${
              STANCE_CLASS[theme.stance] ?? "bg-navy-800 text-ink-200"
            }`}
          >
            {theme.stance}
          </span>
          {theme.is_small_sample ? (
            <span className="rounded bg-amber-900/40 px-1.5 py-0.5 text-[11px] text-amber-200">
              small sample
            </span>
          ) : null}
        </div>
      </div>
      <p className="mt-1 text-[11px] italic text-ink-300">{theme.limitations}</p>
      {evidence.some((item) => item.text_included && item.text) ? (
        <div className="mt-3 rounded-lg border border-navy-700/70 bg-navy-950/40 p-3">
          <p className="text-[10px] font-semibold uppercase tracking-[0.12em] text-ink-400">Supporting customer excerpts</p>
          <ul className="mt-2 flex flex-col gap-2">
            {evidence.filter((item) => item.text_included && item.text).slice(0, 3).map((item) => (
              <li key={item.id} className="border-l-2 border-gold-500/40 pl-3 text-xs leading-relaxed text-ink-200">
                “{item.text}” <span className="text-ink-500">— {item.source_name}, {item.published_at}</span>
              </li>
            ))}
          </ul>
        </div>
      ) : (
        <p className="mt-2 text-xs text-ink-400">Source text is not available for reuse in this workspace; the theme is shown with its permitted evidence references only.</p>
      )}
      <div className="mt-2 flex flex-wrap gap-2">
        {evidence.filter((item) => item.source_url).map((item) => (
          <SourceLink key={item.id} href={item.source_url}>open {item.source_name}</SourceLink>
        ))}
        {evidence.every((item) => !item.source_url) ? <span className="text-[10px] text-ink-500">No original URLs retained for linked evidence</span> : null}
      </div>
    </li>
  );
}

function ItemRow({
  item,
  onRemove,
}: {
  item: FeedbackItemRow;
  onRemove: (id: string) => void;
}) {
  return (
    <li className="rounded-md border border-navy-700 bg-navy-900/40 p-3">
      <div className="flex items-start justify-between gap-2">
        <p className="text-xs text-ink-300">
          {item.source_name} · published {item.published_at}
          {item.reuse_permitted ? "" : " · text not shown (source does not permit reuse)"}
        </p>
        <button
          type="button"
          className="shrink-0 rounded border border-rose-900 px-2 py-0.5 text-[11px] text-rose-300 hover:bg-navy-800"
          onClick={() => { onRemove(item.id); }}
          aria-label={`Delete feedback item from ${item.source_name}`}
        >
          Delete
        </button>
      </div>
      {item.text_included && item.text !== null ? (
        <p className="mt-1 text-sm text-ink-200">“{item.text}”</p>
      ) : null}
      <div className="mt-2 flex flex-wrap items-center gap-2">
        {item.source_url ? <SourceLink href={item.source_url}>open original feedback</SourceLink> : <span className="text-[11px] text-ink-500">Original source URL not recorded</span>}
        <span className="text-[11px] text-ink-400">Permission: {item.permission_basis}</span>
      </div>
    </li>
  );
}

export function CustomerVoicePage() {
  const queryClient = useQueryClient();
  // v9.7.3: the category scope is a REAL select over the workspace's own
  // categories (plus an all-categories view) instead of a free-text slug
  // hardcoded to "laptops" on every fresh visit.
  const [categorySlug, setCategorySlug] = useState("");
  const [actionError, setActionError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [newItem, setNewItem] = useState("");
  const [newSourceUrl, setNewSourceUrl] = useState("");

  const categories = useQuery({ queryKey: ["categories"], queryFn: () => catalogueApi.categories() });

  const themes = useQuery({
    queryKey: ["feedback-themes", categorySlug],
    queryFn: () => feedbackApi.themes({ category_slug: categorySlug }),
  });
  const items = useQuery({
    queryKey: ["feedback-items", categorySlug],
    queryFn: () => feedbackApi.items({ category_slug: categorySlug }),
  });
  const themeRows = themes.data ?? [];
  const feedbackRows = items.data ?? [];
  const sourceCount = new Set(feedbackRows.map((item) => item.source_name)).size;
  const strongestTheme = [...themeRows].sort((a, b) => b.sample_size - a.sample_size)[0];
  const negativeThemes = themeRows.filter((theme) => theme.stance === "negative");
  const feedbackDateRange = feedbackRows.length > 0
    ? (() => { const dates = feedbackRows.map((item) => item.published_at).sort(); return `${dates[0] ?? "not recorded"} to ${dates.at(-1) ?? "not recorded"}`; })()
    : "no publication dates recorded";
  const voiceReport = [
    "# MarketPulse Customer Voice Report",
    `Generated: ${new Date().toISOString()}`,
    `Category: ${categorySlug}`,
    `Evidence items: ${String(feedbackRows.length)}`,
    `Sources: ${String(sourceCount)}`,
    `Publication date range: ${feedbackDateRange}`,
    "",
    "## Executive assessment",
    feedbackRows.length === 0 ? "No saved feedback evidence is available for this category." : `${String(themeRows.length)} derived theme(s) were generated from ${String(feedbackRows.length)} saved item(s). The evidence is self-selected public feedback and is not a representative survey.`,
    "",
    "## Derived themes",
    ...themeRows.map((theme) => `- **${theme.theme}** — stance: ${theme.stance}; linked evidence items: ${String(theme.sample_size)}; confidence: ${theme.confidence}; method: ${theme.method} v${String(theme.extractor_version)}; limitations: ${theme.limitations}`),
    "",
    "## Source evidence",
    ...feedbackRows.map((item) => `- ${item.published_at} · ${item.source_name} · ${item.text_included ? item.text ?? "text not available" : "text not permitted for reuse"} · ${item.source_url ?? "source URL not recorded"}`),
    "",
    "## Interpretation and limitations",
    "Theme labels and stance are derived interpretations. Sample size counts linked evidence items, not unique buyers. Public online feedback is self-selected and may not represent local customers or the broader market.",
  ].join("\n");

  const removeItem = useMutation({
    mutationFn: (id: string) => feedbackApi.remove(id),
    onSuccess: () => {
      setActionError(null);
      void queryClient.invalidateQueries({ queryKey: ["feedback-items", categorySlug] });
      void queryClient.invalidateQueries({ queryKey: ["feedback-themes", categorySlug] });
    },
    onError: (error) => { setActionError(messageOf(error)); },
  });

  const regen = useMutation({
    mutationFn: () => feedbackApi.regenerateThemes(categorySlug),
    onSuccess: (outcome) => {
      setActionError(null);
      setNotice(
        `Re-derived ${String(outcome.themes)} theme(s) from ${String(outcome.items_considered)} item(s).`,
      );
      void queryClient.invalidateQueries({ queryKey: ["feedback-themes"] });
    },
    onError: (error) => {
      setNotice(null);
      setActionError(messageOf(error));
    },
  });

  const ingest = useMutation({
    mutationFn: () => {
      // exactOptionalPropertyTypes: "all categories" omits the slug rather
      // than sending an empty string.
      const item: Parameters<typeof feedbackApi.ingest>[0][number] = {
        source_name: "Manual entry",
        source_url: newSourceUrl.trim() || null,
        external_ref: `manual-${String(Date.now())}`,
        published_at: new Date().toISOString().slice(0, 10),
        text: newItem,
        permission_basis: "Owner-entered excerpt from a permitted public source.",
        reuse_permitted: true,
      };
      if (categorySlug !== "") item.category_slug = categorySlug;
      return feedbackApi.ingest([item]);
    },
    onSuccess: (outcome) => {
      setActionError(null);
      if (outcome.created > 0) {
        setNewItem("");
        setNewSourceUrl("");
      }
      setNotice(
        `Saved ${String(outcome.created)} item(s); ${String(outcome.duplicates)} duplicate(s); ${String(outcome.rejected)} rejected.`,
      );
      void queryClient.invalidateQueries({ queryKey: ["feedback-items"] });
      void queryClient.invalidateQueries({ queryKey: ["feedback-themes"] });
    },
    onError: (error) => { setActionError(messageOf(error)); },
  });

  const inputClass = "rounded-md border border-navy-600 bg-navy-800 px-3 py-2 text-sm text-ink-100";
  const buttonClass =
    "rounded-md border border-navy-600 px-3 py-1.5 text-sm text-ink-100 hover:bg-navy-800 disabled:opacity-50";

  return (
    <div className="flex flex-col gap-6">
      <PageIntro
        title="Customer voice"
        subtitle="Understand recurring complaints, requested features, satisfaction patterns, and price sensitivity from permitted public feedback."
        note="Public reviews and discussions are directional signals, not representative surveys. Derived themes are interpretations and must remain traceable to their underlying evidence."
      />
      <AISummaryCard page="customer-voice" title="Customer voice" payload={themes.data ?? null} />

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <StatCard label="Evidence items" value={feedbackRows.length} tone="gold" sub="complaints and feedback stored locally" />
        <StatCard label="Derived themes" value={themeRows.length} tone="info" sub={strongestTheme ? `strongest: ${strongestTheme.theme}` : "regenerate after ingesting"} />
        <StatCard label="Negative themes" value={negativeThemes.length} tone={negativeThemes.length > 0 ? "warn" : "ok"} sub="stance classified as negative" />
        <StatCard label="Public sources" value={sourceCount} tone="ok" sub="distinct origins behind the evidence" />
      </div>

      <details open className="sticky top-2 z-30 rounded-xl border border-gold-500/20 bg-navy-950/95 p-4 shadow-glow backdrop-blur-xl">
        <summary className="cursor-pointer text-sm font-semibold text-ink-100">Discover public customer discussions <span className="ml-2 text-xs font-normal text-ink-400">Search, review, and selectively save evidence</span></summary>
        <div className="mt-4">
      <DiscoverPanel
        kind="feedback"
        placeholder="complaint topic to search public forums (e.g. laptop overheating)"
        discoverScope={categorySlug === "" ? undefined : categorySlug}
        onDiscovered={() => {
          void queryClient.invalidateQueries({ queryKey: ["feedback-items", categorySlug] });
          void queryClient.invalidateQueries({ queryKey: ["feedback-themes", categorySlug] });
        }}
        renderRow={(payload) => {
          const sourceUrl =
            typeof payload["source_url"] === "string" && payload["source_url"] !== ""
              ? payload["source_url"]
              : null;
          return (
            <ResultCard
              title={jsonbString(payload["source_name"], "public source")}
              url={sourceUrl}
              snippet={jsonbString(payload["text"], "").slice(0, 240)}
              meta={
                <>
                  <Pill tone="neutral">{jsonbString(payload["published_at"], "").slice(0, 10)}</Pill>
                  <span>open the source to check context before saving</span>
                </>
              }
            />
          );
        }}
        saveAll={async (payloads) => {
          // v9.8: the scope is stamped server-side on discover too; stamping
          // here as well keeps the save correct even for re-run searches
          // whose payloads predate the scope field.
          if (categorySlug === "") {
            throw new Error("Choose a category scope first — saved evidence must be associated with a product or a category.");
          }
          const scoped = payloads.map((payload) => ({ ...payload, category_slug: categorySlug }));
          await feedbackApi.ingest(scoped as unknown as Parameters<typeof feedbackApi.ingest>[0]);
        }}
        canSave
      />
        </div>
      </details>

      {actionError !== null ? (
        <p role="alert" className="rounded-md border border-rose-700 bg-rose-900/40 p-3 text-sm text-rose-200">
          {actionError}
        </p>
      ) : null}
      {notice !== null ? (
        <p role="status" className="rounded-md border border-navy-600 bg-navy-800/60 p-3 text-sm text-ink-200">
          {notice}
        </p>
      ) : null}
      {themes.isError || items.isError ? (
        <p role="alert" className="rounded-md border border-rose-700 bg-rose-900/40 p-3 text-sm text-rose-200">
          {themes.isError ? `Theme data could not be loaded: ${messageOf(themes.error)} ` : ""}
          {items.isError ? `Feedback evidence could not be loaded: ${messageOf(items.error)}` : ""}
        </p>
      ) : null}

      <div className="flex flex-wrap items-end justify-between gap-3 rounded-xl border border-navy-700 bg-navy-900/70 p-4">
        <div>
          <p className="text-[10px] font-semibold uppercase tracking-[0.14em] text-ink-500">Research scope</p>
          <h2 className="mt-1 text-sm font-semibold text-ink-100">Customer feedback analysis</h2>
          <p className="mt-1 text-xs text-ink-400">Filter the evidence and derived themes by product category.</p>
        </div>
        <label className="flex min-w-[220px] flex-col gap-1 text-xs text-ink-300">
          Category scope
          <select
            className={inputClass}
            value={categorySlug}
            onChange={(event) => { setCategorySlug(event.target.value); }}
            aria-label="Category scope"
          >
            <option value="">All categories</option>
            {(categories.data ?? []).map((category) => (
              <option key={category.id} value={category.slug}>{category.display_name}</option>
            ))}
          </select>
        </label>
      </div>

      <div className="grid grid-cols-2 gap-3 xl:grid-cols-4">
        <ResearchMetric label="Feedback items" value={items.isLoading ? "—" : feedbackRows.length} detail="Saved public evidence" />
        <ResearchMetric label="Derived themes" value={themes.isLoading ? "—" : themeRows.length} detail="Patterns extracted from evidence" />
        <ResearchMetric label="Source coverage" value={items.isLoading ? "—" : sourceCount} detail="Distinct source names" />
        <ResearchMetric label="Negative themes" value={themes.isLoading ? "—" : negativeThemes.length} detail="Derived themes, not population sentiment" />
      </div>

      {themeRows.length > 0 ? (
        <ChartCard
          title="Most frequently represented customer themes"
          subtitle="Counts are linked public evidence items, not unique customers or population prevalence."
          height={230}
        >
          <DistributionBarChart
            data={[...themeRows]
              .sort((a, b) => b.sample_size - a.sample_size)
              .slice(0, 7)
              .map((theme) => ({ label: theme.theme.length > 18 ? `${theme.theme.slice(0, 17)}…` : theme.theme, value: theme.sample_size }))}
            valueLabel="evidence items"
          />
        </ChartCard>
      ) : null}

      <div className="flex justify-end">
        <button type="button" className={buttonClass} disabled={items.isLoading || themes.isLoading || items.isError || themes.isError || feedbackRows.length === 0} onClick={() => { downloadText(`marketpulse-customer-voice-${new Date().toISOString().slice(0, 10)}.md`, voiceReport); }}>Download full evidence report</button>
      </div>
      <IntelligenceBrief
        eyebrow="CUSTOMER VOICE REPORT"
        title={`Customer signal brief · ${categorySlug}`}
        summary={items.isLoading || themes.isLoading
          ? "Loading saved customer feedback and derived themes for this category."
          : items.isError || themes.isError
            ? "Customer Voice data could not be fully loaded. Retry the API request before interpreting the feedback patterns."
            : feedbackRows.length === 0
              ? "No customer feedback has been saved for this category yet. Search permitted public discussions or add reviewed excerpts, then derive themes to build an evidence-backed customer voice report."
              : `The workspace contains ${String(feedbackRows.length)} saved feedback item(s) from ${String(sourceCount)} distinct source(s), dated ${feedbackDateRange}. ${String(themeRows.length)} theme(s) have been derived for ${categorySlug}. These are self-selected public signals, not a representative customer survey.`}
        sections={[
          { title: "Most repeated theme", body: themes.isLoading
            ? "Loading derived themes."
            : themes.isError
              ? "Theme data could not be loaded."
              : strongestTheme
                ? `${strongestTheme.theme} · ${strongestTheme.stance} stance · n=${String(strongestTheme.sample_size)}. Confidence: ${strongestTheme.confidence}.`
                : "No themes have been derived. Run the theme analysis after saving feedback items." },
          { title: "Customer friction", body: themes.isLoading
            ? "Loading customer-friction themes."
            : themes.isError
              ? "Customer-friction patterns cannot be assessed until theme data loads."
              : negativeThemes.length > 0
                ? negativeThemes.slice(0, 3).map((theme) => `${theme.theme} (n=${String(theme.sample_size)})`).join("; ")
                : "No negative theme has been derived from the current evidence. This does not mean customers have no complaints." },
          { title: "Recommended next step", body: items.isLoading || themes.isLoading
            ? "Loading evidence before suggesting the next validation step."
            : feedbackRows.length > 0
              ? "Check the supporting excerpts and original discussions, compare recurring issues across independent sources, and validate whether they apply to your target local market before changing assortment or messaging."
              : "Collect a balanced set of positive, negative, and neutral feedback from more than one permitted source before drawing conclusions." },
        ]}
        caveat="Theme labels and stance are derived interpretations. Sample size is the number of linked evidence items, not the number of unique buyers. Small samples, self-selection, geography gaps, and source bias can materially distort the picture."
      />

      {/* FR-053: the INFERRED themes section */}
      <section className="rounded-lg border border-navy-700 bg-navy-900 p-4" aria-label="Derived themes">
        <div className="flex items-center justify-between gap-2">
          <h2 className="text-sm font-semibold text-ink-100">Themes (derived)</h2>
          <button
            type="button"
            className={buttonClass}
            onClick={() => { regen.mutate(); }}
            disabled={regen.isPending}
          >
            Re-derive themes
          </button>
        </div>
        {themes.isLoading ? (
          <p className="mt-3 text-sm text-ink-300">Loading derived themes…</p>
        ) : themes.isError ? (
          <p className="mt-3 text-sm text-rose-300">Theme results are unavailable until the API request succeeds.</p>
        ) : (
          <ul className="mt-3 flex flex-col gap-3">
            {(themes.data ?? []).map((theme) => (
              <ThemeCard key={theme.id} theme={theme} items={items.data ?? []} />
            ))}
            {(themes.data ?? []).length === 0 ? (
              <li className="text-sm text-ink-300">
                No themes yet — ingest items, then re-derive.
              </li>
            ) : null}
          </ul>
        )}
      </section>

      {/* FR-053: the OBSERVED evidence section */}
      <details className="rounded-xl border border-navy-700 bg-navy-900/50 p-4" aria-label="Observed evidence">
        <summary className="cursor-pointer text-sm font-semibold text-ink-100">Evidence library <span className="ml-2 text-xs font-normal text-ink-400">Inspect, export, or remove source records</span></summary>
        <div className="mt-4">
      <section className="rounded-lg border border-navy-700 bg-navy-900 p-4" aria-label="Observed evidence">
        <div className="flex items-center justify-between gap-2">
          <h2 className="text-sm font-semibold text-ink-100">Evidence (observed)</h2>
          <button
            type="button"
            className="rounded-md border border-navy-600 px-3 py-1.5 text-sm text-ink-100 hover:bg-navy-800 disabled:opacity-50"
            disabled={(items.data ?? []).length === 0}
            onClick={() => {
              downloadCsv(
                `marketpulse-voice-${new Date().toISOString().slice(0, 10)}.csv`,
                ["published_at", "source_name", "source_url", "category_slug", "text"],
                (items.data ?? []).map((item) => [
                  item.published_at, item.source_name, item.source_url, item.category_slug, item.text,
                ]),
              );
            }}
          >
            Export CSV
          </button>
        </div>
        {items.isLoading ? (
          <p className="mt-3 text-sm text-ink-300">Loading saved feedback evidence…</p>
        ) : items.isError ? (
          <p className="mt-3 text-sm text-rose-300">Evidence records are unavailable until the API request succeeds.</p>
        ) : (
          <ul className="mt-3 flex flex-col gap-3">
            {(items.data ?? []).map((item) => (
              <ItemRow key={item.id} item={item} onRemove={(id) => { removeItem.mutate(id); }} />
            ))}
            {(items.data ?? []).length === 0 ? (
              <li className="text-sm text-ink-300">No items yet for this category.</li>
            ) : null}
          </ul>
        )}
      </section>
        </div>
      </details>



      <details className="rounded-xl border border-navy-700 bg-navy-900/50 p-4" aria-label="Manual feedback entry">
        <summary className="cursor-pointer text-sm font-semibold text-ink-100">Add a reviewed feedback excerpt</summary>
        <div className="mt-4">
      <section className="rounded-lg border border-navy-700 bg-navy-900 p-4" aria-label="Add a feedback item">
        <h2 className="text-sm font-semibold text-ink-100">Add an item</h2>
        <p className="mt-1 text-xs text-ink-300">
          Text is sanitized before storage (emails, phones, and URLs are stripped).
          Keep the original page URL in its separate field so the evidence remains traceable.
        </p>
        <div className="mt-3 grid gap-3 md:grid-cols-[minmax(0,1fr)_minmax(220px,0.8fr)_auto]">
          <label className="flex flex-col gap-1 text-xs text-ink-300">
            Feedback excerpt
            <textarea
              className={inputClass}
              rows={2}
              value={newItem}
              onChange={(event) => { setNewItem(event.target.value); }}
              placeholder="e.g. battery drains fast but the screen is great"
              aria-label="Feedback text"
            />
          </label>
          <label className="flex flex-col gap-1 text-xs text-ink-300">
            Original source URL (required)
            <input
              className={inputClass}
              type="url"
              value={newSourceUrl}
              onChange={(event) => { setNewSourceUrl(event.target.value); }}
              placeholder="https://original-source.example/review (required)"
              aria-label="Original feedback source URL"
            />
          </label>
          <button
            type="button"
            className={buttonClass}
            disabled={!newItem.trim() || !/^https?:\/\//i.test(newSourceUrl.trim()) || ingest.isPending}
            onClick={() => { ingest.mutate(); }}
          >
            Add item
          </button>
        </div>
      </section>
        </div>
      </details>
    </div>
  );
}
