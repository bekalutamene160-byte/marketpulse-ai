"""Request and response models for the catalogue endpoints (Phase 3, blueprint 14.1).

Built from the pure domain entities with ``from_attributes=True`` — no ORM type is
ever serialized. ``attributes`` travel as plain JSON objects: their SHAPE is the
category's schema contract, validated server-side against the category definition
(ADR-006), so these models deliberately stay schema-agnostic.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class CategoryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    slug: str
    display_name: str
    schema_version: int
    attributes_schema: dict[str, Any]
    comparison_profile: dict[str, Any]
    created_at: datetime
    updated_at: datetime


class CreateCategoryRequest(BaseModel):
    slug: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    display_name: str = Field(min_length=1, max_length=200)
    # JSON-Schema-shaped subset (see domain.catalogue_schema for the closed grammar).
    attributes_schema: dict[str, Any]
    required: list[str] = Field(default_factory=list)
    comparison_profile: dict[str, Any] = Field(default_factory=dict)


class UpdateCategoryRequest(BaseModel):
    attributes_schema: dict[str, Any]
    required: list[str] = Field(default_factory=list)
    display_name: str | None = Field(default=None, min_length=1, max_length=200)


class ProductResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    category_id: uuid.UUID
    display_name: str
    brand: str
    manufacturer: str | None
    canonical_model: str | None
    sku: str | None
    gtin: str | None
    canonical_url: str | None
    attributes: dict[str, Any]
    attributes_schema_version: int
    identity_key: str
    lifecycle_status: str
    current_price: str | None
    current_currency: str | None
    current_availability: str | None
    last_observed_at: datetime | None
    created_at: datetime
    updated_at: datetime


class CreateProductRequest(BaseModel):
    category_id: uuid.UUID
    display_name: str = Field(min_length=1, max_length=300)
    brand: str = Field(min_length=1, max_length=120)
    attributes: dict[str, Any]
    manufacturer: str | None = Field(default=None, max_length=120)
    canonical_model: str | None = Field(default=None, max_length=200)
    sku: str | None = Field(default=None, max_length=64)
    gtin: str | None = Field(default=None, max_length=32)
    canonical_url: str | None = Field(default=None, max_length=500)


class ProductPageResponse(BaseModel):
    """A bounded page plus the total, so the UI can render honest pagination."""

    items: list[ProductResponse]
    total: int
    limit: int
    offset: int


class RecordObservationRequest(BaseModel):
    source_id: uuid.UUID
    capture_method: str = Field(default="manual", pattern="^(manual|csv|web|api)$")
    observed_at: datetime | None = None
    # Money arrives as text or number; the service parses to Decimal deterministically.
    price: float | str | None = None
    currency: str | None = Field(default=None, min_length=3, max_length=3)
    availability: str | None = Field(
        default=None, pattern="^(in_stock|out_of_stock|preorder|unknown)$"
    )
    listing_id: uuid.UUID | None = None
    source_url: str | None = Field(default=None, max_length=500)


class ObservationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    product_id: uuid.UUID
    listing_id: uuid.UUID | None
    source_id: uuid.UUID
    capture_method: str
    observed_at: datetime
    collected_at: datetime
    price: str | None
    currency: str | None
    availability: str | None
    attributes_snapshot: dict[str, Any]
    source_url: str | None
    quality_status: str


class HistoryPageResponse(BaseModel):
    """Newest-first history page; ``next_cursor`` is None at the end of the stream."""

    items: list[ObservationResponse]
    next_cursor: datetime | None
    limit: int
