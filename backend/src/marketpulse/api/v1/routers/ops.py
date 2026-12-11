"""Monitoring center API (Phase 13, blueprint §13.9 + §14's admin/ops + §16.4).

- ``GET /ops/overview`` — the platform-health snapshot (owner/admin): the
  outbox backlog, workflow-run counters, scheduler-lease freshness (the worker
  heartbeat) and the source fleet's freshness/failure state. READ-ONLY: the
  monitor never mutates what it watches.
- ``GET /ops/health-report`` (v7) — the SAME signals as plain-language rows:
  every check carries status + what_it_means + what_to_do, so an owner who
  sees "something is broken" gets an answer instead of a mystery (the
  Langfuse/LangSmith observability pattern: dashboards that explain).
- ``GET /usage/summary`` — today's per-tenant counters plus the configured
  analyst daily quota and what remains of it (member+; cost visibility is not
  a secret).

The workflow REPLAY control lives on the workflows router (it is a workflow
decision, not a health read); pause/resume of connections already live on the
sources router. Audit history continues to be served by ``/audit-events``.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, cast

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict
from starlette.concurrency import run_in_threadpool

from marketpulse.api.deps import (
    OpsServiceDep,
    ReadinessDep,
    SettingsDep,
    TenantContextDep,
    WriteRoleDep,
    require_write_role,
)
from marketpulse.application.ports.ops import OpsOverview

router = APIRouter(tags=["ops"])


class LeaseViewResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    name: str
    owner: str
    lease_until: datetime
    fresh: bool


class OpsOverviewResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    generated_at: datetime
    pending_outbox: int
    failed_outbox: int
    runs_by_status: dict[str, int]
    due_sources: int
    sources_total: int
    sources_never_synced: int
    sources_failing: int
    sources_stale: int
    leases: list[LeaseViewResponse]


class UsageSummaryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    generated_at: datetime
    agent_runs_today: int
    workflow_runs_today: int
    web_collections_today: int
    reports_today: int
    analyst_daily_quota: int | None
    analyst_quota_remaining: int | None


@router.get("/ops/overview", response_model=OpsOverviewResponse)
def ops_overview(
    ctx: TenantContextDep,
    svc: OpsServiceDep,
    role: WriteRoleDep,
) -> OpsOverviewResponse:
    """§13.9's monitoring snapshot (owner/admin only; read-only)."""
    require_write_role(role)
    overview: OpsOverview = svc.overview(ctx)
    return OpsOverviewResponse(
        generated_at=overview.generated_at,
        pending_outbox=overview.pending_outbox,
        failed_outbox=overview.failed_outbox,
        runs_by_status=dict(overview.runs_by_status),
        due_sources=overview.due_sources,
        sources_total=overview.sources_total,
        sources_never_synced=overview.sources_never_synced,
        sources_failing=overview.sources_failing,
        sources_stale=overview.sources_stale,
        leases=[
            LeaseViewResponse(
                name=lease.name, owner=lease.owner, lease_until=lease.lease_until, fresh=lease.fresh
            )
            for lease in overview.leases
        ],
    )


@router.get("/usage/summary", response_model=UsageSummaryResponse)
def usage_summary(
    ctx: TenantContextDep, svc: OpsServiceDep, settings: SettingsDep
) -> UsageSummaryResponse:
    """§16.4's cost story: today's counters + the quota position (member+)."""
    quota: int | None = settings.analyst_daily_run_quota
    data: dict[str, Any] = svc.usage(ctx, analyst_daily_quota=quota)
    return UsageSummaryResponse(**data)


class HealthCheckResponse(BaseModel):
    """One plain-language system-status row (v7).

    status: ok | warn | fail. what_it_means/what_to_do are written for the
    owner, not the engineer — the answer to "something is broken, now what?".
    """

    id: str
    status: str
    title: str
    what_it_means: str
    what_to_do: str
    detail: str


class AgentStatsResponse(BaseModel):
    """The AI analyst's last-24h scoreboard (v7 observability panel)."""

    runs: int
    succeeded: int
    failed: int
    abstained: int
    avg_latency_ms: int | None
    tokens: int


class HealthReportResponse(BaseModel):
    generated_at: datetime
    checks: list[HealthCheckResponse]
    agent: AgentStatsResponse


@router.get("/ops/health-report", response_model=HealthReportResponse)
async def ops_health_report(
    ctx: TenantContextDep,
    svc: OpsServiceDep,
    readiness: ReadinessDep,
    role: WriteRoleDep,
) -> HealthReportResponse:
    """v7: plain-language system status — what is broken, why, and what to do.

    The readiness probes (database, redis) run concurrently here; the tenant's
    24h signals are composed on a worker thread (the service call is sync DB
    work, and an async handler must not block the event loop on it).
    """
    require_write_role(role)
    report = await readiness.check()
    probe_status = {check.name: check.result.status for check in report.checks}
    data = await run_in_threadpool(svc.health_report, ctx, probe_status)
    # health_report returns dict[str, object]; the response models validate the
    # shapes, so the casts below are the honest boundary (v9: typed, no stale
    # ignore comments).
    return HealthReportResponse(
        generated_at=cast(datetime, data["generated_at"]),
        checks=[
            HealthCheckResponse(**check) for check in cast(list[dict[str, Any]], data["checks"])
        ],
        agent=AgentStatsResponse(**cast(dict[str, Any], data["agent"])),
    )


# --- Provider health (final directive §8.3) ------------------------------------


class ProviderHealthRow(BaseModel):
    """One research provider's live outcome history (in-process ledger)."""

    provider: str
    kinds: list[str]
    attempts: int
    successes: int
    failures: int
    skips: int
    success_rate: float | None
    state: str  # ok | degraded | failing | unknown
    last_success_at: str | None
    last_failure_at: str | None
    last_error_category: str | None  # timeout | unreachable | blocked | parse_error | error
    last_error_detail: str | None
    last_items_kept: int


class ProviderHealthResponse(BaseModel):
    generated_at: datetime
    providers: list[ProviderHealthRow]
    note: str


@router.get("/ops/provider-health", response_model=ProviderHealthResponse)
async def ops_provider_health(
    ctx: TenantContextDep,
    role: WriteRoleDep,
) -> ProviderHealthResponse:
    """§8.3: which research providers are alive, degraded, or failing — and why.

    Read-only view over the discovery registry's in-process health ledger:
    every provider call since process start records success/failure with a
    category (timeout / blocked / parse error), so an owner can see that
    "Reddit is 403 from this network" instead of an unexplained empty panel.
    Requires the same owner/admin role as the other ops reads.
    """
    require_write_role(role)
    del ctx  # provider health is process-wide, not per-tenant; authz still applies
    from marketpulse.infrastructure.discovery.registry import provider_health_snapshot

    rows = await run_in_threadpool(provider_health_snapshot)
    return ProviderHealthResponse(
        generated_at=datetime.now(tz=UTC),
        providers=[ProviderHealthRow(**row) for row in rows],
        note=(
            "In-process history since API start. States: ok (recent success), "
            "degraded (last call failed, earlier ones succeeded), failing (no "
            "success yet), unknown (never called). A failing provider never "
            "blocks the others — the chain merges whatever answers."
        ),
    )
