"""Outbox dispatcher: the lease-held bridge from PostgreSQL to the broker
(Phase 5, ADR-0004 + blueprint 9.1).

Runs inside the worker process as a self-rescheduling actor (``worker.app``):
each pass acquires the GLOBAL ``outbox_dispatcher`` lease (exactly one dispatcher
acts across worker processes — the blueprint's scheduler lease), publishes
pending outbox rows, sweeps runs whose broker message was lost, and schedules
the next pass. All durable state stays in PostgreSQL; Redis only ever holds a
message per attempt (ADR-0003).

Publish failure semantics (the whole point of the outbox): the send is
attempted BEFORE the row is marked, and only successfully sent rows are marked
``dispatched``. A failure defers the row with its own exponential backoff
(``available_at``, computed against the DATABASE clock in the repository); after
``_MAX_DISPATCH_ATTEMPTS`` it becomes ``failed`` — visible in
GET /api/v1/admin/failed-jobs, replayable by re-enqueueing.

Lost-message sweep: a worker crash between the DB commit and the broker send
leaves a run ``queued`` with no message. Each pass re-sends messages for queued
runs untouched for ``stale_after_seconds``; the claim guard makes duplicate
messages no-ops, so over-sending is always safe.
"""

from __future__ import annotations

import logging
import random
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy.orm import Session, sessionmaker

from marketpulse.application.ports.workflows import WorkflowMessageSender
from marketpulse.application.services.audit import AuditService
from marketpulse.core.ids import new_id
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.audit import AuditAction
from marketpulse.domain.entities import OutboxEvent, WorkflowRun, WorkflowStep
from marketpulse.domain.workflows import RunKind, step_plan_for
from marketpulse.infrastructure.db.audit import SqlAlchemyAuditWriter
from marketpulse.infrastructure.db.session import set_tenant_context
from marketpulse.infrastructure.db.web_repositories import SqlAlchemyWebSourceRepository
from marketpulse.infrastructure.db.workflow_repositories import (
    SqlAlchemyOutboxRepository,
    SqlAlchemyWorkerLeaseStore,
    SqlAlchemyWorkflowRunRepository,
)

logger = logging.getLogger("marketpulse.worker")

#: The GLOBAL lease name (scheduler_leases, migration 0005). One dispatcher.
DISPATCH_LEASE_NAME = "outbox_dispatcher"
#: The actor message the sweep sends for a run whose message was lost.
_EVENT_WORKFLOW_PROCESS = "workflow.process"
#: The dispatcher's own attempt budget before an outbox row is ``failed``.
_MAX_DISPATCH_ATTEMPTS = 8
_DISPATCH_BACKOFF_BASE_SECONDS = 5.0
_DISPATCH_BACKOFF_CAP_SECONDS = 3600.0
#: The event type the enqueue path writes (same as WorkflowService.enqueue).
_EVENT_WORKFLOW_ENQUEUED = "workflow.enqueue"


@dataclass(frozen=True, slots=True)
class DispatchStats:
    """One pass, for the log line: how much moved, what is waiting."""

    lease_held: bool
    dispatched: int = 0
    deferred: int = 0
    failed: int = 0
    swept: int = 0
    scheduled: int = 0  # due web sources turned into web.collect runs (Phase 6)


def outbox_retry_delay_seconds(attempts: int) -> int:
    """Exponential backoff with equal jitter for PUBLISH attempts.

    attempts 0 -> ~5s, 1 -> ~10s, ... capped at one hour. Same shape as the
    workflow retry delay so the two backoffs feel consistent.
    """
    window = min(
        _DISPATCH_BACKOFF_CAP_SECONDS,
        _DISPATCH_BACKOFF_BASE_SECONDS * (2 ** max(0, attempts)),
    )
    # random is for scheduling jitter, not cryptography (ruff S311 satisfied).
    return int(window / 2 + random.uniform(0, window / 2))  # noqa: S311


def dispatch_pass(
    session_factory: sessionmaker[Session],
    *,
    sender: WorkflowMessageSender,
    owner: str,
    lease_seconds: int,
    batch_size: int,
    stale_after_seconds: int,
    default_max_attempts: int = 4,
) -> DispatchStats:
    """One dispatch pass. Never raises for individual publish failures."""
    session = session_factory()
    try:
        if not _acquire_lease(session, owner=owner, lease_seconds=lease_seconds):
            return DispatchStats(lease_held=False)
        orgs_pending, orgs_stale, orgs_due = _discover_work(
            session, stale_after_seconds=stale_after_seconds, limit=batch_size * 4
        )
        dispatched = deferred = failed = swept = scheduled = 0
        for org_id in orgs_pending:
            d, f, x = _dispatch_org_pending(session, org_id, sender, batch_size)
            dispatched += d
            deferred += f
            failed += x
        for org_id in orgs_stale:
            swept += _sweep_org_stale(
                session,
                org_id,
                sender,
                batch_size=batch_size,
                stale_after_seconds=stale_after_seconds,
            )
        for org_id in orgs_due:
            scheduled += _sync_org_due(
                session, org_id, batch_size=batch_size, max_attempts=default_max_attempts
            )
        stats = DispatchStats(
            lease_held=True,
            dispatched=dispatched,
            deferred=deferred,
            failed=failed,
            swept=swept,
            scheduled=scheduled,
        )
        if stats.dispatched or stats.deferred or stats.failed or stats.swept or stats.scheduled:
            logger.info("dispatch pass: %s", stats)
        return stats
    finally:
        session.close()


def _acquire_lease(session: Session, *, owner: str, lease_seconds: int) -> bool:
    session.begin()
    try:
        held = SqlAlchemyWorkerLeaseStore(session).acquire(
            DISPATCH_LEASE_NAME, owner=owner, lease_seconds=lease_seconds
        )
        session.commit()
    except Exception:
        session.rollback()
        raise
    return held


def _discover_work(
    session: Session, *, stale_after_seconds: int, limit: int
) -> tuple[list[uuid.UUID], list[uuid.UUID], list[uuid.UUID]]:
    """Cross-tenant discovery through the migration-0005/0006 read policies (ids only)."""
    session.begin()
    try:
        outbox = SqlAlchemyOutboxRepository(session)
        runs = SqlAlchemyWorkflowRunRepository(session)
        web_sources = SqlAlchemyWebSourceRepository(session)
        orgs_pending = outbox.list_organizations_with_pending_outbox(limit=limit)
        orgs_stale = runs.list_organizations_with_stale_runs(
            older_than_seconds=stale_after_seconds, limit=limit
        )
        orgs_due = web_sources.list_organizations_with_due(now=datetime.now(UTC), limit=limit)
        session.commit()
    except Exception:
        session.rollback()
        raise
    return orgs_pending, orgs_stale, orgs_due


def _dispatch_org_pending(
    session: Session, org_id: uuid.UUID, sender: WorkflowMessageSender, batch_size: int
) -> tuple[int, int, int]:
    """Publish one org's ready outbox rows under that org's tenant GUC.

    Returns (dispatched, deferred, failed). A row is marked ``dispatched`` only
    after its send succeeded; a send failure defers or fails the row and the
    pass moves on — one bad event never blocks the batch.
    """
    session.begin()
    set_tenant_context(session, TenantContext(organization_id=org_id))
    dispatched = deferred = failed = 0
    try:
        outbox = SqlAlchemyOutboxRepository(session)
        events = outbox.list_pending(org_id, limit=batch_size)
        sent_ids: list[uuid.UUID] = []
        for event in events:
            try:
                sender.send(event.event_type, dict(event.payload))
            except Exception as exc:
                # The row outlives the error: first line only, never a dump.
                first_line = str(exc).splitlines()[0] if str(exc) else exc.__class__.__name__
                if event.dispatch_attempts + 1 >= _MAX_DISPATCH_ATTEMPTS:
                    outbox.mark_failed(event.id, org_id, last_error=first_line)
                    failed += 1
                else:
                    outbox.mark_deferred(
                        event.id,
                        org_id,
                        last_error=first_line,
                        delay_seconds=outbox_retry_delay_seconds(event.dispatch_attempts),
                    )
                    deferred += 1
                continue
            sent_ids.append(event.id)
            dispatched += 1
        if sent_ids:
            outbox.mark_dispatched(sent_ids, org_id)
        session.commit()
    except Exception:
        session.rollback()
        raise
    return dispatched, deferred, failed


def _sweep_org_stale(
    session: Session,
    org_id: uuid.UUID,
    sender: WorkflowMessageSender,
    *,
    batch_size: int,
    stale_after_seconds: int,
) -> int:
    """Re-send messages for queued runs whose original message was probably lost.

    Deliberately sends WITHOUT touching the run row: the claim guard in the
    runtime is what keeps duplicate messages harmless.
    """
    session.begin()
    set_tenant_context(session, TenantContext(organization_id=org_id))
    swept = 0
    try:
        runs = SqlAlchemyWorkflowRunRepository(session)
        for run in runs.list_stale_queued(
            org_id, older_than_seconds=stale_after_seconds, limit=batch_size
        ):
            sender.send(
                _EVENT_WORKFLOW_PROCESS,
                {"run_id": str(run.id), "organization_id": str(org_id)},
            )
            swept += 1
        session.commit()
    except Exception:
        session.rollback()
        raise
    return swept


def _sync_org_due(
    session: Session,
    org_id: uuid.UUID,
    *,
    batch_size: int,
    max_attempts: int,
) -> int:
    """Turn due approved web sources into web.collect runs (initial scheduled sync).

    Runs under the org's tenant GUC; each due source yields ONE run + ONE
    outbox event in the SAME transaction (ADR-0004), with the idempotency key
    ``web-sync:{source_id}:{due_at}`` — a repeated sweep returns the existing
    run's key match and skips, so over-discovery can never double-collect.
    Publication happens on the NEXT pass's normal outbox loop (the event row
    is committed before this pass returns), which keeps this path as small as
    possible while the runtime claim guard stays the only dedupe needed.
    """
    session.begin()
    set_tenant_context(session, TenantContext(organization_id=org_id))
    created = 0
    try:
        web_sources = SqlAlchemyWebSourceRepository(session)
        runs = SqlAlchemyWorkflowRunRepository(session)
        outbox = SqlAlchemyOutboxRepository(session)
        audit = AuditService(SqlAlchemyAuditWriter(session))
        now = datetime.now(UTC)
        for snapshot in web_sources.list_due(org_id, now=now, limit=batch_size):
            due_at = snapshot.next_sync_at
            category_slug = snapshot.sync_category_slug
            if due_at is None or not category_slug:
                continue  # manual-only or unbound source: sync-now covers those
            key = f"web-sync:{snapshot.id}:{due_at.isoformat()}"
            if runs.find_by_idempotency_key(org_id, key) is not None:
                continue  # already enqueued for exactly this due time
            run = WorkflowRun(
                id=new_id(),
                organization_id=org_id,
                run_kind=RunKind.WEB_COLLECT.value,
                status="queued",
                attempts=0,
                max_attempts=max_attempts,
                payload={"source_id": str(snapshot.id), "category_slug": category_slug},
                result=None,
                idempotency_key=key,
                error_code=None,
                error_message=None,
                lease_owner=None,
                lease_until=None,
                queued_at=now,
                updated_at=now,
                started_at=None,
                finished_at=None,
            )
            steps = [
                WorkflowStep(
                    id=new_id(),
                    organization_id=org_id,
                    run_id=run.id,
                    step_index=index,
                    step_name=step_name,
                    status="pending",
                    attempts=0,
                    started_at=None,
                    finished_at=None,
                    error_code=None,
                    error_message=None,
                    created_at=now,
                    updated_at=now,
                )
                for index, step_name in enumerate(step_plan_for(RunKind.WEB_COLLECT.value))
            ]
            runs.add(run, steps=steps)
            outbox.add(
                OutboxEvent(
                    id=new_id(),
                    organization_id=org_id,
                    event_type=_EVENT_WORKFLOW_ENQUEUED,
                    payload={"run_id": str(run.id), "organization_id": str(org_id)},
                    status="pending",
                    dispatch_attempts=0,
                    available_at=None,
                    dispatched_at=None,
                    last_error=None,
                    created_at=now,
                    updated_at=now,
                )
            )
            audit.record(
                ctx=TenantContext(organization_id=org_id),
                action=AuditAction.WORKFLOW_ENQUEUED,
                entity_type="workflow_run",
                entity_id=run.id,
                metadata={"scheduled": True, "source_id": str(snapshot.id)},
            )
            created += 1
        session.commit()
    except Exception:
        session.rollback()
        raise
    return created
