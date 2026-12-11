"""SQL repositories for product matching (Phase 8, blueprint 7.4/10.1).

Same discipline as every repository here: the tenant id is on every query AND
the tenant GUC filters again underneath (the repository filter is for correct
results, RLS is for isolation), and every write flushes so read-your-own-writes
holds inside one unit of work. Rows map to the port read shapes
(:class:`MatchSnapshot`, :class:`CompetitorListingFacts`,
:class:`CustomerCandidate`) — the application layer never sees an ORM.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from marketpulse.application.ports.matching import (
    CompetitorListingFacts,
    CustomerCandidate,
    MatchSnapshot,
)
from marketpulse.infrastructure.db.models.category import CategoryDefinitionORM
from marketpulse.infrastructure.db.models.match import ProductMatchORM
from marketpulse.infrastructure.db.models.product import ProductORM
from marketpulse.infrastructure.db.models.product_listing import ProductListingORM
from marketpulse.infrastructure.db.models.source import SourceORM


def _to_snapshot(row: ProductMatchORM) -> MatchSnapshot:
    return MatchSnapshot(
        id=row.id,
        organization_id=row.organization_id,
        listing_id=row.listing_id,
        product_id=row.product_id,
        match_type=row.match_type,
        status=row.status,
        score=Decimal(row.score),
        method=row.method,
        matched_fields=tuple(row.matched_fields or []),
        conflicts=tuple(row.conflicts or []),
        detail=dict(row.detail or {}),
        category_slug=row.category_slug,
        schema_version=row.schema_version,
        proposed_at=row.proposed_at,
        reviewer_id=row.reviewer_id,
        reviewed_at=row.reviewed_at,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


class SqlAlchemyMatchRepository:
    """Lifecycle reads + targeted writes on ``product_matches`` (tenant-scoped)."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def get_snapshot(self, match_id: uuid.UUID, org_id: uuid.UUID) -> MatchSnapshot | None:
        row = self._session.execute(
            select(ProductMatchORM).where(
                ProductMatchORM.id == match_id,
                ProductMatchORM.organization_id == org_id,
            )
        ).scalar_one_or_none()
        return _to_snapshot(row) if row is not None else None

    def find_pair(
        self, org_id: uuid.UUID, listing_id: uuid.UUID, product_id: uuid.UUID
    ) -> MatchSnapshot | None:
        row = self._session.execute(
            select(ProductMatchORM).where(
                ProductMatchORM.organization_id == org_id,
                ProductMatchORM.listing_id == listing_id,
                ProductMatchORM.product_id == product_id,
            )
        ).scalar_one_or_none()
        return _to_snapshot(row) if row is not None else None

    def list_for_organization(
        self,
        org_id: uuid.UUID,
        *,
        status: str | None = None,
        product_id: uuid.UUID | None = None,
        listing_id: uuid.UUID | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[MatchSnapshot]:
        stmt = select(ProductMatchORM).where(ProductMatchORM.organization_id == org_id)
        if status is not None:
            stmt = stmt.where(ProductMatchORM.status == status)
        if product_id is not None:
            stmt = stmt.where(ProductMatchORM.product_id == product_id)
        if listing_id is not None:
            stmt = stmt.where(ProductMatchORM.listing_id == listing_id)
        stmt = stmt.order_by(ProductMatchORM.score.desc()).limit(limit).offset(offset)
        rows = self._session.execute(stmt).scalars().all()
        return [_to_snapshot(r) for r in rows]

    def create(self, snapshot: MatchSnapshot) -> None:
        self._session.add(
            ProductMatchORM(
                id=snapshot.id,
                organization_id=snapshot.organization_id,
                listing_id=snapshot.listing_id,
                product_id=snapshot.product_id,
                match_type=snapshot.match_type,
                status=snapshot.status,
                score=snapshot.score,
                method=snapshot.method,
                matched_fields=list(snapshot.matched_fields),
                conflicts=list(snapshot.conflicts),
                detail=dict(snapshot.detail),
                category_slug=snapshot.category_slug,
                schema_version=snapshot.schema_version,
                proposed_at=snapshot.proposed_at,
                reviewer_id=snapshot.reviewer_id,
                reviewed_at=snapshot.reviewed_at,
            )
        )
        self._session.flush()  # read-your-own-writes

    def clear_pending(self, listing_id: uuid.UUID, org_id: uuid.UUID) -> None:
        """Delete this listing's PENDING rows only — confirmed rows are history."""
        self._session.execute(
            delete(ProductMatchORM).where(
                ProductMatchORM.organization_id == org_id,
                ProductMatchORM.listing_id == listing_id,
                ProductMatchORM.status == "pending",
            )
        )
        self._session.flush()

    def set_status(
        self,
        match_id: uuid.UUID,
        org_id: uuid.UUID,
        *,
        status: str,
        reviewer_id: uuid.UUID | None,
        reviewed_at: datetime,
    ) -> None:
        row = self._session.execute(
            select(ProductMatchORM).where(
                ProductMatchORM.id == match_id,
                ProductMatchORM.organization_id == org_id,
            )
        ).scalar_one_or_none()
        if row is None:
            raise ValueError(f"match {match_id} not visible to org {org_id}")
        row.status = status
        row.reviewer_id = reviewer_id
        row.reviewed_at = reviewed_at
        self._session.flush()


class SqlAlchemyMatchCandidateReader:
    """The comparison inputs (competitor facts + customer candidates)."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def competitor_listing(
        self, listing_id: uuid.UUID, org_id: uuid.UUID
    ) -> CompetitorListingFacts | None:
        row = self._session.execute(
            select(ProductListingORM, ProductORM, SourceORM)
            .join(ProductORM, ProductORM.id == ProductListingORM.product_id)
            .join(SourceORM, SourceORM.id == ProductListingORM.source_id)
            .where(
                ProductListingORM.id == listing_id,
                ProductListingORM.organization_id == org_id,
            )
        ).first()
        if row is None:
            return None
        listing, product, source = row
        category = self._session.execute(
            select(CategoryDefinitionORM).where(
                CategoryDefinitionORM.id == product.category_id,
                CategoryDefinitionORM.organization_id == org_id,
            )
        ).scalar_one_or_none()
        return CompetitorListingFacts(
            listing_id=listing.id,
            competitor_product_id=product.id,
            category_slug=category.slug if category is not None else "",
            brand=product.brand,
            canonical_model=product.canonical_model,
            sku=product.sku,
            gtin=product.gtin,
            attributes=dict(product.attributes or {}),
            title=listing.title,
            source_is_customer_owned=source.is_customer_owned,
        )

    def customer_candidates(self, org_id: uuid.UUID, category_slug: str) -> list[CustomerCandidate]:
        """Products with ≥1 listing via a customer-owned source, in the category.

        Competitor records never compete with each other (8.7): the join
        filters on ``sources.is_customer_owned`` — a competitor product is a
        candidate only if some CUSTOMER source also lists it.
        """
        category = self._session.execute(
            select(CategoryDefinitionORM).where(
                CategoryDefinitionORM.slug == category_slug,
                CategoryDefinitionORM.organization_id == org_id,
            )
        ).scalar_one_or_none()
        if category is None:
            return []
        rows = (
            self._session.execute(
                select(ProductORM)
                .join(ProductListingORM, ProductListingORM.product_id == ProductORM.id)
                .join(SourceORM, SourceORM.id == ProductListingORM.source_id)
                .where(
                    ProductORM.organization_id == org_id,
                    ProductORM.category_id == category.id,
                    ProductORM.lifecycle_status == "active",
                    SourceORM.is_customer_owned.is_(True),
                )
                .distinct()
            )
            .scalars()
            .all()
        )
        candidates: list[CustomerCandidate] = []
        for product in rows:
            title_row = self._session.execute(
                select(ProductListingORM.title)
                .where(ProductListingORM.product_id == product.id)
                .order_by(ProductListingORM.first_seen_at.asc())
                .limit(1)
            ).first()
            candidates.append(
                CustomerCandidate(
                    product_id=product.id,
                    category_slug=category_slug,
                    brand=product.brand,
                    canonical_model=product.canonical_model,
                    sku=product.sku,
                    gtin=product.gtin,
                    attributes=dict(product.attributes or {}),
                    title=title_row[0] if title_row is not None else None,
                )
            )
        return candidates

    def listings_for_source(self, source_id: uuid.UUID, org_id: uuid.UUID) -> Sequence[uuid.UUID]:
        rows = self._session.execute(
            select(ProductListingORM.id).where(
                ProductListingORM.organization_id == org_id,
                ProductListingORM.source_id == source_id,
            )
        ).all()
        return [r[0] for r in rows]

    def product_ids_for_listings(
        self, org_id: uuid.UUID, listing_ids: Sequence[uuid.UUID]
    ) -> dict[uuid.UUID, uuid.UUID]:
        if not listing_ids:
            return {}
        rows = self._session.execute(
            select(ProductListingORM.id, ProductListingORM.product_id).where(
                ProductListingORM.organization_id == org_id,
                ProductListingORM.id.in_(list(listing_ids)),
            )
        ).all()
        return {r[0]: r[1] for r in rows}

    def describe_listings(
        self, org_id: uuid.UUID, listing_ids: Sequence[uuid.UUID]
    ) -> dict[uuid.UUID, str]:
        if not listing_ids:
            return {}
        rows = self._session.execute(
            select(ProductListingORM.id, ProductListingORM.title).where(
                ProductListingORM.organization_id == org_id,
                ProductListingORM.id.in_(list(listing_ids)),
            )
        ).all()
        return {r[0]: r[1] for r in rows}

    def describe_products(
        self, org_id: uuid.UUID, product_ids: Sequence[uuid.UUID]
    ) -> dict[uuid.UUID, str]:
        if not product_ids:
            return {}
        rows = self._session.execute(
            select(ProductORM.id, ProductORM.display_name).where(
                ProductORM.organization_id == org_id,
                ProductORM.id.in_(list(product_ids)),
            )
        ).all()
        return {r[0]: r[1] for r in rows}
