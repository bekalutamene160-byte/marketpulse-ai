/**
 * Competitors page (Phase 7, blueprint 13.3): the competitor list with the
 * approval QUEUE, manual setup, verification, approve/reject, coverage facts,
 * and the monitored source's health. The honesty rules are the page's spine:
 * discovery candidates are labelled and stay unmonitored until the owner
 * approves; one business = one record (duplicates are refused with a reason);
 * coverage is per category and shows its own status/confidence.
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { IntelligenceBrief, PageIntro, Pill, ResearchMetric, ScrapedBlock, SourceLink } from "../../components/research";
import { AISummaryCard } from "../../components/AISummaryCard";
import { ChartCard, DistributionBarChart, StatCard } from "../../components/ui/Wow";
import { downloadCsv, downloadText } from "../../lib/csv";
import { evidenceField } from "../../lib/jsonb";

import {
  ApiError,
  catalogueApi,
  competitorsApi,
  discoveryApi,
  type Competitor,
  type CompetitorProfile,
  type DiscoveryOutcome,
} from "../../lib/api";

function messageOf(error: unknown): string {
  return error instanceof ApiError ? error.message : "Something went wrong.";
}

/**
 * v9.7: the AI summary's payload for this page — the competitor set itself
 * (names, statuses, markets, price evidence from discovery), NOT the
 * verification queue the v9.6 card summarized by mistake. This is what lets
 * the summary answer "who are these 10 businesses, what do they sell, how do
 * their prices sit" in addition to the raw list below.
 */
function competitorInsightPayload(
  rows: Competitor[] | null | undefined,
): Record<string, unknown> | null {
  if (rows === null || rows === undefined) return null;
  const byLifecycle: Record<string, number> = {};
  for (const competitor of rows) {
    byLifecycle[competitor.lifecycle] = (byLifecycle[competitor.lifecycle] ?? 0) + 1;
  }
  const priceEvidence = (competitor: Competitor): string[] => {
    const evidence = competitor.discovery_evidence as
      | { scraped?: { prices?: string[] } }
      | null;
    const prices = evidence?.scraped?.prices;
    return Array.isArray(prices) ? prices.slice(0, 3) : [];
  };
  return {
    page_kind: "competitor set",
    total_competitors: rows.length,
    by_lifecycle: byLifecycle,
    competitors: rows.slice(0, 12).map((competitor) => ({
      name: competitor.name,
      status: competitor.lifecycle,
      classification: competitor.classification,
      market: competitor.market,
      origin: competitor.origin,
      website: competitor.canonical_url,
      price_evidence: priceEvidence(competitor),
    })),
  };
}

const LIFECYCLE_LABELS: Record<string, string> = {
  candidate: "candidate — needs verification",
  verified: "verified — awaiting decision",
  approved: "approved",
  monitored: "monitored",
  paused: "paused",
  rejected: "rejected",
};

function classificationOf(profile: CompetitorProfile): string {
  const source = profile.source;
  if (source === null) return "no monitored source yet";
  const freshness =
    source.last_sync_error_code !== null && source.last_sync_ok_at === null
      ? `collection failing (${source.last_sync_error_code})`
      : source.sync_failure_streak > 0
        ? `collection failing (${String(source.sync_failure_streak)}x)`
        : source.last_sync_ok_at !== null
          ? "collecting"
          : "scheduled, not collected yet";
  return `${source.status} · ${freshness}`;
}

export function CompetitorsPage() {
  const queryClient = useQueryClient();
  const [name, setName] = useState("");
  const [url, setUrl] = useState("");
  const [market, setMarket] = useState("");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [competitorFilter, setCompetitorFilter] = useState("");
  const [question, setQuestion] = useState("");
  const [categorySlug, setCategorySlug] = useState("");
  const [cadenceHours, setCadenceHours] = useState("24");
  const [actionError, setActionError] = useState<string | null>(null);
  const [discoveryNote, setDiscoveryNote] = useState<string | null>(null);

  const queue = useQuery({
    queryKey: ["competitors", "queue"],
    queryFn: () => competitorsApi.list({ lifecycle: "verified" }),
  });
  const candidates = useQuery({
    queryKey: ["competitors", "candidates"],
    queryFn: () => competitorsApi.list({ lifecycle: "candidate" }),
  });
  const all = useQuery({ queryKey: ["competitors", "all"], queryFn: () => competitorsApi.list() });
  const categories = useQuery({ queryKey: ["categories"], queryFn: () => catalogueApi.categories() });
  const profile = useQuery({
    queryKey: ["competitor", selectedId],
    queryFn: () => competitorsApi.profile(selectedId ?? ""),
    enabled: selectedId !== null,
  });

  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: ["competitors"] });
    void queryClient.invalidateQueries({ queryKey: ["competitor", selectedId] });
    void queryClient.invalidateQueries({ queryKey: ["sources"] });
  };

  const add = useMutation({
    mutationFn: () =>
      competitorsApi.add({
        name,
        canonical_url: url === "" ? null : url,
        market: market === "" ? null : market,
      }),
    onSuccess: (created) => {
      setName("");
      setUrl("");
      setMarket("");
      setSelectedId(created.id);
      setActionError(null);
      invalidate();
    },
    onError: (error) => { setActionError(messageOf(error)); },
  });

  const discover = useMutation({
    // v9.5: POST /discovery/requests returns 202 + "searching" immediately;
    // poll until the background run lands (owner_review / completed).
    mutationFn: async (): Promise<DiscoveryOutcome> => {
      const created = await discoveryApi.request({
        entry_path: "question",
        query: question.trim(),
        category_slugs: categorySlug ? [categorySlug] : [],
      });
      let outcome = created;
      for (let i = 0; i < 40; i += 1) {
        const status = outcome.request.status;
        if (status === "owner_review" || status === "completed") break;
        await new Promise((resolve) => setTimeout(resolve, 1000));
        outcome = await discoveryApi.get(created.request.id);
      }
      return outcome;
    },
    onSuccess: (outcome) => {
      setQuestion("");
      setDiscoveryNote(
        outcome.request.error_code !== null
          ? `Discovery could not run: ${outcome.request.error_message ?? outcome.request.error_code}`
          : outcome.candidates.length === 0
            ? "Discovery finished but found no new candidates for this query — try a different market or category wording."
            : `${String(outcome.candidates.length)} candidate(s) found — review and approve them in the approval queue below; nothing is monitored until you approve it.`,
      );
      setActionError(null);
      invalidate();
    },
    onError: () => { setDiscoveryNote(null); },
  });

  const act = (mutation: { mutate: (id: string) => void }, competitorId: string) => {
    setActionError(null);
    mutation.mutate(competitorId);
  };
  const verify = useMutation({
    mutationFn: (id: string) => competitorsApi.verify(id),
    onSuccess: () => {
      setActionError(null);
      invalidate();
    },
    onError: (error) => { setActionError(messageOf(error)); },
  });
  const approve = useMutation({
    mutationFn: (id: string) =>
      competitorsApi.approve(id, {
        start_monitoring: categorySlug !== "",
        monitored_category_slug: categorySlug === "" ? null : categorySlug,
        cadence_seconds: cadenceHours === "" ? null : Number(cadenceHours) * 3600,
      }),
    onSuccess: () => {
      setActionError(null);
      invalidate();
    },
    onError: (error) => { setActionError(messageOf(error)); },
  });
  const reject = useMutation({
    mutationFn: (id: string) => competitorsApi.reject(id),
    onSuccess: () => {
      setActionError(null);
      invalidate();
    },
    onError: (error) => { setActionError(messageOf(error)); },
  });
  const pause = useMutation({
    mutationFn: (id: string) => competitorsApi.pause(id),
    onSuccess: () => {
      setActionError(null);
      invalidate();
    },
    onError: (error) => { setActionError(messageOf(error)); },
  });
  const resume = useMutation({
    mutationFn: (id: string) => competitorsApi.resume(id),
    onSuccess: () => {
      setActionError(null);
      invalidate();
    },
    onError: (error) => { setActionError(messageOf(error)); },
  });
  const remove = useMutation({
    mutationFn: (id: string) => competitorsApi.remove(id),
    onSuccess: () => {
      setSelectedId(null);
      setActionError(null);
      invalidate();
    },
    onError: (error) => { setActionError(messageOf(error)); },
  });

  const competitorRows = all.data ?? [];
  const monitoredCount = competitorRows.filter((item) => item.lifecycle === "monitored").length;
  const candidateCount = competitorRows.filter((item) => item.lifecycle === "candidate" || item.lifecycle === "verified").length;
  const pausedCount = competitorRows.filter((item) => item.lifecycle === "paused").length;
  const approvedCount = competitorRows.filter((item) => item.lifecycle === "approved").length;
  const rejectedCount = competitorRows.filter((item) => item.lifecycle === "rejected").length;
  const lifecycleChart = [
    { label: "Monitored", value: monitoredCount },
    { label: "Approved", value: approvedCount },
    { label: "Review", value: candidateCount },
    { label: "Paused", value: pausedCount },
    { label: "Rejected", value: rejectedCount },
  ];
  const filteredCompetitors = competitorRows.filter((item) =>
    `${item.name} ${item.market ?? ""} ${item.classification} ${item.lifecycle}`.toLowerCase().includes(competitorFilter.toLowerCase()),
  );
  const competitorReport = [
    "# MarketPulse Local Competitive Landscape Report",
    `Generated: ${new Date().toISOString()}`,
    `Total competitor records: ${String(competitorRows.length)}`,
    `Actively monitored: ${String(monitoredCount)}`,
    `Awaiting review: ${String(candidateCount)}`,
    `Paused: ${String(pausedCount)}`,
    "",
    "## Executive assessment",
    competitorRows.length === 0 ? "No competitor records are registered." : `The workspace contains ${String(competitorRows.length)} saved competitor record(s), including ${String(monitoredCount)} actively monitored. Verification, approval, and successful product-level collection are separate states.`,
    "",
    "## Competitor register",
    ...competitorRows.map((item) => `- **${item.name}** — market: ${item.market ?? "not recorded"}; lifecycle: ${item.lifecycle}; classification: ${item.classification}; origin: ${item.origin}; website: ${item.canonical_url ?? "not recorded"}; discovered: ${item.discovered_at ?? "not recorded"}; discovery evidence URL: ${evidenceField(item.discovery_evidence, "evidence_url", "not recorded")}; evidence snippet: ${evidenceField(item.discovery_evidence, "snippet", "not available")}`),
    "",
    "## Interpretation and limitations",
    "A discovered business is a candidate, not a verified competitor. A verified website is not a collected product catalogue. Do not infer local prices, stock, market share, or assortment gaps without successfully collected and matched product-level evidence.",
  ].join("\n");

  const inputClass =
    "w-full rounded-md border border-navy-600 bg-navy-800 px-3 py-2 text-sm text-ink-100 placeholder:text-ink-400";
  const buttonClass =
    "rounded-md border border-navy-600 px-3 py-1.5 text-sm text-ink-100 hover:bg-navy-800 disabled:opacity-50";

  const renderRow = (competitor: Competitor) => (
    <li
      key={competitor.id}
      className="flex flex-col gap-2 rounded-md border border-navy-700 bg-navy-900 p-3 md:flex-row md:items-center md:justify-between"
    >
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            className="text-left text-sm font-medium text-ink-100 hover:underline"
            onClick={() => { setSelectedId(competitor.id); }}
          >
            {competitor.name}
          </button>
          <Pill tone={competitor.lifecycle === "monitored" ? "ok" : competitor.lifecycle === "rejected" ? "error" : "neutral"}>
            {LIFECYCLE_LABELS[competitor.lifecycle] ?? competitor.lifecycle}
          </Pill>
          <Pill tone={competitor.classification === "direct" ? "gold" : "neutral"}>
            {competitor.classification}
          </Pill>
          {competitor.origin === "discovery" ? <Pill tone="info">discovered</Pill> : null}
          {competitor.market !== null ? <Pill tone="neutral">{competitor.market}</Pill> : null}
        </div>
        <div className="mt-1.5 flex flex-wrap items-center gap-2 text-xs text-ink-300">
          {competitor.canonical_url !== null ? (
            /* v9: the website is a REAL link (the owner reported URLs shown as
               plain text that did nothing when clicked) */
            <SourceLink href={competitor.canonical_url}>open website</SourceLink>
          ) : (
            <span>no website recorded</span>
          )}
        </div>
        {competitor.origin === "discovery" && typeof competitor.discovery_evidence?.["snippet"] === "string" ? (
          <p className="mt-2 max-w-3xl text-xs leading-relaxed text-ink-300">{competitor.discovery_evidence["snippet"].slice(0, 420)}</p>
        ) : null}
        {competitor.origin === "discovery" && competitor.discovery_evidence !== null && (
          /* show WHAT the discovery actually found — the exact search query,
             the source, the summary snippet, and the scraped real-page snapshot
             (title, site, candidate prices) — not an opaque "discovered" tag. */
          <details className="mt-2">
            <summary className="cursor-pointer select-none text-xs text-ink-300">
              Discovery evidence
            </summary>
            <div className="mt-1.5 space-y-1.5 rounded-lg border border-navy-700 bg-navy-850/60 p-3 text-xs text-ink-300">
              <p>
                searched:{" "}
                <span className="text-ink-200">
                  {evidenceField(competitor.discovery_evidence, "discovery_query", "?")}
                </span>
              </p>
              {typeof competitor.discovery_evidence.result_title === "string" ? (
                <p>result title: <span className="text-ink-200">{competitor.discovery_evidence.result_title}</span></p>
              ) : null}
              {typeof competitor.discovery_evidence.published_at === "string" ? (
                <p>published: <span className="text-ink-200">{competitor.discovery_evidence.published_at}</span></p>
              ) : null}
              <p className="flex flex-wrap items-center gap-2">
                <Pill tone="info">{evidenceField(competitor.discovery_evidence, "source", "?")}</Pill>
                {typeof competitor.discovery_evidence.evidence_url === "string" ? <SourceLink href={competitor.discovery_evidence.evidence_url}>discovery source</SourceLink> : null}
              </p>
              <p className="break-words leading-relaxed">
                {evidenceField(competitor.discovery_evidence, "snippet", "—")}
              </p>
              <ScrapedBlock
                scraped={competitor.discovery_evidence.scraped as
                  | { title?: string; site_name?: string; prices?: string[]; error?: string }
                  | undefined}
              />
            </div>
          </details>
        )}
      </div>
      <div className="flex flex-wrap items-center gap-2">
        {competitor.lifecycle === "candidate" ? (
          <button type="button" className={buttonClass} onClick={() => { act(verify, competitor.id); }}>
            Verify
          </button>
        ) : null}
        {competitor.lifecycle === "verified" || competitor.lifecycle === "candidate" ? (
          <>
            <button
              type="button"
              className={buttonClass}
              onClick={() => { act(approve, competitor.id); }}
            >
              Approve{categorySlug !== "" ? " + monitor" : ""}
            </button>
            <button type="button" className={buttonClass} onClick={() => { act(reject, competitor.id); }}>
              Reject
            </button>
          </>
        ) : null}
        {competitor.lifecycle === "monitored" ? (
          <button type="button" className={buttonClass} onClick={() => { act(pause, competitor.id); }}>
            Pause
          </button>
        ) : null}
        {competitor.lifecycle === "paused" ? (
          <button type="button" className={buttonClass} onClick={() => { act(resume, competitor.id); }}>
            Resume
          </button>
        ) : null}
        <button
          type="button"
          className="rounded-md border border-rose-900/80 px-3 py-1.5 text-sm text-rose-300 hover:bg-rose-950/40 disabled:opacity-50"
          disabled={remove.isPending}
          onClick={() => {
            if (window.confirm(`Delete ${competitor.name} from this workspace?`)) {
              remove.mutate(competitor.id);
            }
          }}
          aria-label={`Delete competitor ${competitor.name}`}
        >
          Delete
        </button>
      </div>
    </li>
  );

  // v10 KPI row: REAL lifecycle counts — the variables above are already
  // derived from the same /competitors responses; nothing new is computed here
  // beyond the KPI composition itself.
  return (
    <div className="flex flex-col gap-6">
      <PageIntro
        title="Competitor intelligence"
        subtitle="Map the businesses competing for your customers, verify candidates, and monitor approved sources. Discovery never starts monitoring without your approval."
      />
      <AISummaryCard
        page="competitors"
        title="Competitors"
        payload={competitorInsightPayload(all.data)}
      />

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <StatCard label="In the register" value={competitorRows.length} tone="gold" sub={`${String(pausedCount)} paused · ${String(rejectedCount)} rejected`} />
        <StatCard label="Actively monitored" value={monitoredCount} tone="ok" sub="observing sources, collecting evidence" />
        <StatCard label="Candidates in review" value={candidateCount} tone="info" sub="discovery finds, you decide — never auto-monitored" />
        <StatCard label="Approved set" value={approvedCount} tone="warn" sub="verification passed, in the competitive set" />
      </div>

      <div className="sticky top-2 z-20 flex flex-col gap-3 rounded-2xl border border-gold-500/15 bg-navy-950/95 p-3 shadow-glow backdrop-blur-xl">
        <section className="rounded-xl border border-navy-700 bg-navy-900/70 p-4" aria-label="Competitor workspace actions">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 className="text-sm font-semibold text-ink-100">Manage the competitive set</h2>
            <p className="mt-1 text-xs text-ink-400">Search saved businesses, discover new candidates, or add a known competitor.</p>
          </div>
          <input className={`${inputClass} max-w-sm`} value={competitorFilter} onChange={(event) => { setCompetitorFilter(event.target.value); }} placeholder="Filter by name, market, status…" aria-label="Filter competitors" />
        </div>
      </section>
        <details open className="rounded-xl border border-gold-500/20 bg-navy-900/80 p-4 shadow-glow">
        <summary className="cursor-pointer text-sm font-semibold text-ink-100">Discover competitors <span className="ml-2 text-xs font-normal text-ink-400">Search by market, category, or retailer type</span></summary>
        <div className="mt-3">
          <form className="flex flex-col gap-2 lg:flex-row" onSubmit={(event) => {
            event.preventDefault();
            setActionError(null);
            setDiscoveryNote(null);
            discover.mutate();
          }}>
            <input className={inputClass} placeholder='e.g. laptop retailers in Addis Ababa' value={question} onChange={(event) => { setQuestion(event.target.value); }} aria-label="Competitor discovery query" />
            <select className={inputClass + " lg:max-w-56"} value={categorySlug} onChange={(event) => { setCategorySlug(event.target.value); }} aria-label="Category for monitoring">
              <option value="">No category binding</option>
              {(categories.data ?? []).map((category) => <option key={category.id} value={category.slug}>{category.display_name}</option>)}
            </select>
            <select className={inputClass + " lg:max-w-40"} value={cadenceHours} onChange={(event) => { setCadenceHours(event.target.value); }} aria-label="Collection cadence">
              <option value="">On demand only</option><option value="24">Daily</option><option value="168">Weekly</option>
            </select>
            <button type="submit" className={buttonClass + " lg:min-w-36"} disabled={question.trim() === "" || discover.isPending}>{discover.isPending ? "Searching…" : "Run discovery"}</button>
          </form>
          {discoveryNote !== null ? <p className="mt-2 text-xs text-ink-300">{discoveryNote}</p> : null}
          {discover.isError ? <p role="alert" className="mt-2 text-xs text-rose-300">Discovery failed. Review the query and provider status, then try again.</p> : null}
        </div>
      </details>
      </div>

      {actionError !== null ? (
        <p role="alert" className="rounded-md border border-rose-700 bg-rose-900/40 p-3 text-sm text-rose-200">{actionError}</p>
      ) : null}
      {queue.isError || candidates.isError ? (
        <p role="alert" className="rounded-md border border-rose-700 bg-rose-900/40 p-3 text-sm text-rose-200">
          The competitor approval queue could not be loaded. The main competitor register remains available if its request succeeded.
        </p>
      ) : null}
      {selectedId !== null && profile.isError ? (
        <p role="alert" className="rounded-md border border-rose-700 bg-rose-900/40 p-3 text-sm text-rose-200">
          The selected competitor profile could not be loaded. Try selecting the business again.
        </p>
      ) : null}

      <div className="grid grid-cols-2 gap-3 xl:grid-cols-4">
        <ResearchMetric label="Tracked competitors" value={all.isLoading ? "—" : competitorRows.length} detail="All saved competitor records" />
        <ResearchMetric label="Actively monitored" value={all.isLoading ? "—" : monitoredCount} detail="Approved for scheduled collection" />
        <ResearchMetric label="Awaiting review" value={all.isLoading ? "—" : candidateCount} detail="Candidate or verified, not yet approved" />
        <ResearchMetric label="Paused" value={all.isLoading ? "—" : pausedCount} detail="Monitoring is currently inactive" />
      </div>

      <ChartCard
        title="Competitor monitoring coverage"
        subtitle="Distribution of saved competitor records by lifecycle state — not market share."
        height={210}
      >
        <DistributionBarChart data={lifecycleChart} valueLabel="competitors" />
      </ChartCard>

      <div className="flex justify-end">
        <button type="button" className={buttonClass} disabled={all.isLoading || all.isError || competitorRows.length === 0} onClick={() => { downloadText(`marketpulse-competitor-landscape-${new Date().toISOString().slice(0, 10)}.md`, competitorReport); }}>Download full evidence report</button>
      </div>
      <IntelligenceBrief
        eyebrow="LOCAL COMPETITIVE LANDSCAPE"
        title="Competitor coverage assessment"
        summary={all.isLoading
          ? "Loading the registered competitor set and its lifecycle states."
          : all.isError
            ? "The competitor register could not be loaded. Retry the API request before drawing conclusions about market coverage."
            : competitorRows.length === 0
              ? "No competitors have been registered in this workspace. Start with the retailers that compete for the same customers in your configured market, then verify each business before enabling monitoring."
              : `The workspace currently tracks ${String(competitorRows.length)} competitor record(s). ${String(monitoredCount)} are actively monitored, while ${String(candidateCount)} need an owner decision. The saved list is a coverage register—not proof that every competitor product, price, or stock status has been collected.`}
        sections={[
          { title: "Monitoring coverage", body: all.isLoading
            ? "Loading competitor lifecycle and monitoring coverage."
            : all.isError
              ? "Competitor coverage could not be assessed because the register failed to load."
              : `${String(monitoredCount)} monitored · ${String(pausedCount)} paused · ${String(candidateCount)} awaiting review. Only approved records with an active source can contribute monitored observations.` },
          { title: "Evidence quality", body: "Discovery snippets and website verification help identify a business. Product-level price and availability comparisons require successful collection, normalized listings, and reviewed product matches." },
          { title: "Recommended next step", body: all.isLoading
            ? "Loading the competitor register before suggesting an action."
            : all.isError
              ? "Restore access to the competitor register before taking a monitoring decision."
              : candidateCount > 0
                ? "Review the approval queue, confirm the business and market, select a category, and only then enable scheduled monitoring."
                : monitoredCount > 0
                  ? "Open each monitored profile and check source health and category coverage. Investigate failed or stale collection before relying on comparisons."
                  : "Run a focused discovery search or add a known competitor manually, then verify its official website." },
        ]}
        caveat="A discovered business is a candidate, not a verified competitor. A verified website is not the same as a collected product catalogue. Do not infer local prices, stock, or market share from a name or search result."
      />



      {(queue.data ?? []).length + (candidates.data ?? []).length > 0 ? (
        <details className="rounded-xl border border-amber-700/40 bg-amber-950/15 p-4">
          <summary className="cursor-pointer text-sm font-semibold text-amber-100">Owner approval queue <span className="ml-2 text-xs font-normal text-amber-200/70">{(queue.data ?? []).length + (candidates.data ?? []).length} decision(s) required</span></summary>
          <p className="mt-2 text-xs text-ink-300">Candidates remain unmonitored until you verify and approve them.</p>
          <ul className="mt-3 flex flex-col gap-2">{(queue.data ?? []).map(renderRow)}{(candidates.data ?? []).map(renderRow)}</ul>
        </details>
      ) : null}

      <section className="rounded-xl border border-navy-700 bg-navy-900/70 p-4" aria-label="All competitors">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-sm font-semibold text-ink-100">Competitive landscape</h2>
            <p className="mt-1 text-xs text-ink-400">Select a business to inspect verification, category coverage, and monitoring health.</p>
          </div>
          <button type="button" className={buttonClass} disabled={competitorRows.length === 0} onClick={() => {
            downloadCsv(`marketpulse-competitors-${new Date().toISOString().slice(0, 10)}.csv`,
              ["name", "canonical_url", "market", "lifecycle", "classification", "origin", "discovered_at"],
              competitorRows.map((competitor) => [competitor.name, competitor.canonical_url, competitor.market, competitor.lifecycle, competitor.classification, competitor.origin, competitor.discovered_at]),
            );
          }}>Export CSV</button>
        </div>
        {all.isLoading ? <p className="mt-4 text-sm text-ink-300">Loading competitor records…</p> : null}
        {all.isError ? <p role="alert" className="mt-4 text-sm text-rose-300">Competitor records could not be loaded. Check the API connection and retry.</p> : null}
        {!all.isLoading && !all.isError ? (
          <ul className="mt-4 flex flex-col gap-3">
            {filteredCompetitors.map(renderRow)}
            {filteredCompetitors.length === 0 ? <li className="rounded-lg border border-dashed border-navy-600 px-4 py-8 text-center text-sm text-ink-400">{competitorRows.length === 0 ? "No competitors yet. Use discovery or add one manually to start building your local market view." : "No competitors match this filter."}</li> : null}
          </ul>
        ) : null}
      </section>



      <details className="rounded-xl border border-navy-700 bg-navy-900/50 p-4">
        <summary className="cursor-pointer text-sm font-semibold text-ink-100">Add a competitor manually</summary>
        <form className="mt-3 grid gap-2 md:grid-cols-[1fr_1.4fr_1fr_auto]" onSubmit={(event) => { event.preventDefault(); setActionError(null); add.mutate(); }}>
          <input className={inputClass} placeholder="Business name" value={name} onChange={(event) => { setName(event.target.value); }} aria-label="Competitor name" />
          <input className={inputClass} placeholder="Official website (optional)" value={url} onChange={(event) => { setUrl(event.target.value); }} aria-label="Competitor website" />
          <input className={inputClass} placeholder="Market / city (optional)" value={market} onChange={(event) => { setMarket(event.target.value); }} aria-label="Competitor market" />
          <button type="submit" className={buttonClass} disabled={name.trim() === "" || add.isPending}>{add.isPending ? "Adding…" : "Add business"}</button>
        </form>
      </details>

      {selectedId !== null && profile.data ? (
        <section className="rounded-lg border border-navy-700 bg-navy-900 p-4" aria-label="Competitor profile">
          {(
            <>
              <h2 className="text-sm font-semibold text-ink-100">
                {profile.data.competitor.name}
              </h2>
              <p className="mt-1 text-xs text-ink-300">{classificationOf(profile.data)}</p>
              <dl className="mt-3 grid grid-cols-1 gap-2 text-xs text-ink-300 md:grid-cols-2">
                <div>
                  <dt className="font-medium text-ink-200">Category coverage</dt>
                  <dd>
                    {profile.data.coverage.length === 0
                      ? "not assessed yet"
                      : profile.data.coverage
                          .map((row) => `${row.category_slug}: ${row.status}`)
                          .join(", ")}
                  </dd>
                </div>
                <div>
                  <dt className="font-medium text-ink-200">Verification</dt>
                  <dd>
                    {profile.data.competitor.verification === null
                      ? "not verified"
                      : (profile.data.competitor.verification as { collection_restricted?: boolean }).collection_restricted
                        ? "site confirmed reachable — robots.txt disallows automated collection (approve without monitoring)"
                        : `verified ${profile.data.competitor.verified_at ?? ""}`}
                  </dd>
                </div>
              </dl>
              <div className="mt-4 flex flex-wrap gap-2">
                {profile.data.competitor.lifecycle === "monitored" ? (
                  <button type="button" className={buttonClass} onClick={() => { act(pause, selectedId); }}>
                    Pause monitoring
                  </button>
                ) : null}
                {profile.data.competitor.lifecycle === "paused" ? (
                  <button type="button" className={buttonClass} onClick={() => { act(resume, selectedId); }}>
                    Resume monitoring
                  </button>
                ) : null}
                <button
                  type="button"
                  className="rounded-md border border-rose-900/80 px-3 py-1.5 text-sm text-rose-300 hover:bg-rose-950/40"
                  onClick={() => {
                    if (window.confirm(`Delete ${profile.data.competitor.name} from this workspace?`)) {
                      act(remove, selectedId);
                    }
                  }}
                >
                  Delete record
                </button>
              </div>
            </>
          )}
        </section>
      ) : null}
    </div>
  );
}
