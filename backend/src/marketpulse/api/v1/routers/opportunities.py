"""The opportunities API contracts (Phase 11, blueprint §13.7 + §14 + FR-061).

The §14 contract verbatim: ``GET /opportunities``, ``GET /opportunities/{id}``,
``POST /opportunities/refresh``, ``PATCH /opportunities/{id}/status`` — plus
``GET/PATCH /opportunities/settings`` because FR-061 makes weights and fit
CONFIGURABLE, and configuration needs a documented, owner-guarded way in.
Reads are for any authenticated member; every write (refresh, status,
settings) is owner/admin only. The wire shape carries the full factor
breakdown (value, weight, availability, missing reason, input summary) so the
score is reproducible FROM the response — the exit gate on the wire.
"""

from __future__ import annotations

import uuid
from dataclasses import asdict
from datetime import datetime
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field

from marketpulse.api.deps import (
    OpportunityServiceDep,
    TenantContextDep,
    WriteRoleDep,
    require_write_role,
)
from marketpulse.application.ports.opportunities import OpportunitySettingsSnapshot
from marketpulse.domain.opportunities import (
    DEFAULT_WEIGHTS,
    LIMITATIONS_TEXT,
    SCORE_VERSION,
    FactorKey,
    OpportunitySnapshot,
)

router = APIRouter(prefix="/opportunities", tags=["opportunities"])


class FactorRow(BaseModel):
    """One factor of the breakdown — weights DISPLAYED (FR-061)."""

    key: str
    value: float
    weight: float
    available: bool
    missing_reason: str | None
    input_summary: str


class OpportunityResponse(BaseModel):
    """One candidate — score and confidence SEPARATE (FR-062)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    category_slug: str
    display_name: str
    score: float
    confidence: float
    status: str
    score_version: int
    factor_breakdown: list[FactorRow]
    why: str
    assumptions: str
    limitations: str
    validate_next: str
    owner_notes: str | None
    created_at: datetime
    updated_at: datetime


class EvidenceResponse(BaseModel):
    """One explicit evidence link (supporting or contradicting, §10.5)."""

    id: str
    kind: str
    source_type: str
    ref: dict[str, Any]
    summary: str


class RefreshResponse(BaseModel):
    """The honest refresh outcome (counts, never inflated)."""

    generated: int
    updated: int
    preserved: int
    skipped_rejected: int
    score_version: int = SCORE_VERSION


class StatusUpdateRequest(BaseModel):
    status: str
    owner_notes: str | None = Field(default=None, max_length=2000)


class SettingsResponse(BaseModel):
    weights: dict[str, float]
    fit_categories: list[dict[str, Any]]
    location: str | None
    customer_segment: str | None
    updated_at: datetime

    @classmethod
    def from_snapshot(cls, snapshot: OpportunitySettingsSnapshot) -> SettingsResponse:
        return cls(
            weights=snapshot.weights,
            fit_categories=snapshot.fit_categories,
            location=snapshot.location,
            customer_segment=snapshot.customer_segment,
            updated_at=snapshot.updated_at,
        )


class SettingsUpdateRequest(BaseModel):
    weights: dict[str, float]
    fit_categories: list[dict[str, Any]] = Field(default_factory=list)
    location: str | None = Field(default=None, max_length=120)
    customer_segment: str | None = None


class FitCategorySuggestion(BaseModel):
    """A category from the workspace's own catalogue, offered for the fit list."""

    slug: str
    display_name: str


@router.get("", response_model=list[OpportunityResponse])
def list_opportunities(
    ctx: TenantContextDep,
    svc: OpportunityServiceDep,
    status: str | None = None,
    category_slug: str | None = None,
) -> list[OpportunityResponse]:
    """The ranked candidate list (§14's GET /opportunities)."""
    rows = svc.list(ctx, status=status, category_slug=category_slug)
    return [_to_response(row) for row in rows]


@router.get("/settings", response_model=SettingsResponse)
def get_settings(ctx: TenantContextDep, svc: OpportunityServiceDep) -> SettingsResponse:
    """The FR-061 configuration (defaults when never edited)."""
    return SettingsResponse.from_snapshot(svc.get_settings(ctx))


@router.get("/factors", response_model=list[FactorRow])
def factor_vocabulary() -> list[FactorRow]:
    """The six §10.5 factors with their DEFAULT weights (visible, FR-061)."""
    return [
        FactorRow(
            key=factor.value,
            value=0.0,
            weight=DEFAULT_WEIGHTS[factor.value],
            available=True,
            missing_reason=None,
            input_summary="",
        )
        for factor in FactorKey
    ]


@router.get("/limitations")
def engine_limitations() -> dict[str, str]:
    """The standing §10.5 honesty text (no profit/revenue claims, ever)."""
    return {"limitations": LIMITATIONS_TEXT}


@router.get("/{opportunity_id}", response_model=OpportunityResponse)
def get_opportunity(
    opportunity_id: uuid.UUID, ctx: TenantContextDep, svc: OpportunityServiceDep
) -> OpportunityResponse:
    """One candidate with its full breakdown (§14's GET /opportunities/{id})."""
    return _to_response(svc.get(ctx, opportunity_id))


@router.get("/{opportunity_id}/evidence", response_model=list[EvidenceResponse])
def get_evidence(
    opportunity_id: uuid.UUID, ctx: TenantContextDep, svc: OpportunityServiceDep
) -> list[EvidenceResponse]:
    """The explicit supporting/contradicting links (§10.5)."""
    return [EvidenceResponse(**row) for row in svc.evidence(ctx, opportunity_id)]


@router.post("/refresh", response_model=RefreshResponse)
def refresh_opportunities(
    ctx: TenantContextDep, svc: OpportunityServiceDep, role: WriteRoleDep
) -> RefreshResponse:
    """Owner-only engine run (deterministic; review state preserved)."""
    require_write_role(role)
    outcome = svc.refresh(ctx)
    return RefreshResponse(**asdict(outcome))


@router.patch("/{opportunity_id}/status", response_model=OpportunityResponse)
def update_status(
    opportunity_id: uuid.UUID,
    body: StatusUpdateRequest,
    ctx: TenantContextDep,
    svc: OpportunityServiceDep,
    role: WriteRoleDep,
) -> OpportunityResponse:
    """The owner's review decision (§13.7); audited."""
    require_write_role(role)
    return _to_response(
        svc.set_status(ctx, opportunity_id, status=body.status, owner_notes=body.owner_notes)
    )


@router.patch("/settings", response_model=SettingsResponse)
def update_settings(
    body: SettingsUpdateRequest,
    ctx: TenantContextDep,
    svc: OpportunityServiceDep,
    role: WriteRoleDep,
) -> SettingsResponse:
    """Owner-only configuration (weights + fit; FR-061); audited."""
    require_write_role(role)
    snapshot = svc.update_settings(
        ctx,
        weights=body.weights,
        fit_categories=body.fit_categories,
        location=body.location,
        customer_segment=body.customer_segment,
    )
    return SettingsResponse.from_snapshot(snapshot)


def _to_response(row: OpportunitySnapshot) -> OpportunityResponse:
    return OpportunityResponse(
        id=row.id,
        category_slug=row.category_slug,
        display_name=row.display_name,
        score=row.score,
        confidence=row.confidence,
        status=row.status,
        score_version=row.score_version,
        factor_breakdown=[FactorRow(**item) for item in row.factor_breakdown],
        why=row.why,
        assumptions=row.assumptions,
        limitations=row.limitations,
        validate_next=row.validate_next,
        owner_notes=row.owner_notes,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )
