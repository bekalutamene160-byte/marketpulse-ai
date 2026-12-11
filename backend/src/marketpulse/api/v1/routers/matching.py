"""The product matching API contracts (Phase 8, blueprint 10.1 + 13.4).

Owner/admin writes only (WriteRoleDep guard). The review queue is the human
layer of the 10.1 pipeline: ambiguous candidates wait here; confirm/reject
record the reviewer and the time. Stable codes live in ``diagnostic``; the
envelope message carries the human cause (phase-0 rule unchanged).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Query, status
from pydantic import BaseModel, ConfigDict

from marketpulse.api.deps import MatchServiceDep, TenantContextDep, WriteRoleDep, require_write_role
from marketpulse.core.errors import AppError, ErrorCode

router = APIRouter(prefix="/matches", tags=["matching"])
listings_router = APIRouter(prefix="/listings", tags=["matching"])


class MatchResponse(BaseModel):
    """One match row (the 10.1 return contract + the human decision)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    listing_id: uuid.UUID
    product_id: uuid.UUID
    match_type: str
    status: str
    score: Decimal
    method: str
    matched_fields: list[str]
    conflicts: list[str]
    detail: dict[str, Any]
    category_slug: str
    schema_version: int
    proposed_at: datetime
    reviewer_id: uuid.UUID | None
    reviewed_at: datetime | None


class MatchProposalResponse(BaseModel):
    """The engine run for one listing (what auto-confirmed, what waits)."""

    listing_id: str
    candidates_considered: int
    confirmed: MatchResponse | None
    pending: int
    unmatched: int


class SourceProposalResponse(BaseModel):
    """The aggregate for one source (the post-collection hook's shape)."""

    source_id: str
    listings: int
    proposed: int
    auto_confirmed: int
    pending: int
    unmatched: int


class ReviewQueueItem(BaseModel):
    """A pending proposal with the display context the owner needs."""

    match: MatchResponse
    listing_title: str
    product_name: str


@listings_router.post(
    "/{listing_id}/propose-match",
    response_model=MatchProposalResponse,
    status_code=status.HTTP_200_OK,
)
def propose_match(
    listing_id: uuid.UUID,
    ctx: TenantContextDep,
    svc: MatchServiceDep,
    role: WriteRoleDep,
) -> MatchProposalResponse:
    """Run the layered engine for one competitor listing (on demand)."""
    require_write_role(role)
    outcome = svc.propose_for_listing(ctx, listing_id)
    return MatchProposalResponse(
        listing_id=outcome["listing_id"],
        candidates_considered=outcome["candidates_considered"],
        confirmed=(
            MatchResponse.model_validate(outcome["confirmed"], from_attributes=True)
            if outcome["confirmed"] is not None
            else None
        ),
        pending=int(outcome["pending"]),
        unmatched=int(outcome["unmatched"]),
    )


@router.get("/review-queue", response_model=list[ReviewQueueItem])
def review_queue(
    ctx: TenantContextDep,
    svc: MatchServiceDep,
) -> list[ReviewQueueItem]:
    """Pending proposals with listing/product context (the human layer)."""
    items = svc.review_queue(ctx)
    return [
        ReviewQueueItem(
            match=MatchResponse.model_validate(item["match"], from_attributes=True),
            listing_title=str(item["listing_title"]),
            product_name=str(item["product_name"]),
        )
        for item in items
    ]


@router.get("", response_model=list[MatchResponse])
def list_matches(
    ctx: TenantContextDep,
    svc: MatchServiceDep,
    status_filter: str | None = Query(default=None, alias="status"),
    product_id: uuid.UUID | None = None,
) -> list[MatchResponse]:
    """Match rows filtered by status and/or product."""
    if product_id is not None:
        rows = svc.matches_for_product(ctx, product_id)
    else:
        rows = svc.list_matches(ctx, status=status_filter)
    return [MatchResponse.model_validate(row, from_attributes=True) for row in rows]


@router.post("/{match_id}/confirm", response_model=MatchResponse)
def confirm_match(
    match_id: uuid.UUID,
    ctx: TenantContextDep,
    svc: MatchServiceDep,
    role: WriteRoleDep,
) -> MatchResponse:
    """The owner confirms a pending proposal (reviewer + time recorded)."""
    require_write_role(role)
    if ctx.user_id is None:  # authenticated routes always have a user
        raise AppError(ErrorCode.UNAUTHORIZED, "No authenticated user.", status_code=401)
    decided = svc.confirm(ctx, match_id, ctx.user_id)
    return MatchResponse.model_validate(decided, from_attributes=True)


@router.post("/{match_id}/reject", response_model=MatchResponse)
def reject_match(
    match_id: uuid.UUID,
    ctx: TenantContextDep,
    svc: MatchServiceDep,
    role: WriteRoleDep,
) -> MatchResponse:
    """The owner rejects a pending proposal (the pair may be re-proposed later)."""
    require_write_role(role)
    if ctx.user_id is None:  # authenticated routes always have a user
        raise AppError(ErrorCode.UNAUTHORIZED, "No authenticated user.", status_code=401)
    decided = svc.reject(ctx, match_id, ctx.user_id)
    return MatchResponse.model_validate(decided, from_attributes=True)
