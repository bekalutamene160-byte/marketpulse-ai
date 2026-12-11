"""Product catalogue endpoints (Phase 3, blueprint 14.1 "Customer catalogue").

Reads are open to every member; writes require owner/admin via the role dependency
(FR-003 server-enforced permissions). ``GET /products/{id}/history`` serves the
append-only observation history newest-first with a ``before`` cursor; the current
projection on each product row is replaceable, the history is not (ADR-005).
"""

from __future__ import annotations

import uuid
from datetime import datetime

from fastapi import APIRouter, Query, status

from marketpulse.api.deps import (
    CatalogueServiceDep,
    TenantContextDep,
    WriteRoleDep,
    require_write_role,
)
from marketpulse.api.v1.schemas.catalogue import (
    CreateProductRequest,
    HistoryPageResponse,
    ObservationResponse,
    ProductPageResponse,
    ProductResponse,
    RecordObservationRequest,
)

router = APIRouter(prefix="/products", tags=["catalogue"])


@router.get("", response_model=ProductPageResponse)
def list_products(
    ctx: TenantContextDep,
    svc: CatalogueServiceDep,
    category_slug: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> ProductPageResponse:
    products, total = svc.list_products(
        ctx, category_slug=category_slug, limit=limit, offset=offset
    )
    return ProductPageResponse(
        items=[ProductResponse.model_validate(p) for p in products],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post("", response_model=ProductResponse, status_code=status.HTTP_201_CREATED)
def create_product(
    ctx: TenantContextDep,
    svc: CatalogueServiceDep,
    role: WriteRoleDep,
    body: CreateProductRequest,
) -> ProductResponse:
    require_write_role(role)
    product = svc.create_product(
        ctx=ctx,
        category_id=body.category_id,
        display_name=body.display_name,
        brand=body.brand,
        attributes=body.attributes,
        manufacturer=body.manufacturer,
        canonical_model=body.canonical_model,
        sku=body.sku,
        gtin=body.gtin,
        canonical_url=body.canonical_url,
    )
    return ProductResponse.model_validate(product)


@router.get("/{product_id}", response_model=ProductResponse)
def get_product(
    product_id: uuid.UUID, ctx: TenantContextDep, svc: CatalogueServiceDep
) -> ProductResponse:
    return ProductResponse.model_validate(svc.get_product(ctx, product_id))


@router.get("/{product_id}/history", response_model=HistoryPageResponse)
def product_history(
    product_id: uuid.UUID,
    ctx: TenantContextDep,
    svc: CatalogueServiceDep,
    limit: int = Query(default=50, ge=1, le=200),
    before: datetime | None = None,
) -> HistoryPageResponse:
    rows = svc.list_history(ctx, product_id, limit=limit, before=before)
    next_cursor = rows[-1].observed_at if len(rows) == limit else None
    return HistoryPageResponse(
        items=[ObservationResponse.model_validate(o) for o in rows],
        next_cursor=next_cursor,
        limit=limit,
    )


@router.post(
    "/{product_id}/observations",
    response_model=ObservationResponse,
    status_code=status.HTTP_201_CREATED,
)
def record_observation(
    product_id: uuid.UUID,
    ctx: TenantContextDep,
    svc: CatalogueServiceDep,
    role: WriteRoleDep,
    body: RecordObservationRequest,
) -> ObservationResponse:
    require_write_role(role)
    observation = svc.record_observation(
        ctx=ctx,
        product_id=product_id,
        source_id=body.source_id,
        capture_method=body.capture_method,
        observed_at=body.observed_at,
        price=body.price,
        currency=body.currency,
        availability=body.availability,
        listing_id=body.listing_id,
        source_url=body.source_url,
    )
    return ObservationResponse.model_validate(observation)
