"""Ops/usage read adapters (Phase 13, blueprint §13.9 + §16.4).

Pure READ-ONLY SELECTs over the existing tables — the monitoring center never
mutates what it watches. Lease freshness is computed against the explicit
``now`` argument so the view is deterministic and testable.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import Select, func, or_, select
from sqlalchemy.orm import Session

from marketpulse.application.ports.ops import (
    AgentRunStats,
    HealthSignals,
    LeaseView,
    OpsOverview,
    UsageCounts,
)
from marketpulse.domain.workflows import RunKind
from marketpulse.infrastructure.db.models.analyst import AgentRunORM
from marketpulse.infrastructure.db.models.outbox_event import OutboxEventORM
from marketpulse.infrastructure.db.models.reports import ReportORM
from marketpulse.infrastructure.db.models.scheduler_lease import SchedulerLeaseORM
from marketpulse.infrastructure.db.models.source import SourceORM
from marketpulse.infrastructure.db.models.webhooks import WebhookEventORM
from marketpulse.infrastructure.db.models.workflow_run import WorkflowRunORM

_STALE_AFTER_HOURS = 48


def _as_aware(value: datetime | None) -> datetime | None:
    """v9.8 hotfix (same class as the overview.py fix): TIMESTAMP WITHOUT TIME
    ZONE columns come back NAIVE while the injected clock is UTC-aware — the
    Monitoring page 500'd on the first comparison once a source had ever
    synced. Naive values are UTC by this codebase's write convention."""
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=UTC)


def _is_stale(value: datetime | None, stale_cutoff: datetime) -> bool:
    """A source is stale when it never synced or its last good sync is too old.

    None (never synced) is stale by definition; naive timestamps are UTC by
    this codebase's write convention (_as_aware)."""
    aware = _as_aware(value)
    return aware is None or aware < stale_cutoff


def _is_due(value: datetime | None, now: datetime) -> bool:
    """A source is due when its next sync time exists and has passed."""
    aware = _as_aware(value)
    return aware is not None and aware <= now


def _is_fresh(value: datetime | None, now: datetime) -> bool:
    """A scheduler lease is fresh only while its expiry is still in the future."""
    aware = _as_aware(value)
    return aware is not None and aware > now


class SqlAlchemyOpsReader:
    """The §13.9 platform-health snapshot (read-only)."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def overview(self, org_id: uuid.UUID, now: datetime) -> OpsOverview:
        def _count(stmt: Select[int]) -> int:
            return int(self._session.execute(stmt).scalar_one())

        pending_outbox = _count(
            select(func.count())
            .select_from(OutboxEventORM)
            .where(OutboxEventORM.organization_id == org_id, OutboxEventORM.status == "pending")
        )
        failed_outbox = _count(
            select(func.count())
            .select_from(OutboxEventORM)
            .where(OutboxEventORM.organization_id == org_id, OutboxEventORM.status == "failed")
        )
        status_rows = self._session.execute(
            select(WorkflowRunORM.status, func.count())
            .where(WorkflowRunORM.organization_id == org_id)
            .group_by(WorkflowRunORM.status)
        ).all()
        runs_by_status = {status: int(count) for status, count in status_rows}

        sources = (
            self._session.execute(select(SourceORM).where(SourceORM.organization_id == org_id))
            .scalars()
            .all()
        )
        sources_total = len(sources)
        never_synced = sum(1 for row in sources if row.last_sync_ok_at is None)
        failing = sum(1 for row in sources if row.sync_failure_streak > 0)
        stale_cutoff = now - timedelta(hours=_STALE_AFTER_HOURS)
        stale = sum(1 for row in sources if _is_stale(row.last_sync_ok_at, stale_cutoff))
        due_sources = sum(
            1 for row in sources if _is_due(row.next_sync_at, now) and row.status == "approved"
        )

        leases = self._session.execute(select(SchedulerLeaseORM)).scalars().all()
        lease_views = tuple(
            LeaseView(
                name=lease.name,
                owner=lease.owner,
                lease_until=lease.lease_until,
                fresh=_is_fresh(lease.lease_until, now),
            )
            for lease in leases
        )
        return OpsOverview(
            generated_at=now,
            pending_outbox=pending_outbox,
            failed_outbox=failed_outbox,
            runs_by_status=runs_by_status,
            due_sources=due_sources,
            sources_total=sources_total,
            sources_never_synced=never_synced,
            sources_failing=failing,
            # The §16.4 freshness story: never-synced and stale sources are the
            # owner's "what has not been checked lately" answer (§13.9).
            sources_stale=stale,
            leases=lease_views,
        )


class SqlAlchemyUsageReader:
    """Today's counters (§16.4); the day window is the caller's decision.

    Each counter is an explicit tenant-scoped SELECT (the per-table writes are
    the phases that own those tables; this reader only counts).
    """

    def __init__(self, session: Session) -> None:
        self._session = session

    def usage(self, org_id: uuid.UUID, since: datetime) -> UsageCounts:
        def _scalar(stmt: Select[int]) -> int:
            return int(self._session.execute(stmt).scalar_one())

        agent_runs = _scalar(
            select(func.count())
            .select_from(AgentRunORM)
            .where(AgentRunORM.organization_id == org_id, AgentRunORM.created_at >= since)
        )
        workflow_runs = _scalar(
            select(func.count())
            .select_from(WorkflowRunORM)
            .where(WorkflowRunORM.organization_id == org_id, WorkflowRunORM.queued_at >= since)
        )
        web_collections = _scalar(
            select(func.count())
            .select_from(WorkflowRunORM)
            .where(
                WorkflowRunORM.organization_id == org_id,
                WorkflowRunORM.queued_at >= since,
                WorkflowRunORM.run_kind == RunKind.WEB_COLLECT.value,
            )
        )
        reports = _scalar(
            select(func.count())
            .select_from(ReportORM)
            .where(ReportORM.organization_id == org_id, ReportORM.created_at >= since)
        )
        return UsageCounts(
            agent_runs=agent_runs,
            workflow_runs=workflow_runs,
            web_collections=web_collections,
            reports=reports,
        )


class SqlAlchemyHealthReader:
    """v7: the last-24h failure signals behind GET /ops/health-report.

    Read-only, tenant-scoped, same discipline as every reader here: the org id
    is on every query and RLS filters again underneath. Webhook deliveries count
    as rejected when the HMAC signature failed OR the intake did not accept the
    event — that is the exact condition a store owner must hear about in plain
    language (a rotated or mis-pasted secret).
    """

    def __init__(self, session: Session) -> None:
        self._session = session

    def signals(self, org_id: uuid.UUID, since: datetime) -> HealthSignals:
        def _count(stmt: Select[int]) -> int:
            return int(self._session.execute(stmt).scalar_one())

        workflow_total_24h = _count(
            select(func.count())
            .select_from(WorkflowRunORM)
            .where(WorkflowRunORM.organization_id == org_id, WorkflowRunORM.queued_at >= since)
        )
        workflow_failed_24h = _count(
            select(func.count())
            .select_from(WorkflowRunORM)
            .where(
                WorkflowRunORM.organization_id == org_id,
                WorkflowRunORM.queued_at >= since,
                WorkflowRunORM.status == "failed",
            )
        )
        webhook_rejected_24h = _count(
            select(func.count())
            .select_from(WebhookEventORM)
            .where(
                WebhookEventORM.organization_id == org_id,
                WebhookEventORM.received_at >= since,
                or_(
                    WebhookEventORM.signature_valid.is_(False),
                    WebhookEventORM.status != "accepted",
                ),
            )
        )
        agent_stats = self._session.execute(
            select(
                func.count(),
                func.count().filter(AgentRunORM.status == "succeeded"),
                func.count().filter(AgentRunORM.status == "failed"),
                func.count().filter(AgentRunORM.abstention.is_not(None)),
                func.avg(AgentRunORM.latency_ms),
                func.coalesce(func.sum(AgentRunORM.token_usage["total_tokens"].as_integer()), 0),
            ).where(AgentRunORM.organization_id == org_id, AgentRunORM.created_at >= since)
        ).one()
        runs, succeeded, failed, abstained, avg_latency, tokens = agent_stats
        return HealthSignals(
            workflow_total_24h=workflow_total_24h,
            workflow_failed_24h=workflow_failed_24h,
            webhook_rejected_24h=webhook_rejected_24h,
            agent=AgentRunStats(
                runs=int(runs),
                succeeded=int(succeeded),
                failed=int(failed),
                abstained=int(abstained),
                avg_latency_ms=int(avg_latency) if avg_latency is not None else None,
                tokens=int(tokens),
            ),
        )
