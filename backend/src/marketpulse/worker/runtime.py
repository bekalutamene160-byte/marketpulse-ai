"""Run-processing runtime: the durable engine behind the ``process_workflow``
actor (Phase 5, blueprint 9.1).

Framework-free on purpose: no dramatiq import here. The actor (``worker.app``)
supplies a database session and a broker sender; this module owns the RULES that
make the exit gate true:

- **Duplicate delivery does not duplicate state.** Every delivery starts with a
  conditional claim (``queued``, or ``running`` with an expired lease). A second
  delivery of the same message claims nothing and returns.
- **Worker restart during work is recoverable.** A claimed run holds a lease
  (``lease_until``, renewed between steps). If the worker dies mid-run, the
  lease expires and the redelivered message re-claims the run.
- **Retries with exponential backoff + jitter; permanent errors never retry.**
  Attempts are counted in PostgreSQL (canonical state, ADR-0003); each retry is
  a fresh broker message scheduled ``retry_delay_seconds`` into the future.
  ``PermanentWorkflowError`` finalizes the run immediately; anything else is
  treated as transient, and when ``attempts >= max_attempts`` the run fails
  with ``WORKFLOW_RETRY_EXHAUSTED``.
- **Cancellation between steps.** The run row is re-read BEFORE each step, so a
  cancel that landed while the worker was busy takes effect at the next
  boundary; unfinished steps are marked ``skipped``.
- **Failures are inspectable.** Every step carries its own status/error_code/
  error_message; the run row carries the terminal error. Nothing lives only in
  logs.

Transaction shape: each mutation is its own short transaction with the tenant
GUC set (``SET LOCAL`` is transaction-scoped under PgBouncer transaction mode),
so no long-lived transaction holds a pooled connection while a step runs.
"""

from __future__ import annotations

import json
import logging
import random
import uuid
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.orm import Session

from marketpulse.application.ports.workflows import WorkflowMessageSender
from marketpulse.application.services.audit import AuditService
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.audit import AuditAction
from marketpulse.domain.entities import WorkflowRun, WorkflowStep
from marketpulse.domain.workflows import PermanentWorkflowError
from marketpulse.infrastructure.db.audit import SqlAlchemyAuditWriter
from marketpulse.infrastructure.db.session import set_tenant_context
from marketpulse.infrastructure.db.workflow_repositories import (
    SqlAlchemyWorkflowRunRepository as Runs,
)
from marketpulse.worker.executors import ExecutorEnv, StepContext, executor_for

logger = logging.getLogger("marketpulse.worker")

#: Terminal run statuses a re-delivery must never overwrite (the claim guard's
#: DB-side conditions already enforce this; this set documents the intent).
_TERMINAL_RUN_STATUSES = frozenset({"succeeded", "failed", "cancelled"})


def retry_delay_seconds(attempt: int, base_seconds: float, *, cap_seconds: float = 3600.0) -> float:
    """Exponential backoff with equal jitter (blueprint 9.1).

    attempt 1 -> base, attempt 2 -> 2*base, ... capped at ``cap_seconds``; the
    jitter splits the window so concurrent failures do not thunder back in
    lockstep. Pure and seeded-testable.
    """
    window = min(cap_seconds, base_seconds * (2 ** max(0, attempt - 1)))
    # random is for scheduling jitter, not cryptography (ruff S311 satisfied).
    return float(window / 2 + random.uniform(0, window / 2))  # noqa: S311


class WorkflowProcessor:
    """Processes one delivered workflow message against PostgreSQL."""

    def __init__(
        self,
        session: Session,
        *,
        sender: WorkflowMessageSender,
        worker: str,
        lease_seconds: int,
        max_backoff_base_seconds: float,
        executor_env: ExecutorEnv | None = None,
    ) -> None:
        self._session = session
        self._sender = sender
        self._worker = worker
        self._lease_seconds = lease_seconds
        self._backoff_base = max_backoff_base_seconds
        # I/O-capable executors (Phase 6 web_collect) need the worker-built env;
        # the demonstration kinds ignore it.
        self._executor_env = executor_env

    def process(self, run_id: uuid.UUID, org_id: uuid.UUID) -> None:
        claimed = self._claim(run_id, org_id)
        if claimed is None:
            # Duplicate delivery, a lost race against another worker, or a run
            # already finished: the message is a no-op (exit gate, third clause).
            logger.info("workflow %s not claimable — nothing to do", run_id)
            return
        run, steps = claimed
        for step in steps:
            current = self._reload(run_id, org_id)
            if current is None or current.status == "cancelled":
                self._skip_remaining(run_id, org_id, steps, step.step_index)
                self._finalize_cancelled(run_id, org_id)
                return
            # Heartbeat: long steps keep their lease alive (9.1).
            self._renew_lease(run_id, org_id)
            self._mark_step_running(step, org_id)
            executor = executor_for(step.step_name)
            try:
                if executor is None:
                    raise PermanentWorkflowError(
                        f"no executor registered for step {step.step_name!r}",
                        error_code="WORKFLOW_STEP_FAILED",
                    )
                result = executor(StepContext(run=run, env=self._executor_env))
            except PermanentWorkflowError as exc:
                # Blueprint 18.2: malformed/unsupported/forbidden input must not
                # spend a retry. Finalize as failed and make it inspectable.
                self._mark_step_failed(step, org_id, exc.error_code, exc.message)
                self._finish_failed(run_id, org_id, exc.error_code, exc.message)
                return
            except Exception as exc:  # transient by default (18.2)
                self._handle_transient(run_id, org_id, run, step, exc)
                return
            self._mark_step_succeeded(step, org_id, result)
        self._finish_succeeded(run_id, org_id)

    # --- transaction helpers: one short tx per mutation, GUC set each time ---

    def _claim(
        self, run_id: uuid.UUID, org_id: uuid.UUID
    ) -> tuple[WorkflowRun, list[WorkflowStep]] | None:
        runs = Runs(self._session)
        self._session.begin()
        set_tenant_context(self._session, TenantContext(organization_id=org_id))
        try:
            claimed = runs.claim(
                run_id, org_id, worker=self._worker, lease_seconds=self._lease_seconds
            )
            self._session.commit()
        except Exception:
            self._session.rollback()
            raise
        if claimed is None:
            return None
        self._session.begin()
        set_tenant_context(self._session, TenantContext(organization_id=org_id))
        try:
            steps = runs.get_steps(run_id, org_id)
            self._session.commit()
        except Exception:
            self._session.rollback()
            raise
        return claimed, steps

    def _reload(self, run_id: uuid.UUID, org_id: uuid.UUID) -> WorkflowRun | None:
        runs = Runs(self._session)
        self._begin_org_tx(org_id)
        try:
            run = runs.get(run_id, org_id)
            self._session.commit()
        except Exception:
            self._session.rollback()
            raise
        return run

    def _skip_remaining(
        self, run_id: uuid.UUID, org_id: uuid.UUID, steps: list[WorkflowStep], from_index: int
    ) -> None:
        runs = Runs(self._session)
        self._begin_org_tx(org_id)
        try:
            now = _utcnow()
            for step in steps:
                if step.step_index >= from_index and step.status in ("pending", "running"):
                    skipped = _step_copy(step, status="skipped", finished_at=now)
                    runs.update_step(skipped, org_id)
            self._session.commit()
        except Exception:
            self._session.rollback()
            raise

    def _finalize_cancelled(self, run_id: uuid.UUID, org_id: uuid.UUID) -> None:
        runs = Runs(self._session)
        self._begin_org_tx(org_id)
        try:
            runs.finalize_cancelled(run_id, org_id)
            self._session.commit()
        except Exception:
            self._session.rollback()
            raise

    def _renew_lease(self, run_id: uuid.UUID, org_id: uuid.UUID) -> None:
        runs = Runs(self._session)
        self._begin_org_tx(org_id)
        try:
            runs.renew_lease(run_id, org_id, worker=self._worker, lease_seconds=self._lease_seconds)
            self._session.commit()
        except Exception:
            self._session.rollback()
            raise

    def _mark_step_running(self, step: WorkflowStep, org_id: uuid.UUID) -> None:
        runs = Runs(self._session)
        self._begin_org_tx(org_id)
        try:
            runs.update_step(
                _step_copy(
                    step,
                    status="running",
                    attempts=step.attempts + 1,
                    started_at=step.started_at or _utcnow(),
                ),
                org_id,
            )
            self._session.commit()
        except Exception:
            self._session.rollback()
            raise

    def _mark_step_succeeded(
        self, step: WorkflowStep, org_id: uuid.UUID, result: dict[str, Any] | None
    ) -> None:
        runs = Runs(self._session)
        self._begin_org_tx(org_id)
        try:
            runs.update_step(
                _step_copy(
                    step,
                    status="succeeded",
                    finished_at=_utcnow(),
                    # The step's own result is small; it rides on the row so the
                    # run detail view can show what each step produced.
                    error_code=None,
                    error_message=_compact_json({"result": result}) if result else None,
                ),
                org_id,
            )
            self._session.commit()
        except Exception:
            self._session.rollback()
            raise

    def _mark_step_failed(
        self, step: WorkflowStep, org_id: uuid.UUID, error_code: str, error_message: str
    ) -> None:
        runs = Runs(self._session)
        self._begin_org_tx(org_id)
        try:
            runs.update_step(
                _step_copy(
                    step,
                    status="failed",
                    finished_at=_utcnow(),
                    error_code=error_code,
                    error_message=error_message,
                ),
                org_id,
            )
            self._session.commit()
        except Exception:
            self._session.rollback()
            raise

    def _handle_transient(
        self,
        run_id: uuid.UUID,
        org_id: uuid.UUID,
        run: WorkflowRun,
        step: WorkflowStep,
        exc: Exception,
    ) -> None:
        runs = Runs(self._session)
        error_code = getattr(exc, "error_code", "WORKFLOW_RETRY_EXHAUSTED")
        message = getattr(exc, "message", str(exc))
        self._begin_org_tx(org_id)
        try:
            runs.update_step(
                _step_copy(
                    step,
                    status="failed",
                    finished_at=_utcnow(),
                    error_code=error_code,
                    error_message=message,
                ),
                org_id,
            )
            self._session.commit()
        except Exception:
            self._session.rollback()
            raise
        if run.attempts >= run.max_attempts:
            # Budget spent: fail inspectably, no further message (9.1).
            self._finish_failed(run_id, org_id, error_code, message)
            return
        delay = retry_delay_seconds(run.attempts, self._backoff_base)
        self._begin_org_tx(org_id)
        try:
            runs.reset_to_queued(run_id, org_id)
            self._session.commit()
        except Exception:
            self._session.rollback()
            raise
        logger.info(
            "workflow %s attempt %s/%s failed transiently — retrying in %.1fs",
            run_id,
            run.attempts,
            run.max_attempts,
            delay,
        )
        # A fresh message IS the retry (PostgreSQL keeps the attempt count).
        self._sender.send(
            "workflow.process",
            {"run_id": str(run_id), "organization_id": str(org_id)},
            delay_seconds=int(delay),
        )

    def _finish_succeeded(self, run_id: uuid.UUID, org_id: uuid.UUID) -> None:
        runs = Runs(self._session)
        self._begin_org_tx(org_id)
        try:
            runs.finish(run_id, org_id, status="succeeded", result={"steps": "all_succeeded"})
            self._record_audit(org_id, AuditAction.WORKFLOW_SUCCEEDED, run_id)
            self._session.commit()
        except Exception:
            self._session.rollback()
            raise

    def _finish_failed(
        self, run_id: uuid.UUID, org_id: uuid.UUID, error_code: str, error_message: str
    ) -> None:
        runs = Runs(self._session)
        self._begin_org_tx(org_id)
        try:
            runs.finish(
                run_id, org_id, status="failed", error_code=error_code, error_message=error_message
            )
            self._record_audit(org_id, AuditAction.WORKFLOW_FAILED, run_id)
            self._session.commit()
        except Exception:
            self._session.rollback()
            raise

    def _record_audit(self, org_id: uuid.UUID, action: AuditAction, run_id: uuid.UUID) -> None:
        AuditService(SqlAlchemyAuditWriter(self._session)).record(
            ctx=TenantContext(organization_id=org_id),
            action=action,
            entity_type="workflow_run",
            entity_id=run_id,
        )

    def _begin_org_tx(self, org_id: uuid.UUID) -> None:
        self._session.begin()
        set_tenant_context(self._session, TenantContext(organization_id=org_id))


# --- small pure helpers (module-level so unit tests can hit them directly) ---


def _compact_json(value: dict[str, Any]) -> str:
    return json.dumps(value, ensure_ascii=False)


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _step_copy(
    step: WorkflowStep,
    *,
    status: str | None = None,
    attempts: int | None = None,
    started_at: datetime | None = None,
    finished_at: datetime | None = None,
    error_code: str | None = None,
    error_message: str | None = None,
) -> WorkflowStep:
    """Steps are frozen dataclasses; a state change is a copy + an UPDATE."""
    return replace(
        step,
        status=status if status is not None else step.status,
        attempts=attempts if attempts is not None else step.attempts,
        started_at=started_at if started_at is not None else step.started_at,
        finished_at=finished_at if finished_at is not None else step.finished_at,
        error_code=error_code if error_code is not None else step.error_code,
        error_message=error_message if error_message is not None else step.error_message,
    )
