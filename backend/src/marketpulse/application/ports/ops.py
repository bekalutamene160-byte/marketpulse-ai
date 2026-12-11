"""Ports for the monitoring center (Phase 13, blueprint §13.9 + §16.4 + §19.3).

- :class:`OpsReader` — the platform-health numbers behind GET /ops/overview:
  outbox backlog, workflow-run counters, scheduler-lease freshness (the worker
  heartbeat), and the source fleet's freshness/failure state. READ-ONLY over
  the existing tables; the monitoring center never mutates what it watches.
- :class:`UsageReader` — today's per-tenant usage counters (§16.4's cost
  story): agent runs, workflow runs, web collections, reports. The quota
  arithmetic lives in the service; the reader only counts.

Every operation is tenant-scoped by its explicit org id; RLS is the second
layer. ``now`` is an explicit argument so tests are deterministic.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol


@dataclass(frozen=True, slots=True)
class LeaseView:
    """One ``scheduler_leases`` row as the heartbeat view (§19.3)."""

    name: str
    owner: str
    lease_until: datetime
    fresh: bool


@dataclass(frozen=True, slots=True)
class OpsOverview:
    """The §13.9 monitoring snapshot: what the system is doing right now."""

    generated_at: datetime
    pending_outbox: int
    failed_outbox: int
    runs_by_status: dict[str, int]
    due_sources: int
    sources_total: int
    sources_never_synced: int
    sources_failing: int
    sources_stale: int
    leases: tuple[LeaseView, ...]


@dataclass(frozen=True, slots=True)
class UsageCounts:
    """Today's counters (§16.4; the day window is the caller's decision)."""

    agent_runs: int
    workflow_runs: int
    web_collections: int
    reports: int


class OpsReader(Protocol):
    def overview(self, org_id: uuid.UUID, now: datetime) -> OpsOverview: ...


class UsageReader(Protocol):
    def usage(self, org_id: uuid.UUID, since: datetime) -> UsageCounts: ...


@dataclass(frozen=True, slots=True)
class AgentRunStats:
    """The AI analyst's last-24h scoreboard (v7 observability panel).

    ``abstained`` counts runs that correctly answered "I cannot prove this" —
    under the guardrails that is a SUCCESS of the safety design, not a failure.
    """

    runs: int
    succeeded: int
    failed: int
    abstained: int
    avg_latency_ms: int | None
    tokens: int


@dataclass(frozen=True, slots=True)
class HealthSignals:
    """Raw last-24h failure signals behind GET /ops/health-report (v7)."""

    workflow_total_24h: int
    workflow_failed_24h: int
    webhook_rejected_24h: int
    agent: AgentRunStats


class HealthReader(Protocol):
    def signals(self, org_id: uuid.UUID, since: datetime) -> HealthSignals: ...


__all__ = [
    "AgentRunStats",
    "HealthReader",
    "HealthSignals",
    "LeaseView",
    "OpsOverview",
    "OpsReader",
    "UsageCounts",
    "UsageReader",
]
