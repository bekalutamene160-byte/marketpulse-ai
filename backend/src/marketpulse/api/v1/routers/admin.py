"""Admin/ops endpoints (Phase 5, blueprint 14.1 Admin/ops + 9.1).

OWNER/ADMIN only: these views expose failure diagnostics and infrastructure
state. ``/admin/failed-jobs`` is the blueprint's inspectability surface — failed
workflow runs AND failed outbox publications, with error codes and messages, so
a failure is a query, never a log dive. ``/admin/worker-health`` turns the
scheduler lease into a heartbeat: a fresh ``outbox_dispatcher`` lease means a
live worker; a stale one means runs will sit queued until a worker starts.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel

from marketpulse.api.deps import (
    TenantContextDep,
    WorkflowServiceDep,
    WriteRoleDep,
    require_write_role,
)

router = APIRouter(tags=["admin"])


class FailedWorkflowRunResponse(BaseModel):
    id: str
    run_kind: str
    status: str
    attempts: int
    max_attempts: int
    error_code: str | None
    error_message: str | None
    queued_at: datetime
    finished_at: datetime | None


class FailedOutboxEventResponse(BaseModel):
    id: str
    event_type: str
    status: str
    dispatch_attempts: int
    last_error: str | None
    created_at: datetime


class FailedJobsResponse(BaseModel):
    runs: list[FailedWorkflowRunResponse]
    outbox_events: list[FailedOutboxEventResponse]


class LeaseViewResponse(BaseModel):
    name: str
    owner: str
    lease_until: datetime
    fresh: bool


class WorkerHealthResponse(BaseModel):
    leases: list[LeaseViewResponse]
    runs_by_status: dict[str, int]


@router.get("/admin/failed-jobs", response_model=FailedJobsResponse)
def list_failed_jobs(
    ctx: TenantContextDep,
    svc: WorkflowServiceDep,
    role: WriteRoleDep,
) -> FailedJobsResponse:
    """Failed workflow runs and failed outbox publications (owner/admin only)."""
    require_write_role(role)
    return FailedJobsResponse(
        runs=[
            FailedWorkflowRunResponse(
                id=str(run.id),
                run_kind=run.run_kind,
                status=run.status,
                attempts=run.attempts,
                max_attempts=run.max_attempts,
                error_code=run.error_code,
                error_message=run.error_message,
                queued_at=run.queued_at,
                finished_at=run.finished_at,
            )
            for run in svc.list_failed(ctx)
        ],
        outbox_events=[
            FailedOutboxEventResponse(
                id=str(event.id),
                event_type=event.event_type,
                status=event.status,
                dispatch_attempts=event.dispatch_attempts,
                last_error=event.last_error,
                created_at=event.created_at,
            )
            for event in svc.failed_outbox(ctx)
        ],
    )


@router.get("/admin/worker-health", response_model=WorkerHealthResponse)
def worker_health(
    ctx: TenantContextDep,
    svc: WorkflowServiceDep,
    role: WriteRoleDep,
) -> WorkerHealthResponse:
    """Scheduler-lease freshness (the worker heartbeat) + run counters."""
    require_write_role(role)
    health = svc.worker_health(ctx)
    leases: list[dict[str, Any]] = health["leases"]
    return WorkerHealthResponse(
        leases=[LeaseViewResponse.model_validate(lease) for lease in leases],
        runs_by_status=health["runs_by_status"],
    )
