"""Durable workflow use cases (Phase 5, blueprint 9.1 + ADR-0004 + 14.2).

``enqueue`` is the blueprint's transactional-outbox shape in one caller
transaction: the business change (a ``queued`` ``workflow_runs`` row with its
planned ``workflow_steps``) AND the ``outbox_events`` row are written together —
the job can never exist without its publication or vice versa. The API process
never touches Redis (ADR-0003: Redis is transport only); the lease-held
dispatcher publishes the event later, and a publish failure simply leaves the
event pending.

Idempotency (blueprint 14.2): client-triggered workflow creation REQUIRES an
``Idempotency-Key``. A repeated key returns the EXISTING run with
``duplicate=True`` (mirroring the import-commit contract) — a duplicate enqueue
changes nothing, which is the first half of "duplicate delivery does not
duplicate state". The second half lives in the worker's claim guard.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from typing import Any

from marketpulse.application.ports.workflows import (
    OutboxRepository,
    WorkerLeaseStore,
    WorkflowRunRepository,
)
from marketpulse.application.services.audit import AuditService
from marketpulse.core.clock import Clock
from marketpulse.core.errors import AppError, ErrorCode
from marketpulse.core.ids import new_id
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.audit import AuditAction
from marketpulse.domain.entities import OutboxEvent, WorkflowRun, WorkflowStep
from marketpulse.domain.workflows import (
    RunKind,
    WorkflowRunStatus,
    step_plan_for,
)

#: Enqueue payload bound (blueprint's bounded-inputs discipline): the payload is
#: echoed by the demonstration kinds, not stored for analytics — keep it small.
MAX_PAYLOAD_JSON_CHARS = 16_000
_MAX_IDEMPOTENCY_KEY_CHARS = 128

_EVENT_WORKFLOW_ENQUEUED = "workflow.enqueue"
_STATUS_QUEUED = "queued"


@dataclass(frozen=True, slots=True)
class EnqueueResult:
    """202-shaped result: the run plus whether THIS call was a duplicate."""

    run: WorkflowRun
    duplicate: bool


class WorkflowService:
    """Enqueue / inspect / cancel durable background work (owner/admin writes)."""

    def __init__(
        self,
        runs: WorkflowRunRepository,
        outbox: OutboxRepository,
        audit: AuditService,
        clock: Clock,
        *,
        max_attempts: int,
        leases: WorkerLeaseStore | None = None,
    ) -> None:
        self._runs = runs
        self._outbox = outbox
        self._audit = audit
        self._clock = clock
        self._max_attempts = max_attempts
        self._leases = leases  # needed only by the worker-health admin view

    def enqueue(
        self,
        ctx: TenantContext,
        *,
        run_kind: str,
        payload: dict[str, Any] | None,
        idempotency_key: str,
    ) -> EnqueueResult:
        """Queue one workflow run + its outbox publication in ONE transaction.

        Validation happens before any write: an unknown run kind or an
        over-sized payload is a 422, not a failed job (blueprint 18.2: never
        spend a retry on malformed permanent input).
        """
        self._validate_run_kind(run_kind)
        self._validate_payload(payload)
        self._validate_idempotency_key(idempotency_key)

        existing = self._runs.find_by_idempotency_key(ctx.organization_id, idempotency_key)
        if existing is not None:
            self._audit.record(
                ctx=ctx,
                action=AuditAction.WORKFLOW_DUPLICATE_SKIPPED,
                entity_type="workflow_run",
                entity_id=existing.id,
            )
            return EnqueueResult(run=existing, duplicate=True)

        now = self._clock.utcnow()
        run = WorkflowRun(
            id=new_id(),
            organization_id=ctx.organization_id,
            run_kind=run_kind,
            status=_STATUS_QUEUED,
            attempts=0,
            max_attempts=self._max_attempts,
            payload=payload or {},
            result=None,
            idempotency_key=idempotency_key,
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
                organization_id=ctx.organization_id,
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
            for index, step_name in enumerate(step_plan_for(run_kind))
        ]
        self._runs.add(run, steps=steps)
        self._outbox.add(
            OutboxEvent(
                id=new_id(),
                organization_id=ctx.organization_id,
                event_type=_EVENT_WORKFLOW_ENQUEUED,
                # The message is ONLY ids (ADR-0003: the broker is transport, not
                # state); the worker re-reads the run row from PostgreSQL.
                payload={"run_id": str(run.id), "organization_id": str(ctx.organization_id)},
                status="pending",
                dispatch_attempts=0,
                available_at=None,
                dispatched_at=None,
                last_error=None,
                created_at=now,
                updated_at=now,
            )
        )
        self._audit.record(
            ctx=ctx,
            action=AuditAction.WORKFLOW_ENQUEUED,
            entity_type="workflow_run",
            entity_id=run.id,
        )
        return EnqueueResult(run=run, duplicate=False)

    def get(
        self, ctx: TenantContext, run_id: uuid.UUID
    ) -> tuple[WorkflowRun, list[WorkflowStep]] | None:
        """One run with its steps; None when the run does not exist (404)."""
        run = self._runs.get(run_id, ctx.organization_id)
        if run is None:
            return None
        return run, self._runs.get_steps(run_id, ctx.organization_id)

    def list_runs(
        self,
        ctx: TenantContext,
        *,
        status: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> list[WorkflowRun]:
        if status is not None and status not in {member.value for member in WorkflowRunStatus}:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Unknown status filter {status!r}.",
                status_code=422,
                diagnostic=f"status {status} is not a WorkflowRunStatus",
            )
        return self._runs.list_for_organization(
            ctx.organization_id, status=status, limit=limit, offset=offset
        )

    def cancel(self, ctx: TenantContext, run_id: uuid.UUID) -> WorkflowRun | None:
        """Cancel a queued (or cooperatively, a running) workflow.

        Returns None when the run does not exist OR is already terminal — the
        router distinguishes those as 404 vs 409.
        """
        run = self._runs.get(run_id, ctx.organization_id)
        if run is None:
            return None
        cancelled = self._runs.cancel(run_id, ctx.organization_id)
        if cancelled is not None:
            self._audit.record(
                ctx=ctx,
                action=AuditAction.WORKFLOW_CANCELLED,
                entity_type="workflow_run",
                entity_id=run_id,
            )
        return cancelled

    def list_failed(self, ctx: TenantContext, *, limit: int = 50) -> list[WorkflowRun]:
        """GET /admin/failed-jobs: failures with their full error context."""
        return self._runs.list_failed(ctx.organization_id, limit=limit)

    def replay(self, ctx: TenantContext, run_id: uuid.UUID) -> EnqueueResult:
        """Phase 13 admin control (§9.1: "replayable only after checking the cause").

        ONLY a terminal ``failed`` run can be replayed, and the replay creates a
        NEW run with the same kind and payload — the failed row and its error
        context are history and are never rewritten. The derived idempotency key
        ``replay:{run_id}`` makes a second replay of the same failed run return
        the SAME new run (duplicate=True): a replay can never double-enqueue.
        """
        run = self._runs.get(run_id, ctx.organization_id)
        if run is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                "The workflow run does not exist for this organization.",
                status_code=404,
                diagnostic=f"WORKFLOW_RUN_NOT_FOUND: {run_id}",
            )
        if run.status != WorkflowRunStatus.FAILED.value:
            raise AppError(
                ErrorCode.CONFLICT,
                "Only failed runs can be replayed; check the failure first.",
                status_code=409,
                diagnostic=f"WORKFLOW_REPLAY_NOT_FAILED: status {run.status}",
            )
        result = self.enqueue(
            ctx,
            run_kind=run.run_kind,
            payload=dict(run.payload or {}),
            idempotency_key=f"replay:{run.id}"[:_MAX_IDEMPOTENCY_KEY_CHARS],
        )
        if not result.duplicate:
            self._audit.record(
                ctx=ctx,
                action=AuditAction.WORKFLOW_REPLAYED,
                entity_type="workflow_run",
                entity_id=run.id,
                metadata={"new_run_id": str(result.run.id), "run_kind": run.run_kind},
            )
        return result

    def failed_outbox(self, ctx: TenantContext, *, limit: int = 50) -> list[OutboxEvent]:
        """Outbox rows the dispatcher gave up on — the OTHER inspectable failure."""
        return self._outbox.list_failed(ctx.organization_id, limit=limit)

    def worker_health(self, ctx: TenantContext) -> dict[str, Any]:
        """GET /admin/worker-health: lease freshness + run counters for this org.

        The lease row IS the worker heartbeat: the dispatcher renews it every
        pass, so a fresh lease means a live worker; a stale one means nobody is
        draining the queue (runs will sit queued).
        """
        return {
            "leases": self._leases.list() if self._leases is not None else [],
            "runs_by_status": self._runs.count_by_status(ctx.organization_id),
        }

    def _validate_run_kind(self, run_kind: str) -> None:
        if run_kind not in {kind.value for kind in RunKind} or not step_plan_for(run_kind):
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Unknown run_kind {run_kind!r}.",
                status_code=422,
                diagnostic=f"run_kind {run_kind} has no step plan (blueprint 9.1)",
            )

    def _validate_payload(self, payload: dict[str, Any] | None) -> None:
        if payload is None:
            return
        if not isinstance(payload, dict):
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "payload must be a JSON object.",
                status_code=422,
                diagnostic=f"payload type {type(payload).__name__}",
            )
        try:
            encoded = json.dumps(payload, ensure_ascii=False)
        except (TypeError, ValueError) as exc:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "payload must be JSON-serializable.",
                status_code=422,
                diagnostic=str(exc),
            ) from exc
        if len(encoded) > MAX_PAYLOAD_JSON_CHARS:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"payload exceeds the {MAX_PAYLOAD_JSON_CHARS} character bound.",
                status_code=422,
                diagnostic=f"payload json length {len(encoded)}",
            )

    def _validate_idempotency_key(self, key: str) -> None:
        if not key or len(key) > _MAX_IDEMPOTENCY_KEY_CHARS:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Idempotency-Key is required (1..{_MAX_IDEMPOTENCY_KEY_CHARS} characters).",
                status_code=422,
                diagnostic=f"key length {len(key)}",
            )
