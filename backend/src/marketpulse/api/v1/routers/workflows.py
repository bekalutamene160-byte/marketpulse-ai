"""Workflow endpoints (Phase 5, blueprint 9.1 + 14.2 + 20 Phase 5 exit gate).

Enqueue answers **202 Accepted** with a ``workflow_run_id`` (blueprint 14.2:
background workflows), and REQUIRES an ``Idempotency-Key`` header — a repeated
key returns the EXISTING run with ``duplicate: true`` and changes nothing. The
API process never touches the broker: the run and its outbox event are written
in one transaction and the worker's lease-held dispatcher publishes (ADR-0004).

Reads are tenant-scoped like every other endpoint and show the full machinery:
status, attempts, per-step outcomes, error codes — "failed jobs are inspectable"
is a GET, not a log dive. Cancellation is cooperative: a queued run stops
immediately; a running one stops at the next step boundary.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Header, Query, status
from pydantic import BaseModel, ConfigDict, Field

from marketpulse.api.deps import (
    TenantContextDep,
    WorkflowServiceDep,
    WriteRoleDep,
    require_write_role,
)
from marketpulse.core.errors import AppError, ErrorCode

router = APIRouter(tags=["workflows"])


class WorkflowEnqueueRequest(BaseModel):
    run_kind: str = Field(min_length=1, max_length=64, examples=["system.ping"])
    payload: dict[str, Any] | None = Field(
        default=None, description="small JSON object the run carries"
    )


class WorkflowEnqueueResponse(BaseModel):
    workflow_run_id: uuid.UUID
    status: str  # "queued"
    duplicate: bool  # True when the Idempotency-Key matched an existing run


class WorkflowStepResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    run_id: uuid.UUID
    step_index: int
    step_name: str
    status: str
    attempts: int
    started_at: datetime | None
    finished_at: datetime | None
    error_code: str | None
    error_message: str | None


class WorkflowRunResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    run_kind: str
    status: str
    attempts: int
    max_attempts: int
    payload: dict[str, Any]
    result: dict[str, Any] | None
    idempotency_key: str | None
    error_code: str | None
    error_message: str | None
    lease_owner: str | None
    lease_until: datetime | None
    queued_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class WorkflowRunDetailResponse(BaseModel):
    run: WorkflowRunResponse
    steps: list[WorkflowStepResponse]


@router.post(
    "/workflows",
    response_model=WorkflowEnqueueResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def enqueue_workflow(
    ctx: TenantContextDep,
    svc: WorkflowServiceDep,
    role: WriteRoleDep,
    body: WorkflowEnqueueRequest,
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
) -> WorkflowEnqueueResponse:
    """Queue one durable workflow run (202 + workflow_run_id, blueprint 14.2).

    The ``Idempotency-Key`` header is REQUIRED; the same key returns the same
    run with ``duplicate: true`` instead of enqueuing twice.
    """
    require_write_role(role)
    result = svc.enqueue(
        ctx, run_kind=body.run_kind, payload=body.payload, idempotency_key=idempotency_key
    )
    return WorkflowEnqueueResponse(
        workflow_run_id=result.run.id, status=result.run.status, duplicate=result.duplicate
    )


@router.get("/workflows", response_model=list[WorkflowRunResponse])
def list_workflows(
    ctx: TenantContextDep,
    svc: WorkflowServiceDep,
    run_status: Annotated[str | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[WorkflowRunResponse]:
    """Workflow history, newest first, optionally filtered by status."""
    return [
        WorkflowRunResponse.model_validate(run)
        for run in svc.list_runs(ctx, status=run_status, limit=limit, offset=offset)
    ]


@router.get("/workflows/{run_id}", response_model=WorkflowRunDetailResponse)
def get_workflow(
    run_id: uuid.UUID,
    ctx: TenantContextDep,
    svc: WorkflowServiceDep,
) -> WorkflowRunDetailResponse:
    """One run with its steps — attempts, per-step outcomes, error context."""
    detail = svc.get(ctx, run_id)
    if detail is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            "Workflow run not found.",
            status_code=404,
            diagnostic=f"run {run_id} not visible to org {ctx.organization_id}",
        )
    run, steps = detail
    return WorkflowRunDetailResponse(
        run=WorkflowRunResponse.model_validate(run),
        steps=[WorkflowStepResponse.model_validate(step) for step in steps],
    )


@router.post("/workflows/{run_id}/cancel", response_model=WorkflowRunResponse)
def cancel_workflow(
    run_id: uuid.UUID,
    ctx: TenantContextDep,
    svc: WorkflowServiceDep,
    role: WriteRoleDep,
) -> WorkflowRunResponse:
    """Cancel a queued run now; a running run stops at the next step boundary."""
    require_write_role(role)
    cancelled = svc.cancel(ctx, run_id)
    if cancelled is None:
        existing = svc.get(ctx, run_id)
        if existing is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                "Workflow run not found.",
                status_code=404,
                diagnostic=f"run {run_id} not visible to org {ctx.organization_id}",
            )
        raise AppError(
            ErrorCode.CONFLICT,
            f"The run is already {existing[0].status} and cannot be cancelled.",
            status_code=409,
            diagnostic=f"run {run_id} is terminal ({existing[0].status})",
        )
    return WorkflowRunResponse.model_validate(cancelled)


@router.post("/workflows/{run_id}/replay", response_model=WorkflowEnqueueResponse)
def replay_workflow(
    run_id: uuid.UUID,
    ctx: TenantContextDep,
    svc: WorkflowServiceDep,
    role: WriteRoleDep,
) -> WorkflowEnqueueResponse:
    """Phase 13 admin control (§9.1): re-run a FAILED run's work as a NEW run.

    The failed row is history and is never rewritten; the replay is the same
    kind + payload with the derived idempotency key ``replay:{run_id}``, so a
    second replay returns the SAME new run (``duplicate=true``) and can never
    double-enqueue. Only owners/admins may replay, after checking the cause.
    """
    require_write_role(role)
    result = svc.replay(ctx, run_id)
    return WorkflowEnqueueResponse(
        workflow_run_id=result.run.id, status=result.run.status, duplicate=result.duplicate
    )
