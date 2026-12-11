"""The monitoring-center use cases (Phase 13, blueprint §13.9 + §16.4 + §19.5).

``OpsService`` is the read-side of the monitoring center — it answers two
owner questions the §20 exit gate demands ("understand data freshness/failure",
"audit important changes") and the §16.4 cost-control story:

- **overview**: one snapshot of platform health — the outbox backlog, the
  workflow-run counters, the scheduler-lease freshness (a fresh lease means a
  live worker; a stale one means runs will sit queued), and the source fleet's
  freshness/failure state (never-synced and failing counts). READ-ONLY: the
  monitor never mutates what it watches.
- **usage**: today's per-tenant counters plus the configured analyst daily
  quota and what remains of it. A ``None`` quota means unlimited (the shipped
  default — cost control is available, not forced).

The workflow REPLAY control (§9.1) lives on ``WorkflowService.replay`` — the
one operational WRITE this phase adds — because it is a workflow decision, not
a health read.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta

from marketpulse.application.ports.ops import (
    HealthReader,
    OpsOverview,
    OpsReader,
    UsageReader,
)
from marketpulse.core.clock import Clock
from marketpulse.core.tenancy import TenantContext

_PROBE_TITLES = {
    "database": (
        "Database (Neon PostgreSQL)",
        "Every table — products, prices, alerts, runs — lives here.",
    ),
    "redis": (
        "Worker queue (Redis)",
        "The job queue the worker drains for scheduled collection and notifications.",
    ),
}


class OpsService:
    """The §13.9 monitoring center's read models."""

    def __init__(
        self,
        *,
        ops: OpsReader,
        usage: UsageReader,
        clock: Clock,
        health: HealthReader | None = None,
    ) -> None:
        self._ops = ops
        self._usage = usage
        self._clock = clock
        self._health = health

    def overview(self, ctx: TenantContext) -> OpsOverview:
        """Platform health for the caller's tenant (§13.9, §19.3)."""
        return self._ops.overview(ctx.organization_id, self._clock.utcnow())

    def usage(self, ctx: TenantContext, *, analyst_daily_quota: int | None) -> dict[str, object]:
        """Today's usage counters + the quota position (§16.4, §19.5)."""
        counts = self._usage.usage(ctx.organization_id, self._start_of_day())
        remaining = (
            max(0, analyst_daily_quota - counts.agent_runs)
            if analyst_daily_quota is not None
            else None
        )
        return {
            "generated_at": self._clock.utcnow(),
            "agent_runs_today": counts.agent_runs,
            "workflow_runs_today": counts.workflow_runs,
            "web_collections_today": counts.web_collections,
            "reports_today": counts.reports,
            "analyst_daily_quota": analyst_daily_quota,
            "analyst_quota_remaining": remaining,
        }

    def _start_of_day(self) -> datetime:
        now = self._clock.utcnow()
        return now.replace(hour=0, minute=0, second=0, microsecond=0)

    def health_report(
        self, ctx: TenantContext, probe_status: Mapping[str, str]
    ) -> dict[str, object]:
        """v7: the plain-language system status behind GET /ops/health-report.

        The research pattern (Langfuse/LangSmith-style observability) this
        implements: a dashboard that does not just show numbers but says, for
        every row, WHAT IT MEANS and WHAT TO DO — so an owner seeing "something
        is broken" gets an answer, not a mystery. Probe rows (database, redis)
        come from the readiness probes keyed by probe name; the rest is composed
        from the tenant's own 24h signals. Each row: status ok/warn/fail,
        human title, what_it_means, what_to_do, detail.
        """
        now = self._clock.utcnow()
        since = now - timedelta(hours=24)
        overview = self._ops.overview(ctx.organization_id, now)
        signals = self._health.signals(ctx.organization_id, since) if self._health else None
        checks: list[dict[str, str]] = []

        def _row(
            check_id: str,
            status: str,
            title: str,
            means: str,
            todo: str,
            detail: str,
        ) -> None:
            checks.append(
                {
                    "id": check_id,
                    "status": status,
                    "title": title,
                    "what_it_means": means,
                    "what_to_do": todo,
                    "detail": detail,
                }
            )

        for probe_name in ("database", "redis"):
            title, means = _PROBE_TITLES[probe_name]
            status = probe_status.get(probe_name, "failed")
            if status == "ok":
                _row(
                    probe_name,
                    "ok",
                    title,
                    means,
                    "Nothing to do — it is responding normally.",
                    "reachable",
                )
            elif status == "not_configured":
                _row(
                    probe_name,
                    "warn",
                    title,
                    f"{means} It is NOT configured right now.",
                    "Set the connection string in backend/.env "
                    "(MP_DATABASE_URL / MP_REDIS_URL) and restart the API.",
                    "not configured",
                )
            else:
                _row(
                    probe_name,
                    "fail",
                    title,
                    f"{means} It is UNREACHABLE right now.",
                    "Check your internet connection and the provider console (Neon / Upstash). "
                    "Reads of stored data will fail until it is back.",
                    "unreachable",
                )

        fresh_lease = any(lease.fresh for lease in overview.leases)
        if fresh_lease:
            _row(
                "worker",
                "ok",
                "Background worker",
                "A worker holds a fresh scheduler lease — scheduled web collection, "
                "API reconciliation and notification delivery are live.",
                "Nothing to do — the heartbeat is fresh.",
                f"{len(overview.leases)} lease(s) tracked",
            )
        else:
            _row(
                "worker",
                "warn",
                "Background worker",
                "No worker holds a fresh lease, so NOTHING is collecting prices "
                "or delivering notifications right now.",
                "Restart the worker: run .\\start_demo.cmd again "
                "(or 'uv run python -m marketpulse.worker' in backend/).",
                "no fresh lease",
            )

        workflow_total = signals.workflow_total_24h if signals else 0
        workflow_failed = signals.workflow_failed_24h if signals else 0
        if workflow_total == 0:
            _row(
                "workflows",
                "ok",
                "Background jobs (last 24 h)",
                "Workflow runs are the background jobs: web collection, "
                "API reconciliation, alerting, reports.",
                "Nothing ran in the last 24 h — trigger a sync from Sources "
                "to see the pipeline live.",
                "0 runs",
            )
        elif workflow_failed == 0:
            _row(
                "workflows",
                "ok",
                "Background jobs (last 24 h)",
                "All background jobs succeeded in the last 24 h.",
                "Nothing to do.",
                f"{workflow_total} run(s), 0 failed",
            )
        elif workflow_failed <= 3:
            _row(
                "workflows",
                "warn",
                "Background jobs (last 24 h)",
                f"{workflow_failed} of {workflow_total} background jobs failed in the last 24 h. "
                "Transient network blips retry automatically, so a few failures "
                "usually mean a source is unreachable.",
                "Open Workflows to see each failed run's error; "
                "use Replay on the one you want retried.",
                f"{workflow_failed}/{workflow_total} failed",
            )
        else:
            _row(
                "workflows",
                "fail",
                "Background jobs (last 24 h)",
                f"{workflow_failed} of {workflow_total} background jobs failed in the last 24 h — "
                "a source or dependency is consistently broken.",
                "Open Workflows, sort by failed, and check the failing source's detail page "
                "(its last_sync_error_code names the cause).",
                f"{workflow_failed}/{workflow_total} failed",
            )

        if overview.sources_failing > 0:
            _row(
                "sources",
                "warn",
                "Source fleet",
                f"{overview.sources_failing} source(s) are in a failure streak and "
                f"{overview.sources_never_synced} have never synced. "
                "Failed sources stop feeding price history and alerts.",
                "Open Sources, find the ones marked failing, and use Inspect to see what broke; "
                "pause sources you no longer need.",
                f"{overview.sources_failing} failing, "
                f"{overview.sources_never_synced} never synced, "
                f"{overview.sources_total} total",
            )
        else:
            _row(
                "sources",
                "ok",
                "Source fleet",
                f"All {overview.sources_total} connected source(s) are healthy; "
                "nothing is in a failure streak.",
                "Nothing to do.",
                f"{overview.sources_total} total, {overview.sources_never_synced} never synced",
            )

        rejected = signals.webhook_rejected_24h if signals else 0
        if rejected > 0:
            _row(
                "webhooks",
                "fail",
                "Store webhook deliveries",
                f"{rejected} store delivery/receipt(s) were rejected in the last 24 h. "
                "The usual cause: the webhook secret was pasted wrong or rotated, "
                "so the HMAC signature check failed.",
                "Open Sources > the store's detail, rotate the webhook secret if needed, "
                "and re-register the delivery URL + secret in the store's admin.",
                f"{rejected} rejected",
            )
        else:
            _row(
                "webhooks",
                "ok",
                "Store webhook deliveries",
                "No webhook deliveries were rejected in the last 24 h — "
                "signatures verify and events are accepted.",
                "Nothing to do.",
                "0 rejected",
            )

        pending, failed_outbox = overview.pending_outbox, overview.failed_outbox
        if failed_outbox > 0 or pending > 100:
            _row(
                "outbox",
                "fail" if failed_outbox > 0 else "warn",
                "Event outbox",
                "The outbox is the durable queue between API and worker; "
                "failed events mean a consumer could not process them.",
                "Failed outbox events need attention: check the worker log for the consumer error, "
                "then replay the workflow that produced them.",
                f"{pending} pending, {failed_outbox} failed",
            )
        else:
            _row(
                "outbox",
                "ok",
                "Event outbox",
                "The durable event queue between API and worker is draining normally.",
                "Nothing to do.",
                f"{pending} pending, {failed_outbox} failed",
            )

        agent = signals.agent if signals else None
        if agent is not None:
            if agent.runs == 0:
                agent_status = "ok"
                agent_todo = (
                    "No analyst runs in the last 24 h — ask the Analyst a question to see it live."
                )
            elif agent.failed > max(1, agent.runs // 3):
                agent_status, agent_todo = (
                    "fail",
                    "Most analyst runs are failing — check the provider configuration "
                    "(MP_LLM_* settings) and the run's error_code on the conversation page.",
                )
            else:
                agent_status = "ok"
                agent_todo = "The analyst is answering with citations and guardrails active."
            _row(
                "agent",
                agent_status,
                "AI analyst (last 24 h)",
                "Every analyst answer is grounded with citations and can abstain "
                "when evidence is missing (a guardrail success).",
                agent_todo,
                f"{agent.runs} run(s): {agent.succeeded} succeeded, "
                f"{agent.failed} failed, {agent.abstained} abstained"
                + (f", avg {agent.avg_latency_ms} ms, {agent.tokens} tokens" if agent.runs else ""),
            )

        return {
            "generated_at": now,
            "checks": checks,
            "agent": {
                "runs": agent.runs if agent else 0,
                "succeeded": agent.succeeded if agent else 0,
                "failed": agent.failed if agent else 0,
                "abstained": agent.abstained if agent else 0,
                "avg_latency_ms": agent.avg_latency_ms if agent else None,
                "tokens": agent.tokens if agent else 0,
            },
        }
