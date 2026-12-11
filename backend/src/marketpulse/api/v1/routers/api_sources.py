"""Authorized-API connection routes (Phase 14, FR-010/FR-011/FR-014 + §8.8).

Owner-facing lifecycle for connecting a WooCommerce-style store: connect
(credentials are stored ENCRYPTED and never returned — the webhook secret is
shown exactly ONCE in the connect response), inspect (the bounded capability
probe, FR-011), approve (the gate; binds the category), sync-now, rotate the
webhook secret (§15.6 rotation), read receipts, disconnect.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, Header, Request, status
from pydantic import BaseModel, ConfigDict, Field

from marketpulse.api.deps import (
    ClockDep,
    DbSessionDep,
    SettingsDep,
    TenantContextDep,
    WorkflowServiceDep,
    WriteRoleDep,
    get_audit_service,
    require_write_role,
)
from marketpulse.application.services.api_sources import ApiSourceConnectionService
from marketpulse.application.services.audit import AuditService
from marketpulse.config import Settings
from marketpulse.core.crypto import CredentialCrypto
from marketpulse.core.errors import AppError, ErrorCode
from marketpulse.domain.workflows import RunKind
from marketpulse.infrastructure.connectors.woocommerce_client import WooCommerceClient
from marketpulse.infrastructure.db.web_repositories import (
    SqlAlchemySourceCapabilityRepository,
    SqlAlchemyWebSourceRepository,
)
from marketpulse.infrastructure.db.webhook_repositories import (
    SqlAlchemySourceCredentialRepository,
    SqlAlchemyWebhookEventRepository,
)

router = APIRouter(prefix="/sources/api", tags=["api-sources"])


def absolute_webhook_url(request: Request, settings: Settings, path: str) -> str:
    """Build the FULL delivery URL a store admin will accept — never a bare path.

    The NexaTech demo store's admin (like WooCommerce itself) validates the
    webhook URL is an absolute http(s) URL and REJECTS anything else ('The URL
    must be http(s)'). v7 fix for the observed live failure: the service only
    knows the path, so the router — which sees the request — builds
    ``base + path`` from MP_PUBLIC_BASE_URL when configured (reverse proxies
    rewrite the Host header, so the request URL lies there), else from the
    request's own base URL. The result is shape-checked: a non-absolute URL can
    never be returned to a user again, it fails loudly instead.
    """
    base = (settings.public_base_url or str(request.base_url)).rstrip("/")
    url = f"{base}{path}"
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise AppError(
            ErrorCode.INTERNAL_ERROR,
            "Could not build a valid webhook delivery URL. Please report this.",
            status_code=500,
            diagnostic=f"webhook url built as {url!r} is not absolute http(s)",
        )
    return url


class ApiConnectRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    base_url: str = Field(min_length=1, max_length=500)
    consumer_key: str = Field(min_length=1, max_length=256)
    consumer_secret: str = Field(min_length=1, max_length=256)


class ApiApproveRequest(BaseModel):
    category_slug: str = Field(min_length=1, max_length=64)


class SourceSnapshotResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    name: str
    source_type: str
    is_customer_owned: bool
    status: str
    source_url: str | None
    capability_report: dict[str, Any] | None
    last_inspected_at: Any | None = None
    last_sync_at: Any | None = None
    last_sync_ok_at: Any | None = None
    last_sync_error_code: str | None = None
    last_sync_error_message: str | None = None
    sync_failure_streak: int
    sync_cadence_seconds: int | None
    next_sync_at: Any | None = None
    sync_category_slug: str | None
    created_at: Any
    updated_at: Any


class ApiConnectResponse(BaseModel):
    source: SourceSnapshotResponse
    webhook_url: str
    webhook_secret: str  # shown EXACTLY ONCE (FR-014)
    consumer_key_hint: str


class ApiSourceDetailResponse(BaseModel):
    source: SourceSnapshotResponse
    webhook_url: str
    consumer_key_hint: str | None
    credentials_stored: bool
    is_demo_data: bool


class ApiRotateResponse(BaseModel):
    webhook_secret: str  # shown EXACTLY ONCE
    webhook_url: str


def get_api_source_connection_service(
    session: DbSessionDep,
    audit: Annotated[AuditService, Depends(get_audit_service)],
    clock: ClockDep,
    settings: SettingsDep,
) -> ApiSourceConnectionService:
    """The connection lifecycle on the caller's tenant-scoped session."""
    key = settings.credentials_key.get_secret_value() if settings.credentials_key else None
    return ApiSourceConnectionService(
        web_sources=SqlAlchemyWebSourceRepository(session),
        credentials=SqlAlchemySourceCredentialRepository(session),
        receipts=SqlAlchemyWebhookEventRepository(session),
        capabilities=SqlAlchemySourceCapabilityRepository(session),
        crypto=CredentialCrypto(key),
        audit=audit,
        clock=clock,
        client=WooCommerceClient(timeout_seconds=settings.web_timeout_seconds),
    )


ApiConnectionServiceDep = Annotated[
    ApiSourceConnectionService, Depends(get_api_source_connection_service)
]


@router.post("", response_model=ApiConnectResponse, status_code=status.HTTP_201_CREATED)
def connect_store(
    body: ApiConnectRequest,
    request: Request,
    ctx: TenantContextDep,
    service: ApiConnectionServiceDep,
    role: WriteRoleDep,
    settings: SettingsDep,
) -> ApiConnectResponse:
    """Connect an authorized-API store: credentials encrypted at rest (FR-014).

    The webhook secret in this response is the ONLY time it is ever returned —
    paste it into the store's webhook settings, then register the webhook URL
    (an ABSOLUTE http(s) URL — the store admin rejects bare paths, v7 fix).
    """
    require_write_role(role)
    created = service.connect(
        ctx,
        name=body.name,
        base_url=body.base_url,
        consumer_key=body.consumer_key,
        consumer_secret=body.consumer_secret,
    )
    return ApiConnectResponse(
        source=SourceSnapshotResponse.model_validate(created.source),
        webhook_url=absolute_webhook_url(request, settings, created.webhook_url),
        webhook_secret=created.webhook_secret,
        consumer_key_hint=created.consumer_key_hint,
    )


@router.post("/{source_id}/inspect", response_model=dict[str, Any])
def inspect_store(
    source_id: uuid.UUID,
    ctx: TenantContextDep,
    service: ApiConnectionServiceDep,
    role: WriteRoleDep,
) -> dict[str, Any]:
    """FR-011's bounded capability probe: what can and cannot be imported."""
    require_write_role(role)
    return service.inspect(ctx, source_id)


@router.post("/{source_id}/approve", response_model=SourceSnapshotResponse)
def approve_store(
    source_id: uuid.UUID,
    body: ApiApproveRequest,
    ctx: TenantContextDep,
    service: ApiConnectionServiceDep,
    role: WriteRoleDep,
) -> SourceSnapshotResponse:
    """The gate: capabilities must be reported first; binds the category."""
    require_write_role(role)
    snapshot = service.approve(ctx, source_id, category_slug=body.category_slug)
    return SourceSnapshotResponse.model_validate(snapshot)


@router.post(
    "/{source_id}/sync",
    response_model=dict[str, Any],
    status_code=status.HTTP_202_ACCEPTED,
)
def sync_store(
    source_id: uuid.UUID,
    ctx: TenantContextDep,
    service: ApiConnectionServiceDep,
    workflows: WorkflowServiceDep,
    role: WriteRoleDep,
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
) -> dict[str, Any]:
    """Sync now: one durable ``api.sync`` run (bounded full catalogue).

    A repeated Idempotency-Key returns the existing run with duplicate=true —
    a double click can never double-import (§14.2).
    """
    require_write_role(role)
    snapshot = service.validate_sync_ready(ctx, source_id)
    result = workflows.enqueue(
        ctx,
        run_kind=RunKind.API_SYNC.value,
        payload={
            "source_id": str(source_id),
            "category_slug": snapshot.sync_category_slug,
        },
        idempotency_key=idempotency_key,
    )
    return {
        "workflow_run_id": str(result.run.id),
        "status": result.run.status,
        "duplicate": result.duplicate,
    }


@router.post("/{source_id}/rotate-webhook-secret", response_model=ApiRotateResponse)
def rotate_webhook_secret(
    source_id: uuid.UUID,
    request: Request,
    ctx: TenantContextDep,
    service: ApiConnectionServiceDep,
    role: WriteRoleDep,
    settings: SettingsDep,
) -> ApiRotateResponse:
    """§15.6 rotation: the new secret is shown exactly once (audited)."""
    require_write_role(role)
    secret = service.rotate_webhook_secret(ctx, source_id)
    return ApiRotateResponse(
        webhook_secret=secret,
        webhook_url=absolute_webhook_url(
            request, settings, f"/api/v1/webhooks/woocommerce/{source_id}"
        ),
    )


@router.get("/{source_id}", response_model=ApiSourceDetailResponse)
def get_connection_detail(
    source_id: uuid.UUID,
    request: Request,
    ctx: TenantContextDep,
    service: ApiConnectionServiceDep,
    settings: SettingsDep,
) -> ApiSourceDetailResponse:
    """Connection detail; secrets NEVER return (masked hints only, FR-014)."""
    detail = service.detail(ctx, source_id)
    return ApiSourceDetailResponse(
        source=SourceSnapshotResponse.model_validate(detail["source"]),
        webhook_url=absolute_webhook_url(request, settings, str(detail["webhook_url"])),
        consumer_key_hint=detail["consumer_key_hint"],
        credentials_stored=bool(detail["credentials_stored"]),
        is_demo_data=bool(detail["is_demo_data"]),
    )


@router.get("/{source_id}/webhook-events", response_model=list[dict[str, Any]])
def list_webhook_receipts(
    source_id: uuid.UUID,
    ctx: TenantContextDep,
    service: ApiConnectionServiceDep,
) -> list[dict[str, Any]]:
    """The connection's delivery log: what arrived, when, and what it caused."""
    return service.receipts(ctx, source_id)


@router.delete("/{source_id}", status_code=status.HTTP_204_NO_CONTENT)
def disconnect_store(
    source_id: uuid.UUID,
    ctx: TenantContextDep,
    service: ApiConnectionServiceDep,
    role: WriteRoleDep,
) -> None:
    """Disconnect: future collection stops; credentials and events cascade."""
    require_write_role(role)
    service.disconnect(ctx, source_id)
