"""The notifications API contracts (Phase 9, blueprint §12.5 + FR-080..084).

Reads are for any authenticated member; state transitions (read/ack/resolve),
preferences, rules tuning and manual evaluation are owner/admin writes
(WriteRoleDep). The evaluate endpoint exists for on-demand checks — the same
deterministic evaluators run automatically in the worker after collections.
"""

from __future__ import annotations

import uuid
from datetime import datetime, time
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict, Field

from marketpulse.api.deps import (
    AlertServiceDep,
    DeliveryServiceDep,
    PriceIntelligenceServiceDep,
    TenantContextDep,
    WriteRoleDep,
    require_write_role,
)
from marketpulse.application.ports.alerts import (
    PreferenceSnapshot,
)
from marketpulse.core.errors import AppError, ErrorCode

router = APIRouter(prefix="/notifications", tags=["notifications"])
rules_router = APIRouter(prefix="/alert-rules", tags=["notifications"])
alerts_router = APIRouter(prefix="/alerts", tags=["notifications"])
prefs_router = APIRouter(prefix="/notification-preferences", tags=["notifications"])


class AlertResponse(BaseModel):
    """One notification (§12.3 contract: evidence carries the story)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    rule_type: str
    severity: str
    entity_type: str
    entity_id: uuid.UUID | None
    title: str
    summary: str
    evidence: dict[str, Any]
    dedupe_key: str
    status: str
    created_at: datetime
    read_at: datetime | None
    acknowledged_at: datetime | None
    resolved_at: datetime | None


class RuleResponse(BaseModel):
    """One FR-082 tuning row."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    rule_type: str
    severity: str
    threshold_pct: Decimal | None
    cooldown_minutes: int
    enabled: bool


class RuleUpdateRequest(BaseModel):
    """FR-082: the owner tunes severity, threshold, cool-down, enabled."""

    severity: str | None = None
    threshold_pct: Decimal | None = Field(default=None, ge=0, le=999)
    cooldown_minutes: int | None = Field(default=None, ge=0)
    enabled: bool | None = None


class PrefsResponse(BaseModel):
    """One FR-082 preference row (quiet hours as HH:MM strings)."""

    email_enabled: bool
    quiet_start: str | None
    quiet_end: str | None
    minimum_severity: str
    muted_rule_types: list[str]


class PrefsUpdateRequest(BaseModel):
    """FR-082: email toggle, quiet hours, minimum severity, mutes."""

    email_enabled: bool | None = None
    quiet_start: str | None = None
    quiet_end: str | None = None
    minimum_severity: str | None = None
    muted_rule_types: list[str] | None = None


class EvaluatePriceResponse(BaseModel):
    """The deterministic evaluation outcome (created/suppressed/overflow)."""

    product_id: str
    created: int
    suppressed: int
    digest_overflow: int
    changes_seen: int


class DeliverResponse(BaseModel):
    """FR-084: the honest drain outcome (queued ≠ sent)."""

    sent: int
    skipped: int
    failed: int
    pending_seen: int


def _time_of(value: str | None) -> time | None:
    if value is None:
        return None
    try:
        return time.fromisoformat(value)
    except ValueError as exc:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Quiet hours must be HH:MM (24-hour) strings.",
            status_code=422,
            diagnostic="ALERT_INVALID_QUIET_HOURS",
        ) from exc


@router.get("", response_model=list[AlertResponse])
def list_notifications(
    ctx: TenantContextDep,
    svc: AlertServiceDep,
    status_filter: str | None = Query(default=None, alias="status"),
    rule_type: str | None = None,
) -> list[AlertResponse]:
    """The notification center list, newest first (§7.5 index)."""
    rows = svc.list_notifications(ctx, status=status_filter, rule_type=rule_type)
    return [AlertResponse.model_validate(row, from_attributes=True) for row in rows]


@router.get("/unread-count")
def unread_count(ctx: TenantContextDep, svc: AlertServiceDep) -> dict[str, int]:
    """The badge number (§12.5's unread count)."""
    return {"unread": svc.unread_count(ctx)}


@router.post("/{alert_id}/read", response_model=AlertResponse)
def mark_read(alert_id: uuid.UUID, ctx: TenantContextDep, svc: AlertServiceDep) -> AlertResponse:
    """Mark one notification read (timestamp recorded on the row)."""
    return AlertResponse.model_validate(svc.mark_read(ctx, alert_id), from_attributes=True)


@router.post("/{alert_id}/acknowledge", response_model=AlertResponse)
def acknowledge(alert_id: uuid.UUID, ctx: TenantContextDep, svc: AlertServiceDep) -> AlertResponse:
    """Acknowledge (FR-081's read/acknowledged state)."""
    return AlertResponse.model_validate(svc.acknowledge(ctx, alert_id), from_attributes=True)


@router.post("/{alert_id}/resolve", response_model=AlertResponse)
def resolve(
    alert_id: uuid.UUID,
    ctx: TenantContextDep,
    svc: AlertServiceDep,
    role: WriteRoleDep,
) -> AlertResponse:
    """Resolve — the terminal state (§12.4's resolve); an owner/admin action."""
    require_write_role(role)
    return AlertResponse.model_validate(svc.resolve(ctx, alert_id), from_attributes=True)


@rules_router.get("", response_model=list[RuleResponse])
def list_rules(ctx: TenantContextDep, svc: AlertServiceDep) -> list[RuleResponse]:
    """The FR-082 tuning rows (defaults ensured on first use)."""
    return [RuleResponse.model_validate(row, from_attributes=True) for row in svc.list_rules(ctx)]


@rules_router.patch("/{rule_id}", response_model=RuleResponse)
def update_rule(
    rule_id: uuid.UUID,
    body: RuleUpdateRequest,
    ctx: TenantContextDep,
    svc: AlertServiceDep,
    role: WriteRoleDep,
) -> RuleResponse:
    """Tune one rule (FR-082)."""
    require_write_role(role)
    updated = svc.update_rule(
        ctx,
        rule_id,
        severity=body.severity,
        threshold_pct=body.threshold_pct,
        cooldown_minutes=body.cooldown_minutes,
        enabled=body.enabled,
    )
    return RuleResponse.model_validate(updated, from_attributes=True)


@prefs_router.get("", response_model=PrefsResponse)
def get_preferences(ctx: TenantContextDep, svc: AlertServiceDep) -> PrefsResponse:
    """The caller's FR-082 row (defaults created on first read)."""
    prefs = svc.get_preferences(ctx)
    return _prefs_response(prefs)


@prefs_router.put("", response_model=PrefsResponse)
def update_preferences(
    body: PrefsUpdateRequest,
    ctx: TenantContextDep,
    svc: AlertServiceDep,
    role: WriteRoleDep,
) -> PrefsResponse:
    """Tune the caller's preferences (FR-082)."""
    require_write_role(role)
    prefs = svc.update_preferences(
        ctx,
        email_enabled=body.email_enabled,
        quiet_start=_time_of(body.quiet_start),
        quiet_end=_time_of(body.quiet_end),
        minimum_severity=body.minimum_severity,
        muted_rule_types=body.muted_rule_types,
    )
    return _prefs_response(prefs)


def _prefs_response(prefs: PreferenceSnapshot) -> PrefsResponse:
    return PrefsResponse(
        email_enabled=prefs.email_enabled,
        quiet_start=prefs.quiet_start.isoformat(timespec="minutes") if prefs.quiet_start else None,
        quiet_end=prefs.quiet_end.isoformat(timespec="minutes") if prefs.quiet_end else None,
        minimum_severity=prefs.minimum_severity,
        muted_rule_types=sorted(prefs.muted_rule_types),
    )


@alerts_router.post("/evaluate/price-changes", response_model=EvaluatePriceResponse)
def evaluate_price_changes(
    body: dict[str, Any],
    ctx: TenantContextDep,
    svc: AlertServiceDep,
    price_svc: PriceIntelligenceServiceDep,
    role: WriteRoleDep,
) -> EvaluatePriceResponse:
    """On-demand deterministic evaluation for one product (same code as the worker)."""
    require_write_role(role)
    raw = body.get("product_id")
    if not raw:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "The request body needs product_id.",
            status_code=422,
            diagnostic="ALERT_EVALUATE_MISSING_PRODUCT",
        )
    try:
        product_id = uuid.UUID(str(raw))
    except ValueError as exc:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "product_id is not a UUID.",
            status_code=422,
            diagnostic="ALERT_EVALUATE_MISSING_PRODUCT",
        ) from exc
    outcome = svc.evaluate_price_changes_for_product(ctx, product_id, price_svc)
    return EvaluatePriceResponse(**outcome)


@alerts_router.post("/deliver-pending", response_model=DeliverResponse)
def deliver_pending(
    ctx: TenantContextDep,
    svc: DeliveryServiceDep,
    role: WriteRoleDep,
) -> DeliverResponse:
    """Drain the org's PENDING email deliveries (each attempt recorded, FR-084)."""
    require_write_role(role)
    return DeliverResponse(**svc.deliver_pending(ctx))
