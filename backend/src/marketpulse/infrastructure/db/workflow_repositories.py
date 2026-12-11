"""SQLAlchemy adapters for the durable workflow machinery (Phase 5).

Time discipline: every lease, backoff and staleness comparison happens IN SQL
against the database clock (``now()``), never against a Python clock — API and
worker machines may disagree, PostgreSQL does not (blueprint 9.1 leases).

All tenant-scoped methods require the caller to have set the tenant GUC on the
session (the service/worker runtime owns that, mirroring ``api/deps``). The one
deliberate exception is ``list_organizations_with_pending_outbox`` /
``list_organizations_with_stale_runs``: the lease-held dispatcher discovers WHICH
tenants have work through the narrowly-scoped read policies of migration 0005
(ids only), then does all real work per-tenant under that tenant's GUC.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta
from typing import Any, cast

from sqlalchemy import Interval, bindparam, func, select, update
from sqlalchemy import text as sql_text
from sqlalchemy.orm import Session

from marketpulse.domain.entities import OutboxEvent, WorkflowRun, WorkflowStep
from marketpulse.infrastructure.db.models import (
    OutboxEventORM,
    WorkflowRunORM,
    WorkflowStepORM,
)


def _to_run(orm: WorkflowRunORM) -> WorkflowRun:
    return WorkflowRun(
        id=orm.id,
        organization_id=orm.organization_id,
        run_kind=orm.run_kind,
        status=orm.status,
        attempts=orm.attempts,
        max_attempts=orm.max_attempts,
        payload=dict(orm.payload or {}),
        result=dict(orm.result) if orm.result is not None else None,
        idempotency_key=orm.idempotency_key,
        error_code=orm.error_code,
        error_message=orm.error_message,
        lease_owner=orm.lease_owner,
        lease_until=orm.lease_until,
        queued_at=orm.queued_at,
        updated_at=orm.updated_at,
        started_at=orm.started_at,
        finished_at=orm.finished_at,
    )


def _to_step(orm: WorkflowStepORM) -> WorkflowStep:
    return WorkflowStep(
        id=orm.id,
        organization_id=orm.organization_id,
        run_id=orm.run_id,
        step_index=orm.step_index,
        step_name=orm.step_name,
        status=orm.status,
        attempts=orm.attempts,
        started_at=orm.started_at,
        finished_at=orm.finished_at,
        error_code=orm.error_code,
        error_message=orm.error_message,
        created_at=orm.created_at,
        updated_at=orm.updated_at,
    )


def _to_event(orm: OutboxEventORM) -> OutboxEvent:
    return OutboxEvent(
        id=orm.id,
        organization_id=orm.organization_id,
        event_type=orm.event_type,
        payload=dict(orm.payload or {}),
        status=orm.status,
        dispatch_attempts=orm.dispatch_attempts,
        available_at=orm.available_at,
        dispatched_at=orm.dispatched_at,
        last_error=orm.last_error,
        created_at=orm.created_at,
        updated_at=orm.updated_at,
    )


class SqlAlchemyWorkflowRunRepository:
    """Workflow runs + steps on the caller's tenant-scoped session."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def add(self, run: WorkflowRun, *, steps: list[WorkflowStep]) -> None:
        orm = WorkflowRunORM(
            id=run.id,
            organization_id=run.organization_id,
            run_kind=run.run_kind,
            status=run.status,
            attempts=run.attempts,
            max_attempts=run.max_attempts,
            payload=run.payload,
            result=run.result,
            idempotency_key=run.idempotency_key,
            error_code=run.error_code,
            error_message=run.error_message,
            lease_owner=run.lease_owner,
            lease_until=run.lease_until,
        )
        self._session.add(orm)
        orm.steps.extend(
            WorkflowStepORM(
                id=step.id,
                organization_id=step.organization_id,
                run_id=step.run_id,
                step_index=step.step_index,
                step_name=step.step_name,
                status=step.status,
                attempts=step.attempts,
            )
            for step in steps
        )
        self._session.flush()

    def find_by_idempotency_key(
        self, org_id: uuid.UUID, idempotency_key: str
    ) -> WorkflowRun | None:
        orm = (
            self._session.query(WorkflowRunORM)
            .filter(
                WorkflowRunORM.organization_id == org_id,
                WorkflowRunORM.idempotency_key == idempotency_key,
            )
            .one_or_none()
        )
        return None if orm is None else _to_run(orm)

    def get(self, run_id: uuid.UUID, org_id: uuid.UUID) -> WorkflowRun | None:
        # populate_existing: the conditional UPDATEs in this repository bypass the
        # ORM unit of work, so a plain session.get() could return a STALE identity-
        # map copy (e.g. cancel() reporting status="queued" for a cancelled run).
        # Always refresh from the row the database actually holds.
        stmt = (
            select(WorkflowRunORM)
            .filter(
                WorkflowRunORM.id == run_id,
                WorkflowRunORM.organization_id == org_id,
            )
            .execution_options(populate_existing=True)
        )
        orm = self._session.execute(stmt).scalar_one_or_none()
        return None if orm is None else _to_run(orm)

    def get_steps(self, run_id: uuid.UUID, org_id: uuid.UUID) -> list[WorkflowStep]:
        rows = (
            self._session.query(WorkflowStepORM)
            .filter(
                WorkflowStepORM.run_id == run_id,
                WorkflowStepORM.organization_id == org_id,
            )
            .order_by(WorkflowStepORM.step_index)
            .all()
        )
        return [_to_step(orm) for orm in rows]

    def list_for_organization(
        self,
        org_id: uuid.UUID,
        *,
        status: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> list[WorkflowRun]:
        query = self._session.query(WorkflowRunORM).filter(WorkflowRunORM.organization_id == org_id)
        if status is not None:
            query = query.filter(WorkflowRunORM.status == status)
        rows = query.order_by(WorkflowRunORM.queued_at.desc()).offset(offset).limit(limit).all()
        return [_to_run(orm) for orm in rows]

    def count_by_status(self, org_id: uuid.UUID) -> dict[str, int]:
        rows = (
            self._session.query(WorkflowRunORM.status, func.count())
            .filter(WorkflowRunORM.organization_id == org_id)
            .group_by(WorkflowRunORM.status)
            .all()
        )
        return {str(status): int(count) for status, count in rows}

    def claim(
        self,
        run_id: uuid.UUID,
        org_id: uuid.UUID,
        *,
        worker: str,
        lease_seconds: int,
    ) -> WorkflowRun | None:
        """Conditional UPDATE: the claim IS the duplicate-delivery guard.

        Claimable: ``queued`` (fresh enqueue or lost-message recovery) or
        ``running`` with an EXPIRED lease (worker crash recovery). A duplicate
        delivery after another worker claimed (or finished) the run claims
        nothing and returns None — no state is duplicated (blueprint 9.1).
        """
        row = self._session.execute(
            sql_text(
                """
                UPDATE workflow_runs
                SET status = 'running',
                    attempts = attempts + 1,
                    lease_owner = :worker,
                    lease_until = now() + make_interval(secs => :lease),
                    started_at = coalesce(started_at, now()),
                    updated_at = now()
                WHERE id = :run_id
                  AND organization_id = :org_id
                  AND (status = 'queued'
                       OR (status = 'running' AND lease_until < now()))
                RETURNING id
                """
            ),
            {
                "worker": worker,
                "lease": int(lease_seconds),
                "run_id": str(run_id),
                "org_id": str(org_id),
            },
        ).first()
        if row is None:
            return None
        return self.get(run_id, org_id)

    def renew_lease(
        self, run_id: uuid.UUID, org_id: uuid.UUID, *, worker: str, lease_seconds: int
    ) -> None:
        """Worker heartbeat for a long-running run (blueprint 9.1 leases)."""
        self._session.execute(
            sql_text(
                """
                UPDATE workflow_runs
                SET lease_until = now() + make_interval(secs => :lease),
                    updated_at = now()
                WHERE id = :run_id AND organization_id = :org_id
                  AND status = 'running' AND lease_owner = :worker
                """
            ),
            {
                "lease": int(lease_seconds),
                "run_id": str(run_id),
                "org_id": str(org_id),
                "worker": worker,
            },
        )

    def reset_to_queued(self, run_id: uuid.UUID, org_id: uuid.UUID) -> WorkflowRun | None:
        """Return a claimed run to ``queued`` before scheduling its next attempt."""
        self._session.execute(
            sql_text(
                """
                UPDATE workflow_runs
                SET status = 'queued', updated_at = now()
                WHERE id = :run_id AND organization_id = :org_id AND status = 'running'
                """
            ),
            {"run_id": str(run_id), "org_id": str(org_id)},
        )
        return self.get(run_id, org_id)

    def finish(
        self,
        run_id: uuid.UUID,
        org_id: uuid.UUID,
        *,
        status: str,
        result: dict[str, Any] | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> None:
        """Terminal transition; guarded to ``running`` so a cancelled run can
        never be overwritten by a racing delivery."""
        self._session.execute(
            sql_text(
                """
                UPDATE workflow_runs
                SET status = :status,
                    result = cast(:result AS jsonb),
                    error_code = :error_code,
                    error_message = :error_message,
                    finished_at = now(),
                    lease_owner = NULL,
                    lease_until = NULL,
                    updated_at = now()
                WHERE id = :run_id AND organization_id = :org_id AND status = 'running'
                """
            ),
            {
                "status": status,
                "result": json.dumps(result) if result is not None else None,
                "error_code": error_code,
                "error_message": error_message,
                "run_id": str(run_id),
                "org_id": str(org_id),
            },
        )

    def finalize_cancelled(self, run_id: uuid.UUID, org_id: uuid.UUID) -> None:
        """The worker saw the cancellation between steps: stamp the finish time.

        Idempotent: the API may already have set ``finished_at`` when cancelling
        a queued run; a second call changes nothing.
        """
        self._session.execute(
            sql_text(
                """
                UPDATE workflow_runs
                SET finished_at = coalesce(finished_at, now()),
                    lease_owner = NULL,
                    lease_until = NULL,
                    updated_at = now()
                WHERE id = :run_id AND organization_id = :org_id
                  AND status = 'cancelled' AND finished_at IS NULL
                """
            ),
            {"run_id": str(run_id), "org_id": str(org_id)},
        )

    def cancel(self, run_id: uuid.UUID, org_id: uuid.UUID) -> WorkflowRun | None:
        """Set ``cancelled`` unless already terminal; None means 409 at the API."""
        row = self._session.execute(
            sql_text(
                """
                UPDATE workflow_runs
                SET status = 'cancelled',
                    finished_at = coalesce(finished_at, now()),
                    updated_at = now()
                WHERE id = :run_id AND organization_id = :org_id
                  AND status IN ('queued', 'running')
                RETURNING id
                """
            ),
            {"run_id": str(run_id), "org_id": str(org_id)},
        ).first()
        if row is None:
            return None
        return self.get(run_id, org_id)

    def update_step(self, step: WorkflowStep, org_id: uuid.UUID) -> None:
        self._session.execute(
            update(WorkflowStepORM)
            .where(WorkflowStepORM.id == step.id, WorkflowStepORM.organization_id == org_id)
            .values(
                status=step.status,
                attempts=step.attempts,
                started_at=step.started_at,
                finished_at=step.finished_at,
                error_code=step.error_code,
                error_message=step.error_message,
                updated_at=func.now(),
            )
        )

    def list_failed(self, org_id: uuid.UUID, *, limit: int = 50) -> list[WorkflowRun]:
        rows = (
            self._session.query(WorkflowRunORM)
            .filter(
                WorkflowRunORM.organization_id == org_id,
                WorkflowRunORM.status == "failed",
            )
            .order_by(WorkflowRunORM.updated_at.desc())
            .limit(limit)
            .all()
        )
        return [_to_run(orm) for orm in rows]

    def list_stale_queued(
        self,
        org_id: uuid.UUID,
        *,
        older_than_seconds: int,
        limit: int = 100,
    ) -> list[WorkflowRun]:
        """Queued runs untouched for too long: their message was probably lost."""
        stale_cutoff = func.now() - bindparam(
            "stale", value=timedelta(seconds=int(older_than_seconds)), type_=Interval()
        )
        rows = (
            self._session.query(WorkflowRunORM)
            .filter(
                WorkflowRunORM.organization_id == org_id,
                WorkflowRunORM.status == "queued",
                WorkflowRunORM.updated_at < stale_cutoff,
            )
            .limit(limit)
            .all()
        )
        return [_to_run(orm) for orm in rows]

    def list_organizations_with_stale_runs(
        self, *, older_than_seconds: int, limit: int = 100
    ) -> list[uuid.UUID]:
        """Dispatcher discovery through the migration-0005 read policy (ids only)."""
        rows = self._session.execute(
            sql_text(
                """
                SELECT DISTINCT organization_id FROM workflow_runs
                WHERE status = 'queued'
                  AND updated_at < now() - make_interval(secs => :stale)
                LIMIT :limit
                """
            ),
            {"stale": int(older_than_seconds), "limit": int(limit)},
        ).scalars()
        return [cast(uuid.UUID, row) for row in rows]


class SqlAlchemyOutboxRepository:
    """Outbox rows on the caller's tenant-scoped session."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def add(self, event: OutboxEvent) -> None:
        self._session.add(
            OutboxEventORM(
                id=event.id,
                organization_id=event.organization_id,
                event_type=event.event_type,
                payload=event.payload,
                status=event.status,
                dispatch_attempts=event.dispatch_attempts,
                available_at=event.available_at,
            )
        )
        self._session.flush()

    def list_pending(self, org_id: uuid.UUID, *, limit: int) -> list[OutboxEvent]:
        rows = (
            self._session.query(OutboxEventORM)
            .filter(
                OutboxEventORM.organization_id == org_id,
                OutboxEventORM.status == "pending",
                sql_text("(available_at IS NULL OR available_at <= now())"),
            )
            .order_by(OutboxEventORM.created_at)
            .limit(limit)
            .all()
        )
        return [_to_event(orm) for orm in rows]

    def mark_dispatched(self, event_ids: list[uuid.UUID], org_id: uuid.UUID) -> None:
        self._session.execute(
            update(OutboxEventORM)
            .where(
                OutboxEventORM.id.in_(event_ids),
                OutboxEventORM.organization_id == org_id,
                OutboxEventORM.status == "pending",
            )
            .values(status="dispatched", dispatched_at=func.now(), updated_at=func.now())
        )

    def mark_deferred(
        self,
        event_id: uuid.UUID,
        org_id: uuid.UUID,
        *,
        last_error: str,
        delay_seconds: int,
    ) -> None:
        """A publish failure: one more attempt, next try after the backoff.
        ``available_at`` is computed against the DATABASE clock (now() + delay),
        consistent with every other staleness/lease comparison in this module."""
        self._session.execute(
            update(OutboxEventORM)
            .where(
                OutboxEventORM.id == event_id,
                OutboxEventORM.organization_id == org_id,
                OutboxEventORM.status == "pending",
            )
            .values(
                dispatch_attempts=OutboxEventORM.dispatch_attempts + 1,
                last_error=last_error,
                available_at=func.now()
                + bindparam("delay", value=timedelta(seconds=int(delay_seconds)), type_=Interval()),
                updated_at=func.now(),
            )
        )

    def mark_failed(
        self,
        event_id: uuid.UUID,
        org_id: uuid.UUID,
        *,
        last_error: str,
        available_at: datetime | None = None,
    ) -> None:
        """Give up publishing (dispatcher's own attempt budget exhausted)."""
        self._session.execute(
            update(OutboxEventORM)
            .where(
                OutboxEventORM.id == event_id,
                OutboxEventORM.organization_id == org_id,
                OutboxEventORM.status == "pending",
            )
            .values(
                dispatch_attempts=OutboxEventORM.dispatch_attempts + 1,
                status="failed",
                last_error=last_error,
                updated_at=func.now(),
            )
        )

    def list_failed(self, org_id: uuid.UUID, *, limit: int = 50) -> list[OutboxEvent]:
        rows = (
            self._session.query(OutboxEventORM)
            .filter(
                OutboxEventORM.organization_id == org_id,
                OutboxEventORM.status == "failed",
            )
            .order_by(OutboxEventORM.updated_at.desc())
            .limit(limit)
            .all()
        )
        return [_to_event(orm) for orm in rows]

    def list_organizations_with_pending_outbox(self, *, limit: int = 100) -> list[uuid.UUID]:
        """Dispatcher discovery through the migration-0005 read policy (ids only)."""
        rows = self._session.execute(
            sql_text(
                """
                SELECT DISTINCT organization_id FROM outbox_events
                WHERE status = 'pending' AND (available_at IS NULL OR available_at <= now())
                LIMIT :limit
                """
            ),
            {"limit": int(limit)},
        ).scalars()
        return [cast(uuid.UUID, row) for row in rows]


class SqlAlchemyWorkerLeaseStore:
    """Named leases on the GLOBAL scheduler_leases table (no RLS, like auth_sessions).

    ``acquire`` is a single atomic upsert: it succeeds when the lease is free,
    expired, or already held by the same owner (renewal). The comparison uses the
    DATABASE clock so processes on different machines agree.
    """

    def __init__(self, session: Session) -> None:
        self._session = session

    def acquire(self, name: str, *, owner: str, lease_seconds: int) -> bool:
        row = self._session.execute(
            sql_text(
                """
                INSERT INTO scheduler_leases (name, lease_until, owner, updated_at)
                VALUES (:name, now() + make_interval(secs => :lease), :owner, now())
                ON CONFLICT (name) DO UPDATE
                SET lease_until = now() + make_interval(secs => :lease),
                    owner = :owner,
                    updated_at = now()
                WHERE scheduler_leases.lease_until < now()
                   OR scheduler_leases.owner = :owner
                RETURNING name
                """
            ),
            {"name": name, "lease": int(lease_seconds), "owner": owner},
        ).first()
        return row is not None

    def list(self) -> list[dict[str, Any]]:
        """All lease rows with DB-clock freshness for the worker-health view."""
        rows = self._session.execute(
            sql_text(
                """
                SELECT name, owner, lease_until, (lease_until > now()) AS fresh
                FROM scheduler_leases ORDER BY name
                """
            )
        )
        return [
            {
                "name": str(row.name),
                "owner": str(row.owner),
                "lease_until": cast(datetime, row.lease_until),
                "fresh": bool(row.fresh),
            }
            for row in rows
        ]
