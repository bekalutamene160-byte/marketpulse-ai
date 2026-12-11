"""Category definition endpoints (Phase 3, blueprint 14.1 "Category definitions").

Categories are tenant-scoped CONFIGURATION (ADR-006). Writes require owner/admin
(enforced by the role dependency, not by convention); schema changes always bump
``schema_version``. The schema grammar itself is validated in the domain layer, so
an invalid schema is a 422 with a machine-readable reason.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, status

from marketpulse.api.deps import (
    CatalogueServiceDep,
    TenantContextDep,
    WriteRoleDep,
    require_write_role,
)
from marketpulse.api.v1.schemas.catalogue import (
    CategoryResponse,
    CreateCategoryRequest,
    UpdateCategoryRequest,
)
from marketpulse.core.errors import AppError, ErrorCode

router = APIRouter(prefix="/categories", tags=["catalogue"])


@router.get("", response_model=list[CategoryResponse])
def list_categories(ctx: TenantContextDep, svc: CatalogueServiceDep) -> list[CategoryResponse]:
    return [CategoryResponse.model_validate(c) for c in svc.list_categories(ctx)]


@router.get("/{category_id}", response_model=CategoryResponse)
def get_category(
    category_id: uuid.UUID, ctx: TenantContextDep, svc: CatalogueServiceDep
) -> CategoryResponse:
    return CategoryResponse.model_validate(svc.get_category(ctx, category_id))


@router.post("", response_model=CategoryResponse, status_code=status.HTTP_201_CREATED)
def create_category(
    ctx: TenantContextDep,
    svc: CatalogueServiceDep,
    role: WriteRoleDep,
    body: CreateCategoryRequest,
) -> CategoryResponse:
    require_write_role(role)
    category = svc.create_category(
        ctx=ctx,
        slug=body.slug,
        display_name=body.display_name,
        attributes_schema=body.attributes_schema,
        required=body.required,
        comparison_profile=body.comparison_profile,
    )
    return CategoryResponse.model_validate(category)


@router.patch("/{category_id}", response_model=CategoryResponse)
def update_category(
    category_id: uuid.UUID,
    ctx: TenantContextDep,
    svc: CatalogueServiceDep,
    role: WriteRoleDep,
    body: UpdateCategoryRequest,
) -> CategoryResponse:
    require_write_role(role)
    if body.display_name is None and not body.attributes_schema:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Provide a schema or a display name to update.",
            status_code=422,
        )
    updated = svc.update_category(
        ctx=ctx,
        category_id=category_id,
        attributes_schema=body.attributes_schema,
        required=body.required,
        display_name=body.display_name,
    )
    return CategoryResponse.model_validate(updated)
