"""Ports: durable workflow machinery (Phase 5, blueprint 9.1 + ADR-0004).

Same discipline as the import ports: pure domain entities in and out, the tenant
id explicit on every call. Two seams are deliberate:

- ``WorkflowMessageSender`` abstracts the broker (Dramatiq in the worker
  composition, a recording double in tests). The application/service layer never
  imports dramatiq — Redis is transport only (ADR-0003).
- ``WorkerLeaseStore`` abstracts the scheduler lease table so the dispatcher
  logic is testable without PostgreSQL.
"""

from __future__ import annotations

import uuid
from typing import Any, Protocol

from marketpulse.domain.entities import OutboxEvent, WorkflowRun, WorkflowStep


class WorkflowRunRepository(Protocol):
    """Durable state for background work: the system of record (ADR-0003)."""

    def add(self, run: WorkflowRun, *, steps: list[WorkflowStep]) -> None:
        """Insert the run and its initial step rows in the caller's transaction."""
        ...

    def find_by_idempotency_key(
        self, org_id: uuid.UUID, idempotency_key: str
    ) -> WorkflowRun | None:
        """Blueprint 14.2: a repeated enqueue with the same key returns the
        existing run instead of duplicating work."""
        ...

    def get(self, run_id: uuid.UUID, org_id: uuid.UUID) -> WorkflowRun | None: ...
    def get_steps(self, run_id: uuid.UUID, org_id: uuid.UUID) -> list[WorkflowStep]: ...
    def list_for_organization(
        self,
        org_id: uuid.UUID,
        *,
        status: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> list[WorkflowRun]: ...
    def count_by_status(self, org_id: uuid.UUID) -> dict[str, int]: ...
    def claim(
        self,
        run_id: uuid.UUID,
        org_id: uuid.UUID,
        *,
        worker: str,
        lease_seconds: int,
    ) -> WorkflowRun | None:
        """Atomically move a runnable row to ``running`` (blueprint 9.1).

        Claimable: ``queued`` (fresh or lost-message sweep) OR ``running`` with an
        EXPIRED lease (worker crash recovery). Returns the claimed run or None —
        a duplicate delivery after another worker claimed it claims nothing.
        """
        ...

    def renew_lease(
        self, run_id: uuid.UUID, org_id: uuid.UUID, *, worker: str, lease_seconds: int
    ) -> None: ...
    def reset_to_queued(self, run_id: uuid.UUID, org_id: uuid.UUID) -> WorkflowRun | None:
        """Return a ``running`` row to ``queued`` before a scheduled retry."""
        ...

    def finish(
        self,
        run_id: uuid.UUID,
        org_id: uuid.UUID,
        *,
        status: str,
        result: dict[str, Any] | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> None: ...

    def cancel(self, run_id: uuid.UUID, org_id: uuid.UUID) -> WorkflowRun | None:
        """Set ``cancelled`` unless the run is already terminal (None then)."""
        ...

    def update_step(self, step: WorkflowStep, org_id: uuid.UUID) -> None: ...
    def list_failed(self, org_id: uuid.UUID, *, limit: int = 50) -> list[WorkflowRun]: ...
    def list_stale_queued(
        self,
        org_id: uuid.UUID,
        *,
        older_than_seconds: int,
        limit: int = 100,
    ) -> list[WorkflowRun]:
        """Runs in ``queued`` untouched for too long: their broker message was
        probably lost (crash between commit and send). Re-sending is safe — the
        claim guard makes duplicate messages no-ops."""
        ...

    def list_organizations_with_stale_runs(
        self, *, older_than_seconds: int, limit: int = 100
    ) -> list[uuid.UUID]:
        """Dispatcher discovery: orgs with stale queued runs (migration-0005 policy)."""
        ...


class OutboxRepository(Protocol):
    """Transactional outbox rows: written in the SAME tx as the business change."""

    def add(self, event: OutboxEvent) -> None: ...
    def list_pending(self, org_id: uuid.UUID, *, limit: int) -> list[OutboxEvent]: ...
    def mark_dispatched(self, event_ids: list[uuid.UUID], org_id: uuid.UUID) -> None: ...
    def mark_deferred(
        self,
        event_id: uuid.UUID,
        org_id: uuid.UUID,
        *,
        last_error: str,
        delay_seconds: int,
    ) -> None:
        """A publish failure: one more attempt, next try after ``delay_seconds``
        (the repository computes ``available_at`` against the DATABASE clock)."""
        ...

    def mark_failed(self, event_id: uuid.UUID, org_id: uuid.UUID, *, last_error: str) -> None: ...
    def list_failed(self, org_id: uuid.UUID, *, limit: int = 50) -> list[OutboxEvent]: ...
    def list_organizations_with_pending_outbox(self, *, limit: int = 100) -> list[uuid.UUID]:
        """Dispatcher discovery: orgs with publishable rows (migration-0005 policy)."""
        ...


class WorkflowMessageSender(Protocol):
    """Publish one job message to the broker (Dramatiq in the worker composition).

    ``delay_seconds`` schedules the message in the future (retry backoff). Raising
    here must leave the outbox row PENDING: the dispatcher retries with backoff.
    """

    def send(self, event_type: str, payload: dict[str, Any], *, delay_seconds: int = 0) -> None: ...


class WorkerLeaseStore(Protocol):
    """Named leases so exactly one dispatcher/scheduler instance acts (9.1)."""

    def acquire(self, name: str, *, owner: str, lease_seconds: int) -> bool:
        """Atomically take or renew a lease; False when another owner holds it."""
        ...

    def list(self) -> list[dict[str, Any]]:
        """All lease rows for the worker-health view (freshness computed in SQL)."""
        ...
