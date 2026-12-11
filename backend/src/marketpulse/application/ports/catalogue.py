"""Ports: catalogue repository contracts (Phase 3, blueprint 5.4 dependency inversion).

Same discipline as ``repositories.py``: methods operate on pure domain entities and
primitive ids, take the tenant id explicitly on every read, and never invent it from
a hidden global. Row-level security (migration 0003) is the defense in depth that
keeps a repository bug from becoming a cross-tenant leak.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Protocol

from marketpulse.domain.entities import (
    CategoryDefinition,
    Product,
    ProductListing,
    ProductObservation,
    ProductVariant,
    Source,
)


class CategoryRepository(Protocol):
    def add(self, category: CategoryDefinition) -> None: ...
    def get(self, category_id: uuid.UUID, org_id: uuid.UUID) -> CategoryDefinition | None: ...
    def get_by_slug(self, slug: str, org_id: uuid.UUID) -> CategoryDefinition | None: ...
    def list_for_organization(self, org_id: uuid.UUID) -> list[CategoryDefinition]: ...


class SourceRepository(Protocol):
    def add(self, source: Source) -> None: ...
    def get(self, source_id: uuid.UUID, org_id: uuid.UUID) -> Source | None: ...
    def list_for_organization(self, org_id: uuid.UUID) -> list[Source]: ...


class ProductRepository(Protocol):
    def add(self, product: Product) -> None: ...
    def get(self, product_id: uuid.UUID, org_id: uuid.UUID) -> Product | None: ...
    def get_by_identity_key(self, identity_key: str, org_id: uuid.UUID) -> Product | None: ...

    def list_for_organization(
        self,
        org_id: uuid.UUID,
        *,
        category_id: uuid.UUID | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[Product]: ...
    def count_for_organization(
        self, org_id: uuid.UUID, *, category_id: uuid.UUID | None = None
    ) -> int: ...

    def update_projection(
        self,
        product_id: uuid.UUID,
        org_id: uuid.UUID,
        *,
        price: str | None,
        currency: str | None,
        availability: str | None,
        last_observed_at: datetime,
    ) -> None: ...

    def add_variant(self, variant: ProductVariant) -> None: ...
    def add_listing(self, listing: ProductListing) -> None: ...

    def get_listing(
        self, source_id: uuid.UUID, external_id: str, org_id: uuid.UUID
    ) -> ProductListing | None:
        """Idempotency lookup: one listing per (source, external_id) — FR-046."""
        ...

    def add_observation(self, observation: ProductObservation) -> None: ...

    def list_observations(
        self,
        product_id: uuid.UUID,
        org_id: uuid.UUID,
        *,
        limit: int = 50,
        before: datetime | None = None,
    ) -> list[ProductObservation]:
        """Append-only history, newest first, bounded by an optional cursor."""
        ...
