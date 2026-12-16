/**
 * Product Opportunities page (Phase 11, blueprint §10.5 + §13.7): the engine's
 * shortlist with EVERYTHING on display — score and confidence as separate
 * figures, the factor breakdown with weights (missing factors flagged, never
 * hidden), supporting vs contradicting evidence, the owner's fit/weights
 * settings, review status with notes, and what to validate next. No profit or
 * revenue claims anywhere; the limitations text travels with every card.
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { SourceLink } from "../../components/research";
import { AISummaryCard } from "../../components/AISummaryCard";
import { pushToast } from "../../components/ui/Advanced";
import { StatCard } from "../../components/ui/Wow";

import {
  ApiError,
  opportunitiesApi,
  type EvidenceRow,
  type FactorRow,
  type OpportunityRow,
} from "../../lib/api";
import { downloadCsv } from "../../lib/export";

function messageOf(error: unknown): string {
  return error instanceof ApiError ? error.message : "Something went wrong.";
}

const FACTOR_LABELS: Record<string, string> = {
  local_gap: "Local assortment gap",
  feedback_unmet_need: "Feedback unmet need",
  trend_momentum: "Trend momentum",
  maturity_availability: "Maturity / availability",
  business_fit: "Business fit (owner)",
  price_position: "Price position",
};

const STATUS_OPTIONS = ["new", "under_review", "accepted", "rejected"] as const;

function StatusBadge({ status }: { status: string }) {
  const classes: Record<string, string> = {
    new: "bg-navy-800 text-ink-200",
    under_review: "bg-amber-900/40 text-amber-200",
    accepted: "bg-emerald-900/40 text-emerald-200",
    rejected: "bg-rose-900/40 text-rose-200",
  };
  return (
    <span
      className={`rounded px-2 py-0.5 text-[11px] uppercase tracking-wide ${
        classes[status] ?? "bg-navy-800 text-ink-200"
      }`}
    >
      {status.replace("_", " ")}
    </span>
  );
}

function FactorTable({ factors }: { factors: FactorRow[] }) {
  return (
    <div className="overflow-x-auto">
      <table className="mt-2 w-full text-left text-xs text-ink-200">
        <thead>
          <tr className="text-ink-300">
            <th className="pr-3 pb-1 font-medium">Factor</th>
            <th className="pr-3 pb-1 font-medium">Value</th>
            <th className="pr-3 pb-1 font-medium">Weight</th>
            <th className="pb-1 font-medium">Input</th>
          </tr>
        </thead>
        <tbody>
          {factors.map((factor) => (
            <tr key={factor.key} className="border-t border-navy-700/60">
              <td className="pr-3 py-1">{FACTOR_LABELS[factor.key] ?? factor.key}</td>
              <td className="pr-3 py-1">
                {factor.available ? factor.value.toFixed(2) : "— missing"}
                {factor.missing_reason ? (
                  <span className="block text-[11px] text-amber-200/80">
                    {factor.missing_reason}
                  </span>
                ) : null}
              </td>
              <td className="pr-3 py-1">{factor.weight.toFixed(2)}</td>
              <td className="py-1">{factor.input_summary || "—"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function EvidenceSourceLinks({ item }: { item: EvidenceRow }) {
  const sources = Array.isArray(item.ref["evidence_items"])
    ? item.ref["evidence_items"].filter((value): value is Record<string, unknown> =>
        typeof value === "object" && value !== null && !Array.isArray(value),
      )
    : [];
  const directUrl = item.ref["source_url"];
  const directName = item.ref["source_name"];
  if (sources.length === 0 && typeof directUrl !== "string") {
    return <p className="mt-1 text-[10px] text-ink-500">No original source URL was retained for this evidence.</p>;
  }
  return (
    <div className="mt-2 flex flex-wrap gap-2">
      {typeof directUrl === "string" ? <SourceLink href={directUrl}>{typeof directName === "string" ? `open ${directName}` : "open original source"}</SourceLink> : null}
      {sources.map((source, index) => (
        typeof source["source_url"] === "string" ? (
          <SourceLink key={`source-${String(index)}`} href={source["source_url"]}>
            {typeof source["source_name"] === "string" ? `open ${source["source_name"]}` : "open feedback source"}
          </SourceLink>
        ) : null
      ))}
    </div>
  );
}

function EvidenceSection({ evidence }: { evidence: EvidenceRow[] }) {
  const supporting = evidence.filter((item) => item.kind === "supporting");
  const contradicting = evidence.filter((item) => item.kind === "contradicting");
  return (
    <div className="mt-2 grid grid-cols-1 gap-2 md:grid-cols-2">
      <div className="rounded-md border border-navy-700 bg-navy-900/60 p-2">
        <p className="text-[11px] font-semibold uppercase tracking-wide text-emerald-200">
          Supporting evidence
        </p>
        <ul className="mt-1 space-y-2 text-xs text-ink-200">
          {supporting.map((item) => (
            <li key={item.id} className="rounded-lg border border-navy-700/70 p-2">
              <p>{item.summary}</p>
              <EvidenceSourceLinks item={item} />
            </li>
          ))}
          {supporting.length === 0 ? <li className="text-ink-300">none recorded</li> : null}
        </ul>
      </div>
      <div className="rounded-md border border-navy-700 bg-navy-900/60 p-2">
        <p className="text-[11px] font-semibold uppercase tracking-wide text-amber-200">
          Contradicting evidence
        </p>
        <ul className="mt-1 space-y-2 text-xs text-ink-200">
          {contradicting.map((item) => (
            <li key={item.id} className="rounded-lg border border-navy-700/70 p-2">
              <p>{item.summary}</p>
              <EvidenceSourceLinks item={item} />
            </li>
          ))}
          {contradicting.length === 0 ? <li className="text-ink-300">none recorded</li> : null}
        </ul>
      </div>
    </div>
  );
}

function OpportunityCard({ opportunity }: { opportunity: OpportunityRow }) {
  const queryClient = useQueryClient();
  const [expanded, setExpanded] = useState(false);
  const [notes, setNotes] = useState("");
  const [actionError, setActionError] = useState<string | null>(null);
  const evidence = useQuery({
    queryKey: ["opportunity-evidence", opportunity.id],
    queryFn: () => opportunitiesApi.evidence(opportunity.id),
    enabled: expanded,
  });

  const review = useMutation({
    mutationFn: (status: string) =>
      opportunitiesApi.setStatus(opportunity.id, status, notes || undefined),
    onSuccess: () => {
      setActionError(null);
      void queryClient.invalidateQueries({ queryKey: ["opportunities"] });
    },
    onError: (error) => { setActionError(messageOf(error)); },
  });

  return (
    <li className="rounded-md border border-navy-700 bg-navy-900/40 p-3">
      <div className="flex flex-col gap-2 md:flex-row md:items-start md:justify-between">
        <div className="min-w-0">
          <button
            type="button"
            className="text-left text-sm font-medium text-ink-100 hover:underline"
            onClick={() => { setExpanded((value) => !value); }}
          >
            {opportunity.display_name}
          </button>
          <p className="text-xs text-ink-300">
            {opportunity.category_slug} · score v{String(opportunity.score_version)}
          </p>
        </div>
        <div className="flex items-center gap-3 text-right">
          <div>
            <p className="text-sm text-ink-100">Score {opportunity.score.toFixed(1)}</p>
            <p className="text-[11px] text-ink-300">confidence separately:</p>
            <p className="text-sm text-ink-100">{opportunity.confidence.toFixed(2)}</p>
          </div>
          <StatusBadge status={opportunity.status} />
        </div>
      </div>
      <p className="mt-2 whitespace-pre-line text-xs text-ink-200">{opportunity.why}</p>
      <p className="mt-2 text-xs text-emerald-200/90">Next: {opportunity.validate_next}</p>
      {actionError !== null ? (
        <p role="alert" className="mt-2 rounded border border-rose-700 bg-rose-900/40 p-2 text-xs text-rose-200">
          {actionError}
        </p>
      ) : null}
      {expanded ? (
        <div className="mt-3 flex flex-col gap-3">
          <FactorTable factors={opportunity.factor_breakdown} />
          {evidence.data ? <EvidenceSection evidence={evidence.data} /> : null}
          <details className="rounded-md border border-navy-700 bg-navy-900/60 p-2 text-xs text-ink-200">
            <summary className="cursor-pointer">Assumptions &amp; limitations</summary>
            <p className="mt-1 whitespace-pre-line">{opportunity.assumptions}</p>
            <p className="mt-1 whitespace-pre-line text-ink-300">{opportunity.limitations}</p>
          </details>
          <div className="flex flex-col gap-2 md:flex-row md:items-center">
            <label className="text-xs text-ink-300">
              Review
              <select
                className="ml-2 rounded-md border border-navy-600 bg-navy-800 px-2 py-1 text-xs text-ink-100"
                value={opportunity.status}
                onChange={(event) => { review.mutate(event.target.value); }}
                aria-label={`Review status for ${opportunity.display_name}`}
              >
                {STATUS_OPTIONS.map((option) => (
                  <option key={option} value={option}>
                    {option.replace("_", " ")}
                  </option>
                ))}
              </select>
            </label>
            <input
              className="flex-1 rounded-md border border-navy-600 bg-navy-800 px-3 py-1 text-xs text-ink-100"
              placeholder="owner notes…"
              value={notes}
              onChange={(event) => { setNotes(event.target.value); }}
              aria-label="Owner notes"
            />
          </div>
        </div>
      ) : null}
    </li>
  );
}

const DEFAULT_WEIGHTS: Record<string, number> = {
  local_gap: 0.25,
  feedback_unmet_need: 0.3,
  trend_momentum: 0.2,
  maturity_availability: 0.1,
  business_fit: 0.1,
  price_position: 0.05,
};

function SettingsPanel() {
  const queryClient = useQueryClient();
  const settings = useQuery({
    queryKey: ["opportunity-settings"],
    queryFn: () => opportunitiesApi.settings(),
  });
  const [weights, setWeights] = useState<Record<string, number> | null>(null);
  const [slug, setSlug] = useState("");
  const [fit, setFit] = useState("0.8");
  const [actionError, setActionError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const current = weights ?? settings.data?.weights ?? DEFAULT_WEIGHTS;

  const save = useMutation({
    mutationFn: () =>
      opportunitiesApi.updateSettings({
        weights: current,
        fit_categories: settings.data?.fit_categories ?? [],
        location: settings.data?.location ?? null,
        customer_segment: settings.data?.customer_segment ?? null,
      }),
    onSuccess: () => {
      setActionError(null);
      setNotice("Settings saved — run Refresh to re-score with the new weights.");
      void queryClient.invalidateQueries({ queryKey: ["opportunity-settings"] });
    },
    onError: (error) => { setActionError(messageOf(error)); },
  });

  const addCategory = useMutation({
    mutationFn: () =>
      opportunitiesApi.updateSettings({
        weights: current,
        fit_categories: [
          ...(settings.data?.fit_categories ?? []),
          { slug, display_name: slug, fit: Number(fit) },
        ],
        location: settings.data?.location ?? null,
        customer_segment: settings.data?.customer_segment ?? null,
      }),
    onSuccess: () => {
      setActionError(null);
      setSlug("");
      void queryClient.invalidateQueries({ queryKey: ["opportunity-settings"] });
    },
    onError: (error) => { setActionError(messageOf(error)); },
  });

  const inputClass = "rounded-md border border-navy-600 bg-navy-800 px-3 py-2 text-sm text-ink-100";
  const buttonClass =
    "rounded-md border border-navy-600 px-3 py-1.5 text-sm text-ink-100 hover:bg-navy-800 disabled:opacity-50";

  return (
    <section className="rounded-lg border border-navy-700 bg-navy-900 p-4" aria-label="Engine settings">
      <h2 className="text-sm font-semibold text-ink-100">Business fit &amp; weights</h2>
      <p className="mt-1 text-xs text-ink-300">
        Weights are configuration, not immutable facts (FR-061) — they apply on the
        next Refresh. Fit categories are the categories the engine scores.
      </p>
      {settings.isLoading ? (
        <p className="mt-3 text-sm text-ink-300">Loading…</p>
      ) : (
        <div className="mt-3 grid grid-cols-2 gap-2 md:grid-cols-3">
          {Object.entries(current).map(([key, value]) => (
            <label key={key} className="text-xs text-ink-300">
              {FACTOR_LABELS[key] ?? key}
              <input
                className={`${inputClass} mt-1 w-full`}
                type="number"
                min={0}
                max={1}
                step={0.05}
                value={value}
                onChange={(event) => { setWeights({ ...current, [key]: Number(event.target.value) }); }
                }
                aria-label={`Weight for ${FACTOR_LABELS[key] ?? key}`}
              />
            </label>
          ))}
        </div>
      )}
      <ul className="mt-3 flex flex-wrap gap-2">
        {(settings.data?.fit_categories ?? []).map((category) => (
          <li
            key={category.slug}
            className="rounded-full border border-navy-600 bg-navy-800 px-3 py-1 text-xs text-ink-200"
          >
            {category.slug} · fit {String(category.fit)}
          </li>
        ))}
        {(settings.data?.fit_categories ?? []).length === 0 ? (
          <li className="text-xs text-ink-300">No fit categories yet — add one below.</li>
        ) : null}
      </ul>
      <div className="mt-3 flex flex-col gap-2 md:flex-row">
        <input
          className={inputClass}
          value={slug}
          onChange={(event) => { setSlug(event.target.value); }}
          placeholder="category slug (e.g. laptops)"
          aria-label="Fit category slug"
        />
        <input
          className={inputClass}
          value={fit}
          onChange={(event) => { setFit(event.target.value); }}
          placeholder="fit 0–1"
          aria-label="Fit value"
        />
        <button
          type="button"
          className={buttonClass}
          disabled={!slug || addCategory.isPending}
          onClick={() => { addCategory.mutate(); }}
        >
          Add category
        </button>
        <button
          type="button"
          className={buttonClass}
          disabled={save.isPending}
          onClick={() => { save.mutate(); }}
        >
          Save weights
        </button>
      </div>
      {actionError !== null ? (
        <p role="alert" className="mt-2 rounded border border-rose-700 bg-rose-900/40 p-2 text-xs text-rose-200">
          {actionError}
        </p>
      ) : null}
      {notice !== null ? (
        <p role="status" className="mt-2 rounded border border-navy-600 bg-navy-800/60 p-2 text-xs text-ink-200">
          {notice}
        </p>
      ) : null}
    </section>
  );
}

export function OpportunitiesPage() {
  const queryClient = useQueryClient();
  const [statusFilter, setStatusFilter] = useState("");
  const [actionError, setActionError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const opportunities = useQuery({
    queryKey: ["opportunities", statusFilter],
    queryFn: () =>
      opportunitiesApi.list(statusFilter ? { status: statusFilter } : {}),
  });
  const limitations = useQuery({
    queryKey: ["opportunity-limitations"],
    queryFn: () => opportunitiesApi.limitations(),
  });

  const refresh = useMutation({
    mutationFn: () => opportunitiesApi.refresh(),
    onSuccess: (outcome) => {
      setActionError(null);
      setNotice(
        `Refreshed: ${String(outcome.generated)} new, ${String(outcome.updated)} updated, ` +
          `${String(outcome.preserved)} review-protected, ${String(outcome.skipped_rejected)} rejected kept rejected.`,
      );
      void queryClient.invalidateQueries({ queryKey: ["opportunities"] });
    },
    onError: (error) => { setActionError(messageOf(error)); },
  });

  return (
    <div className="flex flex-col gap-6">
      <header className="mp-page-header">
        <div className="flex flex-col gap-3 md:flex-row md:items-start md:justify-between">
          <div className="min-w-0 flex-1">
            <p className="mp-page-eyebrow">Market intelligence workspace</p>
            <h1 className="mp-page-title">Product opportunities</h1>
            <p className="mp-page-subtitle">Prioritize assortment gaps using local competitor evidence, customer feedback, global signals, and retailer fit.</p>
          </div>
          <div className="flex gap-2">
            <button
              type="button"
              className="rounded-md border border-navy-600 px-3 py-1.5 text-sm text-ink-100 hover:bg-navy-800 disabled:opacity-50"
              onClick={() => {
                const rows = opportunities.data ?? [];
                const count = downloadCsv(
                  `marketpulse-opportunities-${new Date().toISOString().slice(0, 10)}.csv`,
                  [
                    { header: "Opportunity", value: (row: OpportunityRow) => row.display_name },
                    { header: "Category", value: (row: OpportunityRow) => row.category_slug },
                    { header: "Score", value: (row: OpportunityRow) => row.score.toFixed(2) },
                    { header: "Confidence", value: (row: OpportunityRow) => row.confidence.toFixed(2) },
                    { header: "Status", value: (row: OpportunityRow) => row.status },
                    { header: "Why", value: (row: OpportunityRow) => row.why },
                    { header: "Next validation", value: (row: OpportunityRow) => row.validate_next },
                    { header: "Owner notes", value: (row: OpportunityRow) => row.owner_notes ?? "" },
                  ],
                  rows,
                );
                pushToast(
                  count === 0
                    ? { title: "Nothing to export", description: "No opportunity candidates yet.", tone: "info" }
                    : { title: `Opportunities exported (${String(count)} rows)`, description: "The CSV download has started.", tone: "ok" },
                );
              }}
              disabled={(opportunities.data ?? []).length === 0}
              title="Download the shortlist as CSV"
            >
              Export CSV
            </button>
            <button
              type="button"
              className="rounded-md border border-navy-600 px-3 py-1.5 text-sm text-ink-100 hover:bg-navy-800 disabled:opacity-50"
              onClick={() => { refresh.mutate(); }}
              disabled={refresh.isPending}
            >
              Refresh opportunities
            </button>
          </div>
        </div>
        <p role="note" className="mt-4 max-w-4xl rounded-xl border border-navy-600 bg-navy-900/70 px-4 py-3 text-xs leading-relaxed text-ink-300">
          {limitations.data?.limitations ??
            "Scores are weighted assessments over available evidence, not forecasts. Confidence is separate from opportunity score. Profitability is not calculated because cost and margin data are not available in this release."}
        </p>
      </header>
      <AISummaryCard page="opportunities" title="Opportunities" payload={opportunities.data ?? null} />

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <StatCard label="Candidates" value={(opportunities.data ?? []).length} tone="gold" sub="reproducible factor scores" />
        <StatCard label="High score" value={(opportunities.data ?? []).filter((o) => o.score >= 7).length} tone="ok" sub="score 7.0 and above" />
        <StatCard label="High confidence" value={(opportunities.data ?? []).filter((o) => o.confidence >= 0.7).length} tone="info" sub="confidence 0.7 and above" />
        <StatCard label="In review" value={(opportunities.data ?? []).filter((o) => o.status !== "ready").length} tone="warn" sub="not yet marked ready" />
      </div>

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

      <section className="rounded-lg border border-navy-700 bg-navy-900 p-4" aria-label="Opportunity candidates">
        <div className="flex items-center justify-between gap-2">
          <h2 className="text-sm font-semibold text-ink-100">Candidates</h2>
          <select
            className="rounded-md border border-navy-600 bg-navy-800 px-2 py-1.5 text-xs text-ink-100"
            value={statusFilter}
            onChange={(event) => { setStatusFilter(event.target.value); }}
            aria-label="Status filter"
          >
            <option value="">all statuses</option>
            {STATUS_OPTIONS.map((option) => (
              <option key={option} value={option}>
                {option.replace("_", " ")}
              </option>
            ))}
          </select>
        </div>
        {opportunities.isLoading ? (
          <p className="mt-3 text-sm text-ink-300">Loading…</p>
        ) : (
          <ul className="mt-3 flex flex-col gap-3">
            {(opportunities.data ?? []).map((opportunity) => (
              <OpportunityCard key={opportunity.id} opportunity={opportunity} />
            ))}
            {(opportunities.data ?? []).length === 0 ? (
              <li className="text-sm text-ink-300">
                No candidates yet — add fit categories below, then Refresh.
              </li>
            ) : null}
          </ul>
        )}
      </section>

      <SettingsPanel />
    </div>
  );
}
