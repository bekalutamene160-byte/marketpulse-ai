/**
 * The Monitoring center (Phase 13, §13.9 + §16.4): platform health, workflow
 * runs with the admin replay control, today's usage, and the audit history.
 * READ-ONLY except replay (owner/admin; §9.1: only failed runs, audited).
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import {
  ApiError,
  auditApi,
  opsApi,
  usageApi,
  workflowApi,
  type HealthCheckRow,
  type WorkflowRunRow,
} from "../../lib/api";
import { UsageBarChart, StatCard } from "../../components/ui/Wow";
import { PageIntro } from "../../components/research";
import { AISummaryCard } from "../../components/AISummaryCard";

function ErrorCard({ error }: { error: unknown }) {
  const apiError = error instanceof ApiError ? error : null;
  return (
    <p role="alert" className="rounded-md border border-rose-800 bg-rose-900/30 px-3 py-2 text-sm text-rose-200">
      {apiError ? `${apiError.code}: ${apiError.message}` : "Something went wrong. Please try again."}
    </p>
  );
}

function Stat({ label, value, tone }: { label: string; value: string | number; tone?: string | undefined }) {
  return (
    <div className="rounded-lg border border-navy-700 bg-navy-900/60 px-3 py-2">
      <p className="text-xs uppercase tracking-wide text-ink-400">{label}</p>
      <p className={`text-lg font-semibold ${tone ?? "text-ink-100"}`}>{value}</p>
    </div>
  );
}

function RunDetail({ runId }: { runId: string }) {
  const detail = useQuery({ queryKey: ["workflows", runId], queryFn: () => workflowApi.detail(runId) });
  if (detail.isLoading) return <p className="text-xs text-ink-300">Loading steps…</p>;
  if (detail.isError) return <ErrorCard error={detail.error} />;
  if (detail.data === undefined) return null;
  return (
    <div className="mt-2 rounded border border-navy-800 bg-navy-950/60 p-2 text-xs text-ink-200">
      {detail.data.steps.length === 0 ? (
        <p>No steps recorded for this run kind.</p>
      ) : (
        <ul className="space-y-1">
          {detail.data.steps.map((step) => (
            <li key={step.step_index}>
              Step {step.step_index + 1} <span className="text-ink-300">{step.step_name}</span> —{" "}
              {step.status}
              {step.error_code ? ` (${step.error_code})` : ""}
              {step.error_message ? `: ${step.error_message}` : ""}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

const STATUS_TONE: Record<HealthCheckRow["status"], string> = {
  ok: "border-emerald-700 bg-emerald-900/20 text-emerald-300",
  warn: "border-amber-700 bg-amber-900/20 text-amber-300",
  fail: "border-rose-700 bg-rose-900/20 text-rose-300",
};

const STATUS_LABEL: Record<HealthCheckRow["status"], string> = {
  ok: "OK",
  warn: "Attention",
  fail: "Broken",
};

/**
 * v7 System status (GET /ops/health-report): every row says WHAT it watches,
 * WHAT the current state means, and WHAT TO DO — plain language first, numbers
 * second. This is the answer to "something is broken, now what?" and mirrors
 * the observability dashboards of the agent platforms (traces explained, not
 * just counted).
 */
function SystemStatusSection() {
  const health = useQuery({ queryKey: ["ops-health"], queryFn: () => opsApi.healthReport(), refetchInterval: 60_000 });
  return (
    <section className="rounded-lg border border-navy-700 bg-navy-900/60 p-3">
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="text-sm font-semibold text-ink-100">System status</h2>
        <span className="text-xs text-ink-400">what is broken, why, and what to do — refreshed every minute</span>
      </div>
      {health.isLoading ? (
        <p className="mt-2 text-sm text-ink-300">Checking the system…</p>
      ) : health.isError ? (
        <div className="mt-2"><ErrorCard error={health.error} /></div>
      ) : (
        <ul className="mt-2 space-y-2">
          {(health.data?.checks ?? []).map((check) => (
            <li key={check.id} className={`rounded-md border px-3 py-2 ${STATUS_TONE[check.status]}`}>
              <div className="flex flex-wrap items-center gap-2">
                <span className={`rounded px-2 py-0.5 text-[11px] font-semibold uppercase tracking-wide ${STATUS_TONE[check.status]}`}>
                  {STATUS_LABEL[check.status]}
                </span>
                <span className="text-sm font-medium text-ink-100">{check.title}</span>
                <span className="ml-auto text-xs text-ink-400">{check.detail}</span>
              </div>
              <p className="mt-1 text-xs text-ink-200">{check.what_it_means}</p>
              {check.status !== "ok" ? (
                <p className="mt-1 text-xs font-medium text-gold-300">Do this: {check.what_to_do}</p>
              ) : null}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

/** v7: the AI analyst's last-24h scoreboard — grounded answers, abstentions as guardrail successes. */
function AnalystSection() {
  const health = useQuery({ queryKey: ["ops-health"], queryFn: () => opsApi.healthReport() });
  const agent = health.data?.agent;
  return (
    <section className="rounded-lg border border-navy-700 bg-navy-900/60 p-3">
      <h2 className="text-sm font-semibold text-ink-100">AI analyst (last 24 h)</h2>
      {agent === undefined ? (
        <p className="mt-2 text-sm text-ink-300">Loading analyst stats…</p>
      ) : (
        <div className="mt-2 grid grid-cols-3 gap-2 sm:grid-cols-6">
          <Stat label="Runs" value={agent.runs} />
          <Stat label="Succeeded" value={agent.succeeded} tone="text-emerald-300" />
          <Stat label="Failed" value={agent.failed} tone={agent.failed > 0 ? "text-rose-300" : undefined} />
          <Stat label="Abstained" value={agent.abstained} tone="text-sky-300" />
          <Stat label="Avg latency" value={agent.avg_latency_ms === null ? "—" : `${String(agent.avg_latency_ms)} ms`} />
          <Stat label="Tokens" value={agent.tokens} />
        </div>
      )}
      <p className="mt-2 text-xs text-ink-400">
        Every answer is grounded with citations and can abstain when evidence is missing — an abstention is the
        guardrail working, not a failure.
      </p>
    </section>
  );
}

function RunsSection() {
  const queryClient = useQueryClient();
  const [statusFilter, setStatusFilter] = useState("");
  const [expanded, setExpanded] = useState<string | null>(null);
  const runs = useQuery({
    queryKey: ["workflows", statusFilter],
    queryFn: () => workflowApi.list(statusFilter ? { status: statusFilter, limit: 30 } : { limit: 30 }),
  });
  const replay = useMutation({
    mutationFn: (id: string) => workflowApi.replay(id),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["workflows"] });
    },
  });

  return (
    <section className="rounded-lg border border-navy-700 bg-navy-900/60 p-3">
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="text-sm font-semibold text-ink-100">Workflow runs</h2>
        <select
          aria-label="Filter runs by status"
          className="ml-auto rounded border border-navy-600 bg-navy-800 px-2 py-1 text-xs text-ink-100"
          value={statusFilter}
          onChange={(event) => {
            setStatusFilter(event.target.value);
          }}
        >
          <option value="">All statuses</option>
          <option value="queued">Queued</option>
          <option value="running">Running</option>
          <option value="succeeded">Succeeded</option>
          <option value="failed">Failed</option>
          <option value="cancelled">Cancelled</option>
        </select>
      </div>
      {replay.isError ? <div className="mt-2"><ErrorCard error={replay.error} /></div> : null}
      {runs.isLoading ? (
        <p className="mt-2 text-sm text-ink-300">Loading runs…</p>
      ) : (runs.data ?? []).length === 0 ? (
        <p className="mt-2 text-sm text-ink-300">No workflow runs yet.</p>
      ) : (
        <ul className="mt-2 divide-y divide-navy-800 text-sm">
          {(runs.data ?? []).map((run: WorkflowRunRow) => (
            <li key={run.id} className="py-2">
              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  className="text-ink-200 hover:text-ink-50"
                  onClick={() => {
                    setExpanded(expanded === run.id ? null : run.id);
                  }}
                >
                  {expanded === run.id ? "▾" : "▸"} {run.run_kind}
                </button>
                <span className="rounded bg-navy-800 px-2 py-0.5 text-[11px] uppercase text-ink-300">
                  {run.status}
                </span>
                <span className="text-xs text-ink-400">
                  attempt {run.attempts}/{run.max_attempts} · queued {run.queued_at.slice(0, 16).replace("T", " ")}
                </span>
                {run.error_code ? <span className="text-xs text-rose-300">{run.error_code}</span> : null}
                {run.status === "failed" ? (
                  <button
                    type="button"
                    className="ml-auto rounded border border-gold-500 px-2 py-1 text-xs text-gold-300 hover:bg-navy-800 disabled:opacity-60"
                    disabled={replay.isPending}
                    onClick={() => {
                      replay.mutate(run.id);
                    }}
                  >
                    Replay
                  </button>
                ) : null}
              </div>
              {expanded === run.id ? <RunDetail runId={run.id} /> : null}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

function AuditSection() {
  const [prefix, setPrefix] = useState("");
  const events = useQuery({
    queryKey: ["audit", prefix],
    queryFn: () => auditApi.list({ action_prefix: prefix || undefined, limit: 30 }),
  });
  return (
    <section className="rounded-lg border border-navy-700 bg-navy-900/60 p-3">
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="text-sm font-semibold text-ink-100">Audit history</h2>
        <input
          aria-label="Filter audit events by action prefix"
          className="ml-auto rounded border border-navy-600 bg-navy-800 px-2 py-1 text-xs text-ink-100"
          placeholder="action prefix (e.g. report.)"
          value={prefix}
          onChange={(event) => {
            setPrefix(event.target.value);
          }}
        />
      </div>
      {events.isLoading ? (
        <p className="mt-2 text-sm text-ink-300">Loading audit history…</p>
      ) : (events.data ?? []).length === 0 ? (
        <p className="mt-2 text-sm text-ink-300">No audit events match.</p>
      ) : (
        <div className="mt-2 overflow-x-auto">
          <table className="w-full text-left text-xs text-ink-200">
            <thead>
              <tr className="text-ink-300">
                <th className="pr-3 pb-1 font-medium">When</th>
                <th className="pr-3 pb-1 font-medium">Action</th>
                <th className="pr-3 pb-1 font-medium">Entity</th>
                <th className="pb-1 font-medium">Actor</th>
              </tr>
            </thead>
            <tbody>
              {(events.data ?? []).map((event) => (
                <tr key={event.id} className="border-t border-navy-800">
                  <td className="pr-3 py-1">{event.occurred_at.slice(0, 19).replace("T", " ")}</td>
                  <td className="pr-3 py-1">{event.action}</td>
                  <td className="pr-3 py-1">
                    {event.entity_type} {event.entity_id.slice(0, 8)}
                  </td>
                  <td className="py-1">{event.actor_user_id ? event.actor_user_id.slice(0, 8) : "system"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

function ProviderHealthSection() {
  const health = useQuery({
    queryKey: ["provider-health"],
    queryFn: ({ signal }) => opsApi.providerHealth(signal),
    refetchInterval: 30_000,
  });
  const rows = health.data?.providers ?? [];
  const stateTone: Record<string, string> = {
    ok: "text-emerald-300",
    degraded: "text-amber-300",
    failing: "text-rose-300",
    unknown: "text-ink-400",
  };
  return (
    <section className="rounded-lg border border-navy-700 bg-navy-900/60 p-3" aria-label="Research provider health">
      <h2 className="text-sm font-semibold text-ink-100">Research provider health</h2>
      <p className="mt-1 text-xs text-ink-400">
        Which free research providers answered recently — and, when one did not, why. A failing provider never blocks the others; discovery merges whatever answers.
      </p>
      {health.isError ? (
        <div className="mt-2"><ErrorCard error={health.error} /></div>
      ) : rows.length === 0 ? (
        <p className="mt-2 text-xs text-ink-400">
          No provider calls recorded yet in this process. Run a discovery search on the Competitors, Trends, or Customer Voice page and return here.
        </p>
      ) : (
        <div className="mt-2 overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead>
              <tr className="text-ink-400">
                <th className="py-1 pr-3">Provider</th>
                <th className="py-1 pr-3">State</th>
                <th className="py-1 pr-3">Success rate</th>
                <th className="py-1 pr-3">Last success</th>
                <th className="py-1 pr-3">Last failure</th>
                <th className="py-1">Why</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <tr key={row.provider} className="border-t border-navy-800">
                  <td className="py-1.5 pr-3 font-medium text-ink-100">{row.provider}</td>
                  <td className={`py-1.5 pr-3 font-medium ${stateTone[row.state] ?? "text-ink-400"}`}>{row.state}</td>
                  <td className="py-1.5 pr-3">
                    {row.success_rate === null ? "—" : `${row.success_rate.toFixed(0)}% (${String(row.successes)}/${String(row.attempts)})`}
                  </td>
                  <td className="py-1.5 pr-3 text-ink-300">{row.last_success_at ?? "never"}</td>
                  <td className="py-1.5 pr-3 text-ink-300">{row.last_failure_at ?? "never"}</td>
                  <td className="py-1.5 text-ink-400">{row.last_error_category ?? "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

export function MonitoringPage() {
  const overview = useQuery({ queryKey: ["ops-overview"], queryFn: () => opsApi.overview(), refetchInterval: 30_000 });
  const usage = useQuery({ queryKey: ["usage"], queryFn: () => usageApi.summary() });
  const workerLease = (overview.data?.leases ?? []).find((lease) => lease.name === "outbox_dispatcher");

  return (
    <div className="mx-auto max-w-4xl space-y-4">
      <PageIntro
        title="Operations & monitoring"
        subtitle="Inspect worker health, queued work, failed runs, usage, and audit history from persisted operational records."
        note="This view reports recorded system state, not a guarantee that every external service is currently reachable."
      />
      <AISummaryCard page="monitoring" title="Monitoring" payload={overview.data ?? null} />

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <StatCard label="Sources watched" value={overview.data?.sources_total ?? 0} tone="gold" sub={`${String(overview.data?.due_sources ?? 0)} due for collection now`} />
        <StatCard label="Failing" value={overview.data?.sources_failing ?? 0} tone={(overview.data?.sources_failing ?? 0) > 0 ? "fail" : "ok"} sub={`${String(overview.data?.sources_stale ?? 0)} stale · ${String(overview.data?.sources_never_synced ?? 0)} never synced`} />
        <StatCard label="Outbox queue" value={overview.data?.pending_outbox ?? 0} tone="info" sub={`${String(overview.data?.failed_outbox ?? 0)} failed deliveries`} />
        <StatCard label="Run statuses" value={Object.keys(overview.data?.runs_by_status ?? {}).length} tone="neutral" sub="see the workflow breakdown below" />
      </div>

      {overview.isError ? <ErrorCard error={overview.error} /> : null}
      <section className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        <Stat
          label="Worker"
          value={workerLease ? (workerLease.fresh ? "Live" : "Stale") : "No lease"}
          tone={workerLease?.fresh ? "text-emerald-300" : "text-amber-300"}
        />
        <Stat label="Pending outbox" value={overview.data?.pending_outbox ?? "—"} />
        <Stat
          label="Failed runs"
          value={overview.data?.runs_by_status.failed ?? 0}
          tone={(overview.data?.runs_by_status.failed ?? 0) > 0 ? "text-rose-300" : undefined}
        />
        <Stat label="Due sources" value={overview.data?.due_sources ?? "—"} />
        <Stat label="Sources" value={overview.data?.sources_total ?? "—"} />
        <Stat label="Never synced" value={overview.data?.sources_never_synced ?? "—"} />
        <Stat
          label="Failing sources"
          value={overview.data?.sources_failing ?? "—"}
          tone={(overview.data?.sources_failing ?? 0) > 0 ? "text-rose-300" : undefined}
        />
        <Stat label="Stale (>48h)" value={overview.data?.sources_stale ?? "—"} />
      </section>

      <SystemStatusSection />
      <ProviderHealthSection />
      <AnalystSection />

      <section className="rounded-lg border border-navy-700 bg-navy-900/60 p-3">
        <h2 className="text-sm font-semibold text-ink-100">Usage today</h2>
        {usage.isError ? (
          <div className="mt-2"><ErrorCard error={usage.error} /></div>
        ) : (
          <>
          <div className="mt-3">
            <UsageBarChart
              data={[
                { name: "Analyst runs", count: usage.data?.agent_runs_today ?? 0 },
                { name: "Workflows", count: usage.data?.workflow_runs_today ?? 0 },
                { name: "Collections", count: usage.data?.web_collections_today ?? 0 },
                { name: "Reports", count: usage.data?.reports_today ?? 0 },
              ]}
            />
          </div>
          <div className="mt-2 grid grid-cols-2 gap-2 sm:grid-cols-5">
            <Stat label="Analyst runs" value={usage.data?.agent_runs_today ?? "—"} />
            <Stat label="Workflow runs" value={usage.data?.workflow_runs_today ?? "—"} />
            <Stat label="Collections" value={usage.data?.web_collections_today ?? "—"} />
            <Stat label="Reports" value={usage.data?.reports_today ?? "—"} />
            <Stat
              label="Analyst quota left"
              value={
                usage.data?.analyst_quota_remaining === null || usage.data?.analyst_quota_remaining === undefined
                  ? "Unlimited"
                  : usage.data.analyst_quota_remaining
              }
            />
          </div>
          </>
        )}
      </section>

      <RunsSection />
      <AuditSection />
    </div>
  );
}
