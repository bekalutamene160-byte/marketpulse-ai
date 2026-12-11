"""Source endpoints (Phase 3 provenance roots + Phase 6 web lifecycle).

Phase 3's provenance endpoints are unchanged (list/create). Phase 6 adds the
public-website connection lifecycle of blueprint 8.2: register (URL shape
validated; the SSRF checks run at inspection), INSPECT (bounded, synchronous —
the honest capability report), APPROVE (the gate: category binding + optional
cadence), PAUSE/RESUME (9.4), SYNC (202 via the durable workflow machinery,
Idempotency-Key required — the API never touches the broker, ADR-0003), and a
detail view exposing status, capability snapshot and sync health.

Writes are owner/admin (FR-003, server-enforced).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Header, status
from pydantic import BaseModel, ConfigDict, Field

from marketpulse.api.deps import (
    CatalogueServiceDep,
    TenantContextDep,
    WebInspectionConnectorDep,
    WebIntakeServiceDep,
    WorkflowServiceDep,
    WriteRoleDep,
    require_write_role,
)
from marketpulse.api.v1.routers.workflows import WorkflowEnqueueResponse
from marketpulse.core.errors import AppError, ErrorCode
from marketpulse.domain.workflows import RunKind

router = APIRouter(prefix="/sources", tags=["catalogue"])


class SourceResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    name: str
    source_type: str
    is_customer_owned: bool
    created_at: datetime
    updated_at: datetime


class CreateSourceRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    source_type: str = Field(default="manual", pattern="^(manual|csv|web|api)$")


class CreateWebSourceRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    source_url: str = Field(
        min_length=8, max_length=2000, examples=["https://example.com/catalogue"]
    )
    is_customer_owned: bool = True


class WebSourceDetailResponse(BaseModel):
    """The lifecycle view: identity + Phase 6 status/report/health fields."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    name: str
    source_type: str
    is_customer_owned: bool
    status: str
    source_url: str | None
    capability_report: dict[str, Any] | None
    last_inspected_at: datetime | None
    last_sync_at: datetime | None
    last_sync_ok_at: datetime | None
    last_sync_error_code: str | None
    last_sync_error_message: str | None
    sync_failure_streak: int
    sync_cadence_seconds: int | None
    next_sync_at: datetime | None
    sync_category_slug: str | None
    created_at: datetime
    updated_at: datetime


class ApproveSourceRequest(BaseModel):
    category_slug: str = Field(min_length=1, max_length=64)
    cadence_seconds: int | None = Field(default=None, ge=3600, le=604800)


class ScheduleUpdateRequest(BaseModel):
    """§9.4: cadence in seconds (1h..7d) or null for manual-only sync."""

    cadence_seconds: int | None = Field(default=None, ge=3600, le=604800)


@router.get("", response_model=list[SourceResponse])
def list_sources(ctx: TenantContextDep, svc: CatalogueServiceDep) -> list[SourceResponse]:
    return [SourceResponse.model_validate(s) for s in svc.list_sources(ctx)]


@router.post("", response_model=SourceResponse, status_code=status.HTTP_201_CREATED)
def create_source(
    ctx: TenantContextDep,
    svc: CatalogueServiceDep,
    role: WriteRoleDep,
    body: CreateSourceRequest,
) -> SourceResponse:
    require_write_role(role)
    source = svc.create_source(ctx=ctx, name=body.name, source_type=body.source_type)
    return SourceResponse.model_validate(source)


# --- Phase 6: the website connection lifecycle (8.2) -------------------------


@router.post("/web", response_model=WebSourceDetailResponse, status_code=status.HTTP_201_CREATED)
def register_web_source(
    ctx: TenantContextDep,
    intake: WebIntakeServiceDep,
    role: WriteRoleDep,
    body: CreateWebSourceRequest,
) -> WebSourceDetailResponse:
    """Register a public-website source: starts ``pending`` until inspection."""
    require_write_role(role)
    registered = intake.register(
        ctx,
        name=body.name,
        source_url=body.source_url,
        is_customer_owned=body.is_customer_owned,
    )
    detail = intake.get_detail(ctx, registered.source_id)
    if detail is None:  # unrepresentable: just inserted in this transaction
        raise AppError(
            ErrorCode.INTERNAL_ERROR,
            "Registration vanished mid-request.",
            status_code=500,
        )
    return WebSourceDetailResponse.model_validate(detail, from_attributes=True)


@router.post("/{source_id}/inspect", response_model=dict[str, Any])
def inspect_source(
    source_id: uuid.UUID,
    ctx: TenantContextDep,
    intake: WebIntakeServiceDep,
    connector: WebInspectionConnectorDep,
    role: WriteRoleDep,
) -> dict[str, Any]:
    """Bounded inspection → the honest capability report (8.2 steps 1-7).

    Forbidden URLs / access denials surface as 422 (message says why; the
    stable code is logged as ``diagnostic`` and persisted on the source row's
    capability report — that row is what the UI reacts to); transient network
    failures as 503 (nothing changed, a retry can succeed).
    """
    require_write_role(role)
    return intake.inspect(ctx, source_id, connector=connector)


@router.post("/{source_id}/approve", response_model=WebSourceDetailResponse)
def approve_source(
    source_id: uuid.UUID,
    ctx: TenantContextDep,
    intake: WebIntakeServiceDep,
    role: WriteRoleDep,
    body: ApproveSourceRequest,
) -> WebSourceDetailResponse:
    """The approval gate (8.2 step 8): category binding + optional cadence."""
    require_write_role(role)
    detail = intake.approve(
        ctx, source_id, category_slug=body.category_slug, cadence_seconds=body.cadence_seconds
    )
    return WebSourceDetailResponse.model_validate(detail, from_attributes=True)


@router.post("/{source_id}/pause", response_model=WebSourceDetailResponse)
def pause_source(
    source_id: uuid.UUID,
    ctx: TenantContextDep,
    intake: WebIntakeServiceDep,
    role: WriteRoleDep,
) -> WebSourceDetailResponse:
    require_write_role(role)
    return WebSourceDetailResponse.model_validate(
        intake.pause(ctx, source_id), from_attributes=True
    )


@router.post("/{source_id}/resume", response_model=WebSourceDetailResponse)
def resume_source(
    source_id: uuid.UUID,
    ctx: TenantContextDep,
    intake: WebIntakeServiceDep,
    role: WriteRoleDep,
) -> WebSourceDetailResponse:
    require_write_role(role)
    return WebSourceDetailResponse.model_validate(
        intake.resume(ctx, source_id), from_attributes=True
    )


@router.post(
    "/{source_id}/sync",
    response_model=WorkflowEnqueueResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def sync_source(
    source_id: uuid.UUID,
    ctx: TenantContextDep,
    intake: WebIntakeServiceDep,
    workflows: WorkflowServiceDep,
    role: WriteRoleDep,
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
) -> WorkflowEnqueueResponse:
    """Sync now: one durable ``web.collect`` run (202, Idempotency-Key required).

    The same machinery the dispatcher's scheduled sweep uses; a repeated key
    returns the existing run with ``duplicate: true``.
    """
    require_write_role(role)
    snapshot = intake.validate_syncable(ctx, source_id)
    result = workflows.enqueue(
        ctx,
        run_kind=RunKind.WEB_COLLECT.value,
        payload={"source_id": str(source_id), "category_slug": snapshot.sync_category_slug},
        idempotency_key=idempotency_key,
    )
    return WorkflowEnqueueResponse(
        workflow_run_id=result.run.id, status=result.run.status, duplicate=result.duplicate
    )


@router.put("/{source_id}/schedule", response_model=WebSourceDetailResponse)
def update_source_schedule(
    source_id: uuid.UUID,
    body: ScheduleUpdateRequest,
    ctx: TenantContextDep,
    intake: WebIntakeServiceDep,
    role: WriteRoleDep,
) -> WebSourceDetailResponse:
    """Phase 13 (§13.9's monitoring frequency, §9.4): set or clear the cadence.

    A cadence schedules recurring collection (next run = now + cadence);
    ``null`` returns the source to manual-sync only. The service validates the
    bounds (§9.4's conservative defaults) and audits the change.
    """
    require_write_role(role)
    snapshot = intake.update_cadence(ctx, source_id, body.cadence_seconds)
    return WebSourceDetailResponse.model_validate(snapshot)


@router.get("/{source_id}", response_model=WebSourceDetailResponse)
def get_source_detail(
    source_id: uuid.UUID,
    ctx: TenantContextDep,
    intake: WebIntakeServiceDep,
) -> WebSourceDetailResponse:
    """One source's lifecycle detail: status, capability report, sync health."""
    detail = intake.get_detail(ctx, source_id)
    if detail is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            "The source does not exist for this organization.",
            status_code=404,
            diagnostic=f"source {source_id} not visible to org {ctx.organization_id}",
        )
    return WebSourceDetailResponse.model_validate(detail, from_attributes=True)
