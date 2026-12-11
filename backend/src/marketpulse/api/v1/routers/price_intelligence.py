"""The price intelligence API contracts (Phase 8, blueprint 10.2 + 13.4).

Reads over the append-only observation history. The history endpoint REQUIRES
a currency (and defaults the variant to the product's current deterministic
variant key): an API caller cannot even ASK for a series that mixes currencies
or variants — 13.4's "never graph uncomparable series" is enforced at the door.
Aggregates always report sample count + freshness alongside the numbers (10.2).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict

from marketpulse.api.deps import PriceIntelligenceServiceDep, TenantContextDep

router = APIRouter(prefix="/price-intelligence", tags=["price-intelligence"])
products_router = APIRouter(prefix="/products", tags=["price-intelligence"])


class BucketStatsResponse(BaseModel):
    """One comparable (currency, variant) bucket (10.2 aggregates)."""

    model_config = ConfigDict(from_attributes=True)

    currency: str
    variant_key: str
    minimum: Decimal
    median: Decimal
    maximum: Decimal
    sample_count: int
    last_observed_at: datetime | None
    sources: list[str]


class PositionResponse(BaseModel):
    """The customer price against a comparable range (honest when not comparable)."""

    model_config = ConfigDict(from_attributes=True)

    comparable: bool
    not_comparable_reason: str | None
    customer_price: Decimal | None
    currency: str | None
    range_minimum: Decimal | None
    range_median: Decimal | None
    range_maximum: Decimal | None
    absolute_to_median: Decimal | None
    percent_to_median: Decimal | None


class ComparableSetResponse(BaseModel):
    """The comparable sets + position for one product."""

    product_id: str
    buckets: list[BucketStatsResponse]
    position: PositionResponse
    customer_points: int
    competitor_points: int


class PricePointResponse(BaseModel):
    """One point of a single-bucket series (never mixed currencies/variants)."""

    model_config = ConfigDict(from_attributes=True)

    observation_id: str
    listing_id: str | None
    source_id: str
    source_name: str | None
    price: Decimal
    currency: str
    observed_at: datetime
    variant_key: str
    source_url: str | None


class PriceChangeResponse(BaseModel):
    """One detected change (9.3: before/after + provenance + confidence)."""

    model_config = ConfigDict(from_attributes=True)

    before: Decimal
    after: Decimal
    currency: str
    variant_key: str
    absolute_delta: Decimal
    percent_delta: Decimal | None
    detected_at: datetime
    before_observation_id: str
    after_observation_id: str
    source_id: str
    confidence: str
    extractor_version: str | None
    source_url: str | None


class MovementResponse(BaseModel):
    """Absolute + percentage movement over the window (honest when undefined)."""

    before: Decimal | None = None
    after: Decimal | None = None
    absolute: Decimal | None = None
    percent: Decimal | None = None
    from_time: datetime | None = None
    to_time: datetime | None = None
    currency: str | None = None
    variant_key: str | None = None
    reason: str | None = None


class HistoryResponse(BaseModel):
    """One bucket's series per side + the change projection (13.4 chart data)."""

    product_id: str
    currency: str
    variant_key: str
    bucket: BucketStatsResponse | None
    customer_series: list[PricePointResponse]
    competitor_series: list[PricePointResponse]
    changes: list[PriceChangeResponse]
    movement: MovementResponse
    note: str | None = None


class SummaryRowResponse(BaseModel):
    """One §13.4 table row (customer price vs comparable range + confidence)."""

    product_id: str
    product_name: str
    category_slug: str
    position: PositionResponse
    buckets: list[BucketStatsResponse]
    match_count: int
    match_confidence: str | None


def _movement_payload(raw: dict[str, Any]) -> MovementResponse:
    movement = raw.get("movement")
    if movement is None:
        return MovementResponse(reason=raw.get("reason"))
    return MovementResponse(
        before=movement.get("before"),
        after=movement.get("after"),
        absolute=movement.get("absolute"),
        percent=movement.get("percent"),
        from_time=movement.get("from"),
        to_time=movement.get("to"),
        currency=movement.get("currency"),
        variant_key=movement.get("variant_key"),
    )


@products_router.get(
    "/{product_id}/price-intelligence",
    response_model=ComparableSetResponse,
)
def comparable_set(
    product_id: uuid.UUID,
    ctx: TenantContextDep,
    svc: PriceIntelligenceServiceDep,
) -> ComparableSetResponse:
    """Comparable (currency, variant) buckets + the customer position (10.2)."""
    outcome = svc.comparable_set(ctx, product_id)
    return ComparableSetResponse(
        product_id=outcome["product_id"],
        buckets=[
            BucketStatsResponse.model_validate(bucket, from_attributes=True)
            for bucket in outcome["buckets"]
        ],
        position=PositionResponse.model_validate(outcome["position"], from_attributes=True),
        customer_points=int(outcome["customer_points"]),
        competitor_points=int(outcome["competitor_points"]),
    )


@products_router.get("/{product_id}/price-history", response_model=HistoryResponse)
def price_history(
    product_id: uuid.UUID,
    ctx: TenantContextDep,
    svc: PriceIntelligenceServiceDep,
    currency: str = Query(min_length=3, max_length=3, description="ISO 4217 — REQUIRED"),
    variant_key: str | None = Query(default=None, max_length=200),
) -> HistoryResponse:
    """One bucket's series + changes; mixing currencies/variants is impossible."""
    outcome = svc.history(ctx, product_id, currency=currency.upper(), variant=variant_key)
    bucket = outcome.get("bucket")
    return HistoryResponse(
        product_id=outcome["product_id"],
        currency=outcome["currency"],
        variant_key=outcome["variant_key"],
        bucket=(
            BucketStatsResponse.model_validate(bucket, from_attributes=True)
            if bucket is not None
            else None
        ),
        customer_series=[
            PricePointResponse.model_validate(point, from_attributes=True)
            for point in outcome["customer_series"]
        ],
        competitor_series=[
            PricePointResponse.model_validate(point, from_attributes=True)
            for point in outcome["competitor_series"]
        ],
        changes=[
            PriceChangeResponse.model_validate(change, from_attributes=True)
            for change in outcome["changes"]
        ],
        movement=_movement_payload(outcome["movement"]),
        note=outcome.get("note"),
    )


@router.get("", response_model=list[SummaryRowResponse])
def summary(
    ctx: TenantContextDep,
    svc: PriceIntelligenceServiceDep,
    product_id: uuid.UUID | None = None,
) -> list[SummaryRowResponse]:
    """The §13.4 comparison table (per product, honest empty ranges included)."""
    rows = svc.summary(ctx, product_id=product_id)
    return [
        SummaryRowResponse(
            product_id=row["product_id"],
            product_name=row["product_name"],
            category_slug=row["category_slug"],
            position=PositionResponse.model_validate(row["position"], from_attributes=True),
            buckets=[
                BucketStatsResponse.model_validate(bucket, from_attributes=True)
                for bucket in row["buckets"]
            ],
            match_count=int(row["match_count"]),
            match_confidence=row["match_confidence"],
        )
        for row in rows
    ]
