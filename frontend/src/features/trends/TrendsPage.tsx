/**
 * Global Trends page (Phase 10, blueprint §10.4 + §13.6): external trend
 * signals as CLEARLY-LABELLED evidence. Every row shows source, geography,
 * dates, method, and limitations. Search-interest and news-coverage measures
 * remain distinct; the chart only compares like-for-like rows and never
 * treats international coverage as local demand. The ingestion panel is the
 * manual adapter seam.
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Fragment, useState } from "react";

import { ApiError, trendsApi, type TrendRow } from "../../lib/api";
import { downloadCsv, downloadText } from "../../lib/csv";
import { jsonbString } from "../../lib/jsonb";
import { ChartCard, StatCard, TrendAreaChart } from "../../components/ui/Wow";
import { DiscoverPanel } from "../../components/DiscoverPanel";
import { IntelligenceBrief, PageIntro, Pill, ResearchMetric, ResultCard, SourceLink } from "../../components/research";
import { AISummaryCard } from "../../components/AISummaryCard";

function messageOf(error: unknown): string {
  return error instanceof ApiError ? error.message : "Something went wrong.";
}

const MEASURE_LABEL: Record<string, string> = {
  search_interest: "Search interest",
  news_coverage: "News coverage",
};

interface TrendArticleLink {
  title: string;
  url: string;
  published_at?: string;
  snippet?: string | null;
}

function articleLinksFromMetadata(metadata: Record<string, unknown> | null | undefined): TrendArticleLink[] {
  const rawLinks = metadata?.["article_links"];
  if (!Array.isArray(rawLinks)) return [];
  return rawLinks.filter((entry): entry is TrendArticleLink =>
    typeof entry === "object" && entry !== null &&
    typeof (entry as Record<string, unknown>)["url"] === "string" &&
    typeof (entry as Record<string, unknown>)["title"] === "string" &&
    ((entry as Record<string, unknown>)["published_at"] === undefined || typeof (entry as Record<string, unknown>)["published_at"] === "string") &&
    ((entry as Record<string, unknown>)["snippet"] === undefined || (entry as Record<string, unknown>)["snippet"] === null || typeof (entry as Record<string, unknown>)["snippet"] === "string"),
  );
}

function interestPoints(signals: TrendRow[]): Array<{ value: number; label: string }> {
  return [...signals]
    .sort((a, b) => a.period_start.localeCompare(b.period_start))
    .map((s) => ({ value: Number(s.value), label: s.period_start }));
}

function InterestLine({
  points,
  measure,
}: {
  points: Array<{ value: number; label: string }>;
  measure: string;
}) {
  if (points.length === 0) return null;
  const width = 320;
  const height = 96;
  const max = Math.max(...points.map((p) => p.value), 100);
  const step = points.length > 1 ? width / (points.length - 1) : 0;
  const coords = points.map((p, i) => ({
    x: i * step,
    y: height - (p.value / max) * (height - 12) - 6,
  }));
  return (
    <svg
      viewBox={`0 0 ${String(width)} ${String(height)}`}
      className="mt-2 h-24 w-full max-w-md"
      role="img"
      aria-label={`${MEASURE_LABEL[measure] ?? measure} over time — not sales data`}
    >
      <polyline
        points={coords.map((c) => `${c.x.toString()},${c.y.toString()}`).join(" ")}
        fill="none"
        stroke="#7cc0ff"
        strokeWidth="2"
      />
      {coords.map((c, i) => (
        <circle
          key={points[i]?.label ?? i.toString()}
          cx={c.x}
          cy={c.y}
          r="3"
          fill="#7cc0ff"
        />
      ))}
    </svg>
  );
}

function TrendCard({
  signal,
  onRemove,
}: {
  signal: TrendRow;
  onRemove: (id: string) => void;
}) {
  const [expanded, setExpanded] = useState(false);
  return (
    <li className="rounded-md border border-navy-700 bg-navy-900/40 p-3">
      <div className="flex flex-col gap-1 md:flex-row md:items-baseline md:justify-between">
        <div className="min-w-0">
          <button
            type="button"
            className="text-left text-sm font-medium text-ink-100 hover:underline"
            onClick={() => { setExpanded((value) => !value); }}
          >
            {signal.topic}
          </button>
          <p className="text-xs text-ink-300">
            {signal.geography} · {signal.period_start} → {signal.period_end} ·{" "}
            {signal.source_name} · {MEASURE_LABEL[signal.measure] ?? signal.measure} · {signal.unit}
            {/* v9.2: the source link is rendered as a REAL anchor when the row
                carries one (GDELT points link to the week's article list, news
                rows to the resolved publisher URL) — never a dead href. */}
            {signal.source_url ? <span className="ml-2 inline-flex"><SourceLink href={signal.source_url}>open original source</SourceLink></span> : <span className="ml-2 text-ink-500">source URL not supplied</span>}
          </p>
        </div>
        <div className="text-right">
          <p className="text-sm text-ink-100">
            {Number(signal.value).toFixed(1)}{" "}
            <span className="text-xs text-ink-300">
              {MEASURE_LABEL[signal.measure] ?? signal.measure} (
              {signal.unit === "relative_0_100" ? "relative 0–100" : signal.unit})
            </span>
          </p>
          <div className="mt-1 flex items-center justify-end gap-2">
            {signal.is_small_sample ? (
              <span className="rounded bg-amber-900/40 px-1.5 py-0.5 text-[11px] text-amber-200">
                small sample
              </span>
            ) : null}
            <button
              type="button"
              className="rounded border border-rose-900 px-2 py-0.5 text-[11px] text-rose-300 hover:bg-navy-800"
              onClick={() => { onRemove(signal.id); }}
              aria-label={`Delete ${signal.topic} — week of ${signal.period_start}`}
            >
              Delete
            </button>
          </div>
        </div>
      </div>
      <InterestLine points={interestPoints([signal])} measure={signal.measure} />
      {articleLinksFromMetadata(signal.sample_metadata)
        .filter((article) => article.url !== signal.source_url).length > 0 ? (
        <div className="mt-2 flex flex-wrap items-center gap-2" aria-label={`Additional sources for ${signal.topic}`}>
          <span className="text-[11px] font-medium uppercase tracking-wide text-ink-400">More citations</span>
          {articleLinksFromMetadata(signal.sample_metadata)
            .filter((article) => article.url !== signal.source_url)
            .map((article, index) => (
              <SourceLink key={`${article.url}-${String(index)}`} href={article.url}>
                {`Article ${String(index + 2)}`}
              </SourceLink>
            ))}
        </div>
      ) : null}
      {expanded ? (
        <div className="mt-3 rounded-lg border border-navy-700 bg-navy-950/40 p-3">
          <p className="text-[10px] font-semibold uppercase tracking-[0.12em] text-ink-400">Articles represented in this signal</p>
          {articleLinksFromMetadata(signal.sample_metadata).length > 0 ? (
            <ul className="mt-2 flex flex-col gap-2">
              {articleLinksFromMetadata(signal.sample_metadata).map((article) => (
                <li key={article.url} className="flex flex-col gap-1 border-b border-navy-800 pb-2 last:border-0 last:pb-0">
                  <div className="flex flex-col gap-1 sm:flex-row sm:items-start sm:justify-between">
                    <span className="min-w-0 text-xs font-medium leading-relaxed text-ink-200">{article.title}<span className="ml-2 text-[10px] font-normal text-ink-500">{article.published_at ?? "publication date not supplied"}</span></span>
                    <SourceLink href={article.url}>publisher</SourceLink>
                  </div>
                  {article.snippet ? <p className="max-w-4xl text-xs leading-relaxed text-ink-400">{article.snippet}</p> : <p className="text-[11px] text-ink-500">Publisher summary not supplied; open the original source for full context.</p>}
                </li>
              ))}
            </ul>
          ) : <p className="mt-2 text-xs text-ink-400">The source did not return article-level references for this signal.</p>}
        </div>
      ) : null}
      {expanded ? (
        <dl className="mt-2 grid grid-cols-1 gap-1 rounded-md border border-navy-700 bg-navy-900/60 p-3 text-xs text-ink-200 md:grid-cols-[120px_1fr]">
          <dt className="text-ink-300">method</dt>
          <dd>{signal.methodology}</dd>
          <dt className="text-ink-300">limitations</dt>
          <dd>{signal.limitations}</dd>
          {signal.sample_metadata ? (
            <>
              <dt className="text-ink-300">sample</dt>
              <dd>
                {typeof signal.sample_metadata["sample_size"] === "number"
                  ? `${String(signal.sample_metadata["sample_size"])} ${jsonbString(signal.sample_metadata["sample_unit"], "source-defined sample units")}`
                  : JSON.stringify(signal.sample_metadata)}
              </dd>
            </>
          ) : (
            <>
              <dt className="text-ink-300">sample</dt>
              <dd>not published by the source</dd>
            </>
          )}
        </dl>
      ) : null}
    </li>
  );
}

export function TrendsPage() {
  const queryClient = useQueryClient();
  const [topicFilter, setTopicFilter] = useState("");
  const [actionError, setActionError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [topic, setTopic] = useState("");
  const [geography, setGeography] = useState("US");
  const [value, setValue] = useState("");
  const [sourceUrl, setSourceUrl] = useState("");
  const [methodology, setMethodology] = useState("");
  const [limitations, setLimitations] = useState("");

  const trends = useQuery({
    queryKey: ["trends", topicFilter],
    queryFn: () => trendsApi.list(topicFilter ? { topic: topicFilter } : {}),
  });
  const label = useQuery({ queryKey: ["trends-label"], queryFn: () => trendsApi.label() });
  const trendRows = trends.data ?? [];
  const trendTopics = new Set(trendRows.map((row) => row.topic));
  const trendSources = new Set(trendRows.map((row) => row.source_name));
  const latestSignal = [...trendRows].sort((a, b) =>
    `${a.period_end}|${a.collected_at}`.localeCompare(`${b.period_end}|${b.collected_at}`),
  ).at(-1);
  const latestComparable = latestSignal
    ? trendRows.filter((row) => row.id !== latestSignal.id && row.period_end < latestSignal.period_end &&
        row.topic === latestSignal.topic && row.geography === latestSignal.geography &&
        row.source_name === latestSignal.source_name && row.measure === latestSignal.measure &&
        row.unit === latestSignal.unit)
        .sort((a, b) => a.period_end.localeCompare(b.period_end)).at(-1)
    : undefined;
  const movementText = trends.isLoading
    ? "Loading trend observations."
    : trends.isError
      ? "Trend observations could not be loaded; no movement assessment is available."
      : latestSignal && latestComparable
    ? (() => {
        const current = Number(latestSignal.value);
        const previous = Number(latestComparable.value);
        const delta = current - previous;
        const percent = previous === 0 ? null : (delta / previous) * 100;
        return `${latestSignal.topic} ${delta > 0 ? "increased" : delta < 0 ? "decreased" : "was unchanged"} by ${Math.abs(delta).toFixed(1)} ${latestSignal.unit}${percent === null ? "" : ` (${Math.abs(percent).toFixed(1)}%)`} between ${latestComparable.period_end} and ${latestSignal.period_end}.`;
      })()
    : latestSignal
      ? `The latest saved observation is ${latestSignal.topic}: ${Number(latestSignal.value).toFixed(1)} ${latestSignal.unit} for ${latestSignal.geography}, ending ${latestSignal.period_end}. There is no earlier comparable observation in this workspace to calculate movement.`
      : "No trend observations have been saved yet. Run a search and deliberately save reviewed results to build a trend history.";
  const trendReport = [
    "# MarketPulse Global Technology Signal Report",
    `Generated: ${new Date().toISOString()}`,
    `Saved observations: ${String(trendRows.length)}`,
    `Topics: ${[...trendTopics].join(", ") || "None"}`,
    `Sources: ${[...trendSources].join(", ") || "None"}`,
    `Geographies: ${[...new Set(trendRows.map((row) => row.geography))].join(", ") || "None"}`,
    "",
    "## Executive assessment",
    trendRows.length === 0 ? "No saved observations are available." : movementText,
    "",
    "## Saved evidence",
    ...trendRows.flatMap((row) => [
      `- **${row.topic}** — ${row.geography}; ${row.period_start} to ${row.period_end}; ${row.measure}: ${row.value} ${row.unit}; source: ${row.source_name}; URL: ${row.source_url ?? "not recorded"}; methodology: ${row.methodology}; limitations: ${row.limitations}`,
      ...articleLinksFromMetadata(row.sample_metadata).map((article) => `  - ${article.title} (${article.published_at ?? "date not supplied"}) — ${article.snippet ?? "No publisher summary supplied."} — ${article.url}`),
    ]),
    "",
    "## Interpretation and limitations",
    "Global news coverage and relative search interest are different measures. Neither proves local demand, sales, market share, or buyer intent. Movement comparisons are valid only for matching topic, geography, source, measure, and unit.",
  ].join("\n");
  const chartRows = (() => {
    const rows = trends.data ?? [];
    const first = rows[0];
    if (!first) return [];
    // Never plot unlike measures/units/geographies/topics on one axis.
    return rows.filter((row) =>
      row.topic === first.topic && row.geography === first.geography &&
      row.measure === first.measure && row.unit === first.unit &&
      row.source_name === first.source_name && row.methodology === first.methodology,
    );
  })();

  const removeTrend = useMutation({
    mutationFn: (id: string) => trendsApi.remove(id),
    onSuccess: () => {
      setActionError(null);
      void queryClient.invalidateQueries({ queryKey: ["trends"] });
    },
    onError: (error) => { setActionError(messageOf(error)); },
  });

  const ingest = useMutation({
    mutationFn: () =>
      trendsApi.ingest([
        {
          topic,
          geography,
          period_start: new Date(Date.now() - 7 * 86400000).toISOString().slice(0, 10),
          period_end: new Date().toISOString().slice(0, 10),
          source_name: "Manual entry",
          source_url: sourceUrl.trim(),
          measure: "search_interest",
          unit: "relative_0_100",
          value,
          methodology,
          limitations,
        },
      ]),
    onSuccess: (outcome) => {
      setActionError(null);
      setNotice(`Ingested ${String(outcome.created)} signal(s) — ${String(outcome.duplicates)} duplicate(s), ${String(outcome.rejected)} rejected.`);
      void queryClient.invalidateQueries({ queryKey: ["trends"] });
    },
    onError: (error) => {
      setNotice(null);
      setActionError(messageOf(error));
    },
  });

  const inputClass = "rounded-md border border-navy-600 bg-navy-800 px-3 py-2 text-sm text-ink-100";
  const buttonClass =
    "rounded-md border border-navy-600 px-3 py-1.5 text-sm text-ink-100 hover:bg-navy-800 disabled:opacity-50";

  return (
    <div className="flex flex-col gap-6">
      <PageIntro
        title="Global technology trends"
        subtitle="Track international technology signals and industry coverage, with geography, time period, methodology, and source context kept visible."
        note={`${label.data?.label ?? "External technology signals — not sales data"}. Each signal keeps its own measure, unit, geography, methodology and limitations. International coverage is not proof of local demand.`}
      />
      <AISummaryCard page="trends" title="Global trends" payload={trends.data ?? null} />

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <StatCard label="Signals stored" value={trendRows.length} tone="gold" sub="each keeps its own source + methodology" />
        <StatCard label="Distinct topics" value={trendTopics.size} tone="info" sub="your ingested coverage topics" />
        <StatCard label="Sources answering" value={trendSources.size} tone="ok" sub="free public APIs behind each signal" />
        <StatCard
          label="Latest period"
          value={latestSignal?.period_end ?? "—"}
          tone="neutral"
          sub={latestSignal ? `observed ${latestSignal.source_name}` : "no signals yet"}
        />
      </div>

      <details open className="sticky top-2 z-30 group rounded-xl border border-gold-500/20 bg-navy-950/95 p-4 shadow-glow backdrop-blur-xl">
        <summary className="cursor-pointer list-none text-sm font-semibold text-ink-100">Discover new global signals <span className="ml-2 text-xs font-normal text-ink-400">Search public news sources and review results before saving</span></summary>
        <div className="mt-4">
      <DiscoverPanel
        kind="trends"
        placeholder="topic to search in the news (e.g. gaming laptop prices)"
        onDiscovered={() => { void queryClient.invalidateQueries({ queryKey: ["trends"] }); }}
        renderRow={(payload) => (
          <ResultCard
            title={`${payload["topic"] !== undefined ? jsonbString(payload["topic"], "coverage") : payload["source_name"] !== undefined ? jsonbString(payload["source_name"], "coverage") : "coverage"} — ${jsonbString(payload["value"], "?")} articles/week`}
            url={
              typeof payload["source_url"] === "string" && payload["source_url"] !== ""
                ? payload["source_url"]
                : null
            }
            snippet={`Week ${String(payload["period_start"])} → ${String(payload["period_end"])}: matching news coverage aggregated from free public search APIs. Coverage volume is not demand and not sales.`}
            meta={
              <>
                <Pill tone="info">{String(payload["source_name"])}</Pill>
                <span>{String(payload["period_start"])} → {String(payload["period_end"])}</span>
                {articleLinksFromMetadata(
                  typeof payload["sample_metadata"] === "object" && payload["sample_metadata"] !== null
                    ? payload["sample_metadata"] as Record<string, unknown>
                    : null,
                ).map((article, index) => (
                  <SourceLink key={`${article.url}-${String(index)}`} href={article.url}>{`Article ${String(index + 1)}`}</SourceLink>
                ))}
              </>
            }
          />
        )}
        saveAll={async (payloads) => {
          await trendsApi.ingest(payloads as unknown as Parameters<typeof trendsApi.ingest>[0]);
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
      {trends.isError ? (
        <p role="alert" className="rounded-md border border-rose-700 bg-rose-900/40 p-3 text-sm text-rose-200">
          Saved trend observations could not be loaded: {messageOf(trends.error)}
        </p>
      ) : null}

      <div className="grid grid-cols-2 gap-3 xl:grid-cols-4">
        <ResearchMetric label="Saved observations" value={trends.isLoading ? "—" : trendRows.length} detail="Persisted signal records" />
        <ResearchMetric label="Topics tracked" value={trends.isLoading ? "—" : trendTopics.size} detail="Distinct saved topics" />
        <ResearchMetric label="Source coverage" value={trends.isLoading ? "—" : trendSources.size} detail="Distinct source names" />
        <ResearchMetric label="Geographies" value={trends.isLoading ? "—" : new Set(trendRows.map((row) => row.geography)).size} detail="Reported by source" />
      </div>

      <div className="flex justify-end">
        <button type="button" className={buttonClass} disabled={trends.isLoading || trends.isError || trendRows.length === 0} onClick={() => { downloadText(`marketpulse-global-trends-${new Date().toISOString().slice(0, 10)}.md`, trendReport); }}>Download full evidence report</button>
      </div>
      <IntelligenceBrief
        title="Global technology signal assessment"
        summary={trends.isLoading
          ? "Loading saved global trend observations."
          : trends.isError
            ? "Saved trend observations could not be loaded. Retry the API request before interpreting this market view."
            : trendRows.length === 0
              ? "The workspace does not yet contain saved global trend observations. Search public news sources, review the evidence, and save only signals that are relevant to your category."
              : `This brief summarizes ${String(trendRows.length)} saved observations across ${String(trendTopics.size)} topic(s), ${String(trendSources.size)} source(s), and ${String(new Set(trendRows.map((row) => row.geography)).size)} geography/geographies. It describes external attention signals, not local retail sales.`}
        sections={[
          { title: "Latest movement", body: movementText },
          { title: "Coverage quality", body: trends.isLoading
            ? "Loading source and measurement coverage."
            : trends.isError
              ? "Coverage cannot be assessed because the saved observations failed to load."
              : latestSignal
                ? `${latestSignal.source_name} reports ${MEASURE_LABEL[latestSignal.measure] ?? latestSignal.measure} measured in ${latestSignal.unit}. Period ${latestSignal.period_start} to ${latestSignal.period_end}; geography ${latestSignal.geography}. ${latestSignal.sample_metadata && typeof latestSignal.sample_metadata["sample_size"] === "number" ? `Source sample: ${String(latestSignal.sample_metadata["sample_size"])} ${jsonbString(latestSignal.sample_metadata["sample_unit"], "units")}.` : "The source did not publish a sample size."}`
                : "No source or measurement coverage is available until observations are saved." },
          { title: "Retailer action", body: trends.isLoading
            ? "Loading the recommended next step."
            : latestSignal
              ? "Use this as a watchlist signal. Validate local relevance against competitor assortment, customer feedback, and your own sell-through before changing purchasing or pricing decisions."
              : "Start with one narrowly defined technology or product topic and record its geography, time window, source, and methodology." },
        ]}
        caveat="Global news coverage and relative search interest measure different things. Neither proves local demand, customer intent, units sold, or revenue. Movement is calculated only between matching topic, geography, source, measure, and unit records."
      />

      {/* Only comparable topic/geography/measure/unit rows share a chart. */}
      {chartRows.length > 0 ? (
        <ChartCard
          title={`Signal history · ${chartRows[0]?.topic ?? ""}`}
          subtitle={`${chartRows[0]?.source_name ?? "Source"} · ${MEASURE_LABEL[chartRows[0]?.measure ?? ""] ?? chartRows[0]?.measure ?? "Signal"} · ${chartRows[0]?.unit ?? "source-defined unit"} · ${chartRows[0]?.geography ?? ""} · ${String(chartRows.length)} comparable observation(s)`}
          height={240}
        >
          <TrendAreaChart data={interestPoints(chartRows)} />
        </ChartCard>
      ) : trends.data !== undefined && trends.data.length > 0 ? (
        <p className="rounded-lg border border-navy-700 bg-navy-900/60 p-3 text-xs text-ink-400">
          The chart is hidden because the current rows contain different topics, geographies, sources, methodologies, measures or units. Filter to one topic to compare like-for-like signals; all records remain visible below.
        </p>
      ) : null}

      <section className="rounded-lg border border-navy-700 bg-navy-900 p-4" aria-label="Trend signals">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-sm font-semibold text-ink-100">Signals</h2>
          <div className="flex items-center gap-2">
            <input
              className={inputClass}
              value={topicFilter}
              onChange={(event) => { setTopicFilter(event.target.value); }}
              placeholder="filter by topic…"
              aria-label="Topic filter"
            />
            <button
              type="button"
              className={buttonClass}
              disabled={(trends.data ?? []).length === 0}
              onClick={() => {
                const rows = (trends.data ?? []).filter((row) =>
                  topicFilter === "" ? true : row.topic.toLowerCase().includes(topicFilter.toLowerCase()),
                );
                downloadCsv(
                  `marketpulse-trends-${new Date().toISOString().slice(0, 10)}.csv`,
                  ["topic", "geography", "period_start", "period_end", "value", "unit", "measure", "source_name", "source_url", "methodology", "limitations"],
                  rows.map((row) => [row.topic, row.geography, row.period_start, row.period_end, row.value, row.unit, row.measure, row.source_name, row.source_url, row.methodology, row.limitations]),
                );
              }}
            >
              Export CSV
            </button>
          </div>
        </div>
        {trends.isLoading ? (
          <p className="mt-3 text-sm text-ink-300">Loading saved trend observations…</p>
        ) : trends.isError ? (
          <p className="mt-3 text-sm text-rose-300">Trend observations are unavailable until the API request succeeds.</p>
        ) : (
          <ul className="mt-3 flex flex-col gap-3">
            {(trends.data ?? []).map((signal) => (
              <TrendCard key={signal.id} signal={signal} onRemove={(id) => { removeTrend.mutate(id); }} />
            ))}
            {(trends.data ?? []).length === 0 ? (
              <li className="text-sm text-ink-300">
                No trend signals yet — ingest one below or connect a source.
              </li>
            ) : null}
          </ul>
        )}
      </section>



      <details className="rounded-xl border border-navy-700 bg-navy-900/50 p-4" aria-label="Manual trend entry">
        <summary className="cursor-pointer text-sm font-semibold text-ink-100">Add a verified signal manually</summary>
        <div className="mt-4">
      <section className="rounded-lg border border-navy-700 bg-navy-900 p-4" aria-label="Ingest a trend signal">
        <h2 className="text-sm font-semibold text-ink-100">Ingest a signal</h2>
        <p className="mt-1 text-xs text-ink-300">
          Methodology and limitations are required — a number without its method is
          not evidence. This form is the manual adapter; connectors use the same API.
        </p>
        <div className="mt-3 grid grid-cols-1 gap-3 md:grid-cols-3">
          <input className={inputClass} value={topic} onChange={(e) => { setTopic(e.target.value); }} placeholder="topic (e.g. ultrabook laptops)" aria-label="Topic" />
          <input className={inputClass} value={geography} onChange={(e) => { setGeography(e.target.value); }} placeholder="geography (e.g. US)" aria-label="Geography" />
          <input className={inputClass} value={value} onChange={(e) => { setValue(e.target.value); }} placeholder="value 0–100" aria-label="Value" />
          <input className={`${inputClass} md:col-span-3`} type="url" value={sourceUrl} onChange={(e) => { setSourceUrl(e.target.value); }} placeholder="source citation URL (required)" aria-label="Source citation URL" />
          <input className={`${inputClass} md:col-span-3`} value={methodology} onChange={(e) => { setMethodology(e.target.value); }} placeholder="methodology (required)" aria-label="Methodology" />
          <input className={`${inputClass} md:col-span-3`} value={limitations} onChange={(e) => { setLimitations(e.target.value); }} placeholder="limitations (required)" aria-label="Limitations" />
          <Fragment />
          <button
            type="button"
            className={buttonClass}
            disabled={!topic || !value || !/^https?:\/\//i.test(sourceUrl.trim()) || !methodology || !limitations || ingest.isPending}
            onClick={() => { ingest.mutate(); }}
          >
            Ingest signal
          </button>
        </div>
      </section>
        </div>
      </details>
    </div>
  );
}
