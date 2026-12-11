"""SQLAlchemy implementations of the catalogue repository ports (Phase 3).

Same discipline as ``repositories.py``: map ORM rows to/from pure domain entities,
filter by the explicit tenant id on every read (row-level security is the second
defense), never open a transaction. ``product_observations`` has NO update/delete
method at all — append-only in the port, in the implementation and in the database
grants (migration 0003), so history cannot be rewritten from any layer (FR-044).

Every write method ends with ``session.flush()``: the session factory runs with
``autoflush=False`` (session.py), so a plain ``add`` only QUEUES the INSERT and a
later SELECT in the same unit of work cannot see the row — read-your-own-writes
within one transaction would break (the live catalogue test exposed exactly this:
``import_records`` re-selects the category and the just-added product). Flush emits
the pending SQL inside the CURRENT transaction; it never commits, so the
unit-of-work boundary and rollback semantics are unchanged.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from marketpulse.domain.entities import (
    CategoryDefinition,
    Product,
    ProductListing,
    ProductObservation,
    ProductVariant,
    Source,
)
from marketpulse.domain.normalization import money_text
from marketpulse.infrastructure.db.models import (
    CategoryDefinitionORM,
    ProductListingORM,
    ProductObservationORM,
    ProductORM,
    ProductVariantORM,
    SourceORM,
)


def _to_category(row: CategoryDefinitionORM) -> CategoryDefinition:
    return CategoryDefinition(
        id=row.id,
        organization_id=row.organization_id,
        slug=row.slug,
        display_name=row.display_name,
        schema_version=row.schema_version,
        attributes_schema=row.attributes_schema,
        comparison_profile=row.comparison_profile,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _to_source(row: SourceORM) -> Source:
    return Source(
        id=row.id,
        organization_id=row.organization_id,
        name=row.name,
        source_type=row.source_type,
        is_customer_owned=row.is_customer_owned,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _to_product(row: ProductORM) -> Product:
    return Product(
        id=row.id,
        organization_id=row.organization_id,
        category_id=row.category_id,
        display_name=row.display_name,
        brand=row.brand,
        manufacturer=row.manufacturer,
        canonical_model=row.canonical_model,
        sku=row.sku,
        gtin=row.gtin,
        canonical_url=row.canonical_url,
        attributes=row.attributes,
        attributes_schema_version=row.attributes_schema_version,
        identity_key=row.identity_key,
        lifecycle_status=row.lifecycle_status,
        # money_text: the entity carries canonical money text, never float (7.7);
        # str() alone would leak NUMERIC(14,4)'s storage scale ("1249.0000").
        current_price=None if row.current_price is None else money_text(row.current_price),
        current_currency=row.current_currency,
        current_availability=row.current_availability,
        last_observed_at=row.last_observed_at,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _to_listing(row: ProductListingORM) -> ProductListing:
    return ProductListing(
        id=row.id,
        organization_id=row.organization_id,
        product_id=row.product_id,
        source_id=row.source_id,
        external_id=row.external_id,
        title=row.title,
        listing_url=row.listing_url,
        listing_status=row.listing_status,
        first_seen_at=row.first_seen_at,
        last_seen_at=row.last_seen_at,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _to_observation(row: ProductObservationORM) -> ProductObservation:
    return ProductObservation(
        id=row.id,
        organization_id=row.organization_id,
        product_id=row.product_id,
        listing_id=row.listing_id,
        source_id=row.source_id,
        capture_method=row.capture_method,
        observed_at=row.observed_at,
        collected_at=row.collected_at,
        price=None if row.price is None else money_text(row.price),
        currency=row.currency,
        availability=row.availability,
        attributes_snapshot=row.attributes_snapshot,
        source_url=row.source_url,
        content_hash=row.content_hash,
        quality_status=row.quality_status,
    )


class SqlAlchemyCategoryRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def add(self, category: CategoryDefinition) -> None:
        # v9.8 upsert fix (found live during the E2E verification walk):
        # update_category() reuses this method with the SAME primary key after
        # a schema change — the plain INSERT violated pk_category_definitions
        # and PATCH /categories/{id} returned 500 every time. A schema update
        # is an UPDATE of the existing row; a genuinely new category inserts.
        existing = self._session.get(CategoryDefinitionORM, category.id)
        if existing is not None:
            existing.slug = category.slug
            existing.display_name = category.display_name
            existing.schema_version = category.schema_version
            existing.attributes_schema = category.attributes_schema
            existing.comparison_profile = category.comparison_profile
            existing.updated_at = category.updated_at
        else:
            self._session.add(
                CategoryDefinitionORM(
                    id=category.id,
                    organization_id=category.organization_id,
                    slug=category.slug,
                    display_name=category.display_name,
                    schema_version=category.schema_version,
                    attributes_schema=category.attributes_schema,
                    comparison_profile=category.comparison_profile,
                    created_at=category.created_at,
                    updated_at=category.updated_at,
                )
            )
        self._session.flush()  # read-your-own-writes: see module docstring

    def get(self, category_id: uuid.UUID, org_id: uuid.UUID) -> CategoryDefinition | None:
        row = self._session.execute(
            select(CategoryDefinitionORM).where(
                CategoryDefinitionORM.id == category_id,
                CategoryDefinitionORM.organization_id == org_id,
            )
        ).scalar_one_or_none()
        return _to_category(row) if row is not None else None

    def get_by_slug(self, slug: str, org_id: uuid.UUID) -> CategoryDefinition | None:
        row = self._session.execute(
            select(CategoryDefinitionORM).where(
                CategoryDefinitionORM.slug == slug,
                CategoryDefinitionORM.organization_id == org_id,
            )
        ).scalar_one_or_none()
        return _to_category(row) if row is not None else None

    def list_for_organization(self, org_id: uuid.UUID) -> list[CategoryDefinition]:
        rows = (
            self._session.execute(
                select(CategoryDefinitionORM)
                .where(CategoryDefinitionORM.organization_id == org_id)
                .order_by(CategoryDefinitionORM.slug)
            )
            .scalars()
            .all()
        )
        return [_to_category(r) for r in rows]


class SqlAlchemySourceRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def add(self, source: Source) -> None:
        self._session.add(
            SourceORM(
                id=source.id,
                organization_id=source.organization_id,
                name=source.name,
                source_type=source.source_type,
                is_customer_owned=source.is_customer_owned,
                created_at=source.created_at,
                updated_at=source.updated_at,
            )
        )
        self._session.flush()  # read-your-own-writes: see module docstring

    def get(self, source_id: uuid.UUID, org_id: uuid.UUID) -> Source | None:
        row = self._session.execute(
            select(SourceORM).where(
                SourceORM.id == source_id,
                SourceORM.organization_id == org_id,
            )
        ).scalar_one_or_none()
        return _to_source(row) if row is not None else None

    def list_for_organization(self, org_id: uuid.UUID) -> list[Source]:
        rows = (
            self._session.execute(
                select(SourceORM)
                .where(SourceORM.organization_id == org_id)
                .order_by(SourceORM.created_at.desc())
            )
            .scalars()
            .all()
        )
        return [_to_source(r) for r in rows]


class SqlAlchemyProductRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def add(self, product: Product) -> None:
        self._session.add(
            ProductORM(
                id=product.id,
                organization_id=product.organization_id,
                category_id=product.category_id,
                display_name=product.display_name,
                brand=product.brand,
                manufacturer=product.manufacturer,
                canonical_model=product.canonical_model,
                sku=product.sku,
                gtin=product.gtin,
                canonical_url=product.canonical_url,
                attributes=product.attributes,
                attributes_schema_version=product.attributes_schema_version,
                identity_key=product.identity_key,
                lifecycle_status=product.lifecycle_status,
                current_price=(
                    None if product.current_price is None else Decimal(product.current_price)
                ),
                current_currency=product.current_currency,
                current_availability=product.current_availability,
                last_observed_at=product.last_observed_at,
                created_at=product.created_at,
                updated_at=product.updated_at,
            )
        )
        self._session.flush()  # read-your-own-writes: see module docstring

    def get(self, product_id: uuid.UUID, org_id: uuid.UUID) -> Product | None:
        row = self._session.execute(
            select(ProductORM).where(
                ProductORM.id == product_id,
                ProductORM.organization_id == org_id,
            )
        ).scalar_one_or_none()
        return _to_product(row) if row is not None else None

    def get_by_identity_key(self, identity_key: str, org_id: uuid.UUID) -> Product | None:
        row = self._session.execute(
            select(ProductORM).where(
                ProductORM.identity_key == identity_key,
                ProductORM.organization_id == org_id,
            )
        ).scalar_one_or_none()
        return _to_product(row) if row is not None else None

    def list_for_organization(
        self,
        org_id: uuid.UUID,
        *,
        category_id: uuid.UUID | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[Product]:
        stmt = select(ProductORM).where(ProductORM.organization_id == org_id)
        if category_id is not None:
            stmt = stmt.where(ProductORM.category_id == category_id)
        stmt = stmt.order_by(ProductORM.created_at.desc(), ProductORM.id)
        stmt = stmt.limit(limit).offset(offset)
        return [_to_product(r) for r in self._session.execute(stmt).scalars().all()]

    def count_for_organization(
        self, org_id: uuid.UUID, *, category_id: uuid.UUID | None = None
    ) -> int:
        stmt = (
            select(func.count()).select_from(ProductORM).where(ProductORM.organization_id == org_id)
        )
        if category_id is not None:
            stmt = stmt.where(ProductORM.category_id == category_id)
        return int(self._session.execute(stmt).scalar_one())

    def update_projection(
        self,
        product_id: uuid.UUID,
        org_id: uuid.UUID,
        *,
        price: str | None,
        currency: str | None,
        availability: str | None,
        last_observed_at: datetime,
    ) -> None:
        """Replace the REPLACEABLE projection columns only — history is untouched."""
        row = self._session.execute(
            select(ProductORM).where(
                ProductORM.id == product_id,
                ProductORM.organization_id == org_id,
            )
        ).scalar_one_or_none()
        if row is None:  # RLS/explicit predicate both missed: nothing to project onto
            return
        row.current_price = None if price is None else Decimal(price)
        row.current_currency = currency
        row.current_availability = availability
        row.last_observed_at = last_observed_at
        row.updated_at = last_observed_at

    def add_variant(self, variant: ProductVariant) -> None:
        self._session.add(
            ProductVariantORM(
                id=variant.id,
                organization_id=variant.organization_id,
                product_id=variant.product_id,
                name=variant.name,
                sku=variant.sku,
                attributes=variant.attributes,
                created_at=variant.created_at,
                updated_at=variant.updated_at,
            )
        )
        self._session.flush()  # read-your-own-writes: see module docstring

    def add_listing(self, listing: ProductListing) -> None:
        self._session.add(
            ProductListingORM(
                id=listing.id,
                organization_id=listing.organization_id,
                product_id=listing.product_id,
                source_id=listing.source_id,
                external_id=listing.external_id,
                title=listing.title,
                listing_url=listing.listing_url,
                listing_status=listing.listing_status,
                first_seen_at=listing.first_seen_at,
                last_seen_at=listing.last_seen_at,
                created_at=listing.created_at,
                updated_at=listing.updated_at,
            )
        )
        self._session.flush()  # read-your-own-writes: see module docstring

    def get_listing(
        self, source_id: uuid.UUID, external_id: str, org_id: uuid.UUID
    ) -> ProductListing | None:
        row = self._session.execute(
            select(ProductListingORM).where(
                ProductListingORM.source_id == source_id,
                ProductListingORM.external_id == external_id,
                ProductListingORM.organization_id == org_id,
            )
        ).scalar_one_or_none()
        return _to_listing(row) if row is not None else None

    def add_observation(self, observation: ProductObservation) -> None:
        """APPEND ONLY: an INSERT exists; no update/delete method is provided."""
        self._session.add(
            ProductObservationORM(
                id=observation.id,
                organization_id=observation.organization_id,
                product_id=observation.product_id,
                listing_id=observation.listing_id,
                source_id=observation.source_id,
                capture_method=observation.capture_method,
                observed_at=observation.observed_at,
                collected_at=observation.collected_at,
                price=None if observation.price is None else Decimal(observation.price),
                currency=observation.currency,
                availability=observation.availability,
                attributes_snapshot=observation.attributes_snapshot,
                source_url=observation.source_url,
                content_hash=observation.content_hash,
                quality_status=observation.quality_status,
            )
        )
        self._session.flush()  # read-your-own-writes: see module docstring

    def list_observations(
        self,
        product_id: uuid.UUID,
        org_id: uuid.UUID,
        *,
        limit: int = 50,
        before: datetime | None = None,
    ) -> list[ProductObservation]:
        stmt = select(ProductObservationORM).where(
            ProductObservationORM.product_id == product_id,
            ProductObservationORM.organization_id == org_id,
        )
        if before is not None:
            stmt = stmt.where(ProductObservationORM.observed_at < before)
        stmt = stmt.order_by(ProductObservationORM.observed_at.desc(), ProductObservationORM.id)
        stmt = stmt.limit(limit)
        return [_to_observation(r) for r in self._session.execute(stmt).scalars().all()]
