/**
 * Overview: the current organization and its workspaces, all REAL data from the
 * session-authenticated Phase 1 endpoints. Loading, empty and error states are
 * explicit — no mock data is ever rendered (Phase 2 exit gate).
 *
 * v10 redesign: constellation hero, animated KPI cards with icons, a real
 * radial source-health gauge, the severity of unread alerts, competitor-state
 * distribution chart, freshness meters and score bars for top opportunities.
 * Every number still comes from the same live endpoints.
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";

import { Button, TextField } from "../../components/ui/Controls";
import { Card, EmptyState, ErrorState, StatusBadge } from "../../components/ui/Feedback";
import { SkeletonCards } from "../../components/ui/Advanced";
import {
  IconActivity,
  IconAlert,
  IconBox,
  IconCheck,
  IconDatabase,
  IconPlug,
  IconSparkles,
  IconTarget,
  IconUsers,
  IconBell,
  IconGlobe,
  IconPulse,
  IconReport,
  IconScale,
  IconShield,
  IconTrending,
  IconUpload,
  IconVoice,
} from "../../components/ui/icons";
import {
  ChartCard,
  PageHero,
  RadialGauge,
  SectionReveal,
  StatCard,
  UsageBarChart,
  DistributionBarChart,
} from "../../components/ui/Wow";
import { opsApi, overviewApi, tenantApi, usageApi } from "../../lib/api";
import { formatDate, formatDateTime, messageOf } from "../../lib/format";

/** The right icon for each known business metric key (falls back to the box). */
function metricIcon(key: string): React.ReactNode {
  if (key.includes("product") || key.includes("catalog")) return <IconBox />;
  if (key.includes("competitor")) return <IconUsers />;
  if (key.includes("opportunit")) return <IconTarget />;
  if (key.includes("alert")) return <IconAlert />;
  if (key.includes("feedback") || key.includes("theme")) return <IconSparkles />;
  if (key.includes("trend") || key.includes("signal")) return <IconActivity />;
  if (key.includes("source") || key.includes("collection")) return <IconPlug />;
  return <IconDatabase />;
}

const FRESHNESS_TONE: Record<string, string> = {
  fresh: "#61c8a0",
  aging: "#e2b13c",
  stale: "#e5484d",
  empty: "#64748b",
};

const SEVERITY_CHIP: Record<string, string> = {
  high: "mp-chip mp-chip--bad",
  medium: "mp-chip mp-chip--warn",
  low: "mp-chip mp-chip--ok",
  info: "mp-chip",
};

/**
 * v10.3: every surface of the product, one arrow-click away from the command
 * center. Counts render ONLY when the same live endpoints already provide a
 * real number — a tile never shows an invented figure.
 */
const SURFACES: {
  to: string;
  name: string;
  hint: string;
  icon: React.ReactNode;
  countFrom: "products" | "competitors" | "sources" | "alerts" | "analystRuns" | null;
}[] = [
  { to: "/catalogue", name: "Catalogue", hint: "Products, categories, stock", icon: <IconBox />, countFrom: "products" },
  { to: "/competitors", name: "Competitors", hint: "Register, discovery, coverage", icon: <IconScale />, countFrom: "competitors" },
  { to: "/price-intelligence", name: "Price intelligence", hint: "Gaps, history, comparables", icon: <IconTrending />, countFrom: null },
  { to: "/trends", name: "Global trends", hint: "Signals, search interest, news", icon: <IconGlobe />, countFrom: null },
  { to: "/voice", name: "Customer voice", hint: "Feedback themes with evidence", icon: <IconVoice />, countFrom: null },
  { to: "/opportunities", name: "Opportunities", hint: "Scored demand gaps", icon: <IconTarget />, countFrom: null },
  { to: "/analyst", name: "AI Analyst", hint: "Ask anything with citations", icon: <IconSparkles />, countFrom: "analystRuns" },
  { to: "/notifications", name: "Notifications", hint: "Alerts, severity, rules", icon: <IconBell />, countFrom: "alerts" },
  { to: "/reports", name: "Reports", hint: "Saved evidence snapshots", icon: <IconReport />, countFrom: null },
  { to: "/sources", name: "Sources", hint: "Web, API and store connectors", icon: <IconPlug />, countFrom: "sources" },
  { to: "/monitoring", name: "Monitoring", hint: "Collection runs and health", icon: <IconActivity />, countFrom: null },
  { to: "/imports", name: "Import", hint: "Bulk catalogue upload", icon: <IconUpload />, countFrom: null },
  { to: "/members", name: "Members", hint: "Team, roles, access", icon: <IconUsers />, countFrom: null },
  { to: "/status", name: "System status", hint: "Platform health checks", icon: <IconShield />, countFrom: null },
];

/** The high-frequency actions, straight from the command center. */
const QUICK_ACTIONS = [
  { to: "/analyst", name: "Ask the AI Analyst", hint: "Cited answers about your data", icon: <IconSparkles /> },
  { to: "/competitors", name: "Discover competitors", hint: "Find and approve who to watch", icon: <IconScale /> },
  { to: "/sources", name: "Connect a source", hint: "Web, API or store sync", icon: <IconPlug /> },
  { to: "/imports", name: "Import catalogue", hint: "Bulk products from CSV", icon: <IconUpload /> },
  { to: "/notifications", name: "Review alerts", hint: "What needs attention now", icon: <IconAlert /> },
];

export function OverviewPage() {
  const organization = useQuery({
    queryKey: ["organization"],
    queryFn: ({ signal }) => tenantApi.currentOrganization(signal),
  });
  const workspaces = useQuery({
    queryKey: ["workspaces"],
    queryFn: ({ signal }) => tenantApi.workspaces(signal),
  });
  // v8 wow dashboard: the REAL platform snapshot (same endpoints Monitoring uses).
  const ops = useQuery({ queryKey: ["ops-overview"], queryFn: ({ signal }) => opsApi.overview(signal) });
  const usage = useQuery({ queryKey: ["usage"], queryFn: ({ signal }) => usageApi.summary(signal) });
  // §9.6 business dashboard: live tenant-scoped counts + freshness from /overview.
  const business = useQuery({
    queryKey: ["business-overview"],
    queryFn: ({ signal }) => overviewApi.business(signal),
    refetchInterval: 60_000,
  });
  const sourcesHealthy = Math.max(
    0,
    (ops.data?.sources_total ?? 0) - (ops.data?.sources_failing ?? 0),
  );
  const sourceHealthPct = ops.data && ops.data.sources_total > 0
    ? Math.round((sourcesHealthy / ops.data.sources_total) * 100)
    : 0;
  const usageRows = [
    { name: "Analyst runs", count: usage.data?.agent_runs_today ?? 0 },
    { name: "Workflows", count: usage.data?.workflow_runs_today ?? 0 },
    { name: "Web collections", count: usage.data?.web_collections_today ?? 0 },
    { name: "Reports", count: usage.data?.reports_today ?? 0 },
  ];
  const competitorStateRows = Object.entries(business.data?.competitor_states ?? {}).map(
    ([label, value]) => ({ label, value }),
  );
  const severityEntries = Object.entries(business.data?.alerts_by_severity ?? {});
  // v10.3: live counts for the surface bento — REAL numbers from the same
  // endpoints this page already uses; null means "no number", never a guess.
  const metricCount = (needle: string): number | null => {
    if (business.data === undefined) return null;
    const metric = business.data.metrics.find((entry) => entry.key.includes(needle));
    return metric ? metric.value : null;
  };
  const queryClient = useQueryClient();
  const [name, setName] = useState("");
  const [formMessage, setFormMessage] = useState<string | null>(null);

  const createWorkspace = useMutation({
    mutationFn: () => tenantApi.createWorkspace(name),
    onSuccess: async () => {
      setName("");
      setFormMessage(null);
      await queryClient.invalidateQueries({ queryKey: ["workspaces"] });
    },
    onError: (error: unknown) => {
      setFormMessage(messageOf(error));
    },
  });

  if (organization.isPending || workspaces.isPending) {
    return (
      <p role="status" className="p-8 text-sm text-ink-300">
        Loading your organization…
      </p>
    );
  }
  if (organization.isError) {
    return <ErrorState message={messageOf(organization.error)} onRetry={() => void organization.refetch()} />;
  }

  const org = organization.data;
  return (
    <div className="mx-auto max-w-none">
      <PageHero
        canvas
        kicker="Command center"
        title={org.display_name}
        subtitle={
          org.default_market !== null
            ? `Market ${org.default_market} · ${org.timezone} · ${org.base_currency}`
            : `${org.timezone} · ${org.base_currency}`
        }
        actions={
          <>
            <span className="mp-chip mp-chip--gold">Market intelligence workspace</span>
            {business.data !== undefined && (
              <span className="mp-chip" title={new Date(business.data.generated_at).toLocaleString()}>
                As of {formatDateTime(business.data.generated_at)}
              </span>
            )}
            {business.data !== undefined && business.data.unread_alerts > 0 && (
              <span className="mp-chip mp-chip--warn">
                {String(business.data.unread_alerts)} unread alert{business.data.unread_alerts === 1 ? "" : "s"}
              </span>
            )}
          </>
        }
      />

      {(usage.isError || ops.isError) && (
        <p role="alert" className="mt-4 rounded-md border border-rose-700 bg-rose-900/40 p-3 text-sm text-rose-200">
          Platform activity could not be fully loaded
          {usage.isError ? ` — usage: ${messageOf(usage.error)}` : ""}
          {ops.isError ? ` — sources: ${messageOf(ops.error)}` : ""}
        </p>
      )}

      {/* v10 KPI row: every number is REAL, from the tenant's own tables. */}
      <div className="mt-2 grid grid-cols-2 gap-3 lg:grid-cols-4">
        <StatCard label="Workspaces" value={workspaces.data?.length ?? 0} tone="gold" icon={<IconDatabase />} />
        <StatCard
          label="Healthy sources"
          value={sourcesHealthy}
          tone={sourcesHealthy > 0 ? "ok" : "warn"}
          icon={<IconPlug />}
          sub={ops.data ? `${String(ops.data.sources_total)} total · ${String(ops.data.sources_failing)} failing` : "loading…"}
        />
        <StatCard label="Analyst runs today" value={usage.data?.agent_runs_today ?? 0} tone="info" icon={<IconSparkles />} />
        <StatCard
          label="Background jobs today"
          value={usage.data?.workflow_runs_today ?? 0}
          tone="neutral"
          icon={<IconActivity />}
        />
      </div>

      {/* v10.3: command-center quick actions — one click to the five moves
          that matter most, every tile a real route. */}
      <section aria-label="Quick actions" className="mt-4">
        <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-5">
          {QUICK_ACTIONS.map((action) => (
            <Link key={action.to} to={action.to} className="mp-quick-action">
              <span className="mp-quick-action-icon">{action.icon}</span>
              <span className="min-w-0">
                <span className="mp-quick-action-title block">{action.name}</span>
                <span className="mp-quick-action-hint block">{action.hint}</span>
              </span>
            </Link>
          ))}
        </div>
      </section>

      {/* §9.6: the business dashboard — counts, register states, freshness. */}
      <section aria-label="Business overview">
      <SectionReveal className="mt-5" delay={0.05}>
        {business.isError ? (
          <ErrorState message={messageOf(business.error)} onRetry={() => void business.refetch()} />
        ) : business.isPending ? (
          <SkeletonCards count={3} />
        ) : (
          <>
            <div className="grid grid-cols-2 gap-3 lg:grid-cols-3 xl:grid-cols-6">
              {business.data.metrics.map((metric) => (
                <StatCard
                  key={metric.key}
                  label={metric.label}
                  value={metric.value}
                  sub={metric.detail}
                  icon={metricIcon(metric.key)}
                />
              ))}
            </div>

            <div className="mt-4 grid gap-4 lg:grid-cols-3">
              <ChartCard
                title="Platform activity today"
                subtitle="Live counts from your organization — analyst runs, workflow runs, web collections, reports"
                height={230}
              >
                <UsageBarChart data={usageRows} />
              </ChartCard>
              <Card className="flex flex-col">
                <h3 className="text-sm font-semibold text-ink-100">Source health</h3>
                <p className="mt-0.5 text-xs text-ink-400">Share of registered sources answering right now</p>
                <div className="mt-2 flex-1">
                  <RadialGauge
                    value={sourceHealthPct}
                    label="healthy"
                    tone={sourceHealthPct >= 80 ? "#61c8a0" : sourceHealthPct >= 50 ? "#e2b13c" : "#e5484d"}
                  />
                </div>
              </Card>
              <Card className="flex flex-col">
                <h3 className="text-sm font-semibold text-ink-100">Alerts by severity</h3>
                <p className="mt-0.5 text-xs text-ink-400">
                  Open alerts in your workspace{business.data.unread_alerts > 0 ? ` · ${String(business.data.unread_alerts)} unread` : ""}
                </p>
                {severityEntries.length === 0 ? (
                  <p className="mt-3 text-xs text-ink-400">
                    No open alerts. The monitoring loop writes one when a source fails or an anomaly lands.
                  </p>
                ) : (
                  <ul className="mt-3 space-y-2.5">
                    {severityEntries.map(([severity, count]) => (
                      <li key={severity} className="flex items-center justify-between gap-3">
                        <span className={SEVERITY_CHIP[severity] ?? "mp-chip"}>{severity}</span>
                        <span className="mp-meter w-32"><span style={{ width: `${String(Math.min(100, count * 12))}%` }} /></span>
                        <span className="text-sm font-semibold text-ink-100">{String(count)}</span>
                      </li>
                    ))}
                  </ul>
                )}
                <div className="mt-auto flex items-center gap-1.5 pt-3 text-[11px] text-ink-500">
                  <IconCheck size={13} /> Severity comes straight from the alerts table.
                </div>
              </Card>
            </div>

            <div className="mt-4 grid gap-4 lg:grid-cols-2">
              <Card>
                <h3 className="text-sm font-semibold text-ink-100">Competitor register</h3>
                {competitorStateRows.length === 0 ? (
                  <p className="mt-2 text-xs text-ink-400">
                    No competitors registered yet. Discover or add competitors to begin monitoring your market.
                  </p>
                ) : (
                  <>
                    <div className="mp-chart-glaze mt-3">
                      <ChartCard title="" height={170}>
                        <DistributionBarChart data={competitorStateRows} valueLabel="competitors" />
                      </ChartCard>
                    </div>
                    <p className="mt-2 text-[11px] text-ink-500">
                      Monitoring observations come only from approved competitors with an active source.
                    </p>
                  </>
                )}
              </Card>
              <Card>
                <h3 className="text-sm font-semibold text-ink-100">Data freshness</h3>
                <ul className="mt-3 space-y-3">
                  {business.data.freshness.map((row) => (
                    <li key={row.surface}>
                      <div className="flex items-center justify-between gap-2 text-xs">
                        <span className="text-ink-300 capitalize">
                          {row.surface.replaceAll("_", " ")}
                          <span className="ml-1 text-ink-500">({String(row.rows)} rows)</span>
                        </span>
                        <span className="text-ink-400">
                          {row.last_collected_at ? formatDateTime(row.last_collected_at) : row.freshness}
                        </span>
                      </div>
                      <div className="mt-1.5 flex items-center gap-2">
                        <span
                          className="mp-meter flex-1"
                          style={{ ["--mp-fresh" as string]: FRESHNESS_TONE[row.freshness] ?? "#64748b" }}
                        >
                          <span
                            style={{
                              width: row.freshness === "fresh" ? "100%" : row.freshness === "aging" ? "60%" : row.freshness === "stale" ? "28%" : "4%",
                              background: FRESHNESS_TONE[row.freshness] ?? "#64748b",
                            }}
                          />
                        </span>
                        <span className="w-12 text-right font-medium" style={{ color: FRESHNESS_TONE[row.freshness] ?? "#64748b" }}>
                          {row.freshness}
                        </span>
                      </div>
                    </li>
                  ))}
                </ul>
                <p className="mt-3 text-[11px] text-ink-500">{business.data.note}</p>
              </Card>
            </div>
            {business.data.top_opportunities.length > 0 ? (
              <Card className="mp-hairline mt-4">
                <div className="flex items-center justify-between">
                  <h3 className="text-sm font-semibold text-ink-100">Top opportunities by score</h3>
                  <span className="mp-chip mp-chip--gold">score · confidence · status</span>
                </div>
                <ul className="mt-3 space-y-3">
                  {business.data.top_opportunities.map((opportunity) => (
                    <li key={opportunity.id}>
                      <div className="flex items-center justify-between gap-2 text-xs">
                        <span className="font-medium text-ink-200">{opportunity.category_slug}</span>
                        <span className="text-ink-400">
                          score {opportunity.score.toFixed(1)} · confidence {opportunity.confidence} · {opportunity.status}
                        </span>
                      </div>
                      <span className="mp-meter mt-1.5 block">
                        <span style={{ width: `${String(Math.min(100, opportunity.score * 10))}%` }} />
                      </span>
                    </li>
                  ))}
                </ul>
              </Card>
            ) : null}
          </>
        )}
      </SectionReveal>
      </section>

      {/* v10.3: the integration bento — every surface of the product, one
          click from the command center, with live counts where they exist. */}
      <SectionReveal className="mt-8" delay={0.04}>
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <h2 className="flex items-center gap-2 text-lg font-semibold text-ink-50">
            <IconPulse /> Every surface, integrated
          </h2>
          <span className="mp-chip">Ctrl K opens the command palette</span>
        </div>
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4 xl:grid-cols-7">
          {SURFACES.map((surface) => {
            let count: number | null = null;
            if (surface.countFrom === "products") count = metricCount("product");
            else if (surface.countFrom === "competitors") count = metricCount("competitor");
            else if (surface.countFrom === "sources") count = ops.data?.sources_total ?? null;
            else if (surface.countFrom === "alerts") count = metricCount("alert");
            else if (surface.countFrom === "analystRuns") count = usage.data?.agent_runs_today ?? null;
            return (
              <Link key={surface.to} to={surface.to} className="mp-surface-tile">
                <span className="mp-surface-arrow" aria-hidden="true">→</span>
                <span className="flex items-center gap-2 text-ink-300" aria-hidden="true">{surface.icon}</span>
                <span className="mp-surface-name">{surface.name}</span>
                <span className="mp-surface-hint">{surface.hint}</span>
                {count !== null && (
                  <span className="mp-surface-count" aria-label={`${String(count)} records`}>
                    {String(count)}
                  </span>
                )}
              </Link>
            );
          })}
        </div>
      </SectionReveal>

      <SectionReveal className="mt-8" delay={0.08}>
        <h2 className="mb-3 flex items-center gap-2 text-lg font-semibold text-ink-50">
          <IconDatabase /> Workspaces
        </h2>
        {workspaces.isError ? (
          <ErrorState message={messageOf(workspaces.error)} onRetry={() => void workspaces.refetch()} />
        ) : workspaces.data.length === 0 ? (
          <EmptyState title="No workspaces yet" hint="Create your first workspace below to get started." />
        ) : (
          <div className="overflow-hidden rounded-card border border-navy-700">
            <table className="w-full text-left text-sm">
              <caption className="sr-only">Workspaces in this organization</caption>
              <thead className="bg-navy-850 text-ink-400">
                <tr>
                  <th scope="col" className="px-4 py-2 font-medium">Name</th>
                  <th scope="col" className="px-4 py-2 font-medium">Status</th>
                  <th scope="col" className="px-4 py-2 font-medium">Created</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-navy-700">
                {workspaces.data.map((workspace) => (
                  <tr key={workspace.id} className="transition-colors hover:bg-navy-850">
                    <td className="px-4 py-2 text-ink-50">{workspace.name}</td>
                    <td className="px-4 py-2">
                      <StatusBadge
                        tone={workspace.is_read_only ? "warn" : "ok"}
                        label={workspace.is_read_only ? "read-only" : "active"}
                      />
                    </td>
                    <td className="px-4 py-2 text-ink-400">{formatDate(workspace.created_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}

        <Card className="mt-6">
          <h3 className="font-medium text-ink-50">Create a workspace</h3>
          <form
            className="mt-3 flex flex-col gap-3 sm:flex-row sm:items-start"
            onSubmit={(event) => {
              event.preventDefault();
              createWorkspace.mutate();
            }}
          >
            <div className="flex-1">
              <TextField
                id="workspace-name"
                label="Workspace name"
                value={name}
                onChange={(event) => {
                  setName(event.target.value);
                }}
                maxLength={100}
                required
              />
            </div>
            <div className="sm:pt-6">
              <Button type="submit" disabled={name.trim() === "" || createWorkspace.isPending}>
                {createWorkspace.isPending ? "Creating…" : "Create"}
              </Button>
            </div>
          </form>
          {formMessage !== null && (
            <p role="alert" className="mt-2 text-sm text-status-error">
              {formMessage}
            </p>
          )}
        </Card>
      </SectionReveal>
    </div>
  );
}
