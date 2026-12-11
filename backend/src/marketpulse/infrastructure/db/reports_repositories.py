"""Report persistence + the real-inputs provider (Phase 13, blueprint FR-085).

``SqlAlchemyReportRepository`` implements the ``ReportRepository`` port on the
tenant-scoped session (RLS is the second layer): the STORED snapshot is the
truth — sections and citations round-trip as JSONB exactly as composed, so a
later export renders the same bytes the generation produced.

``SqlAlchemyReportInputsProvider`` implements the ``ReportInputsProvider``
port by composing the EXISTING adapters (the Phase 11 provider precedent): the
tool-catalog's ORM queries for counts/health, and the Phase 8 match/reader
adapters for like-for-like price comparables. Bucket safety (10.2) is honored
here: only prices in the customer product's own (currency, variant) bucket are
gathered; everything else is left out rather than averaged in. A missing price
stays missing (``None``) — never a fabricated number.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from marketpulse.domain.alerts import AlertStatus
from marketpulse.domain.matching import MatchStatus
from marketpulse.domain.matching import variant_key as variant_key_of
from marketpulse.domain.reports import (
    CategoryCount,
    CompetitorInputs,
    CompetitorRow,
    OpenAlertRow,
    OpportunityFact,
    OpportunityInputs,
    PriceComparable,
    PriceInputs,
    ReportSection,
    ReportSnapshot,
    SnapshotInputs,
    SourceHealthRow,
)
from marketpulse.infrastructure.db.catalogue_repositories import (
    SqlAlchemyProductRepository,
)
from marketpulse.infrastructure.db.matching_repositories import (
    SqlAlchemyMatchCandidateReader,
    SqlAlchemyMatchRepository,
)
from marketpulse.infrastructure.db.models.alert import AlertORM
from marketpulse.infrastructure.db.models.category import CategoryDefinitionORM
from marketpulse.infrastructure.db.models.competitor import (
    CompetitorCategoryCoverageORM,
    CompetitorORM,
)
from marketpulse.infrastructure.db.models.opportunities import OpportunityORM
from marketpulse.infrastructure.db.models.product import ProductORM
from marketpulse.infrastructure.db.models.reports import ReportORM
from marketpulse.infrastructure.db.models.source import SourceORM

#: The report summarizes a bounded slice of the workspace (a report is a
#: document, not a data dump); every gather is capped so generation stays fast.
_MAX_CATEGORIES = 100
_MAX_SOURCES = 200
_MAX_COMPETITORS = 200
_MAX_ALERTS = 50
_MAX_PRODUCTS = 100
_OBSERVATION_WINDOW = 500


def _sections_from_row(row: ReportORM) -> tuple[ReportSection, ...]:
    return tuple(
        ReportSection(
            title=str(section.get("title", "")),
            rows=tuple(dict(item) for item in section.get("rows", [])),
            notes=section.get("notes"),
        )
        for section in (row.sections or [])
    )


def _sections_to_json(sections: tuple[ReportSection, ...]) -> list[dict[str, object]]:
    return [
        {
            "title": section.title,
            "rows": [dict(item) for item in section.rows],
            "notes": section.notes,
        }
        for section in sections
    ]


class SqlAlchemyReportRepository:
    """Draft persistence on the caller's tenant-scoped session."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def save(self, snapshot: ReportSnapshot) -> bool:
        row = ReportORM(
            id=snapshot.id,
            organization_id=snapshot.organization_id,
            created_by=snapshot.created_by,
            kind=snapshot.kind,
            title=snapshot.title,
            status=snapshot.status,
            params=dict(snapshot.params),
            sections=_sections_to_json(snapshot.sections),
            citations=[dict(item) for item in snapshot.citations],
            limitations=snapshot.limitations,
            report_version=snapshot.report_version,
            generated_at=snapshot.generated_at,
            generation_ms=snapshot.generation_ms,
            idempotency_key=snapshot.idempotency_key,
            created_at=snapshot.created_at,
            updated_at=snapshot.created_at,
        )
        self._session.add(row)
        self._session.flush()
        return True

    def _snapshot(self, row: ReportORM) -> ReportSnapshot:
        return ReportSnapshot(
            id=row.id,
            organization_id=row.organization_id,
            created_by=row.created_by,
            kind=row.kind,
            title=row.title,
            status=row.status,
            params=dict(row.params or {}),
            sections=_sections_from_row(row),
            citations=tuple(dict(item) for item in (row.citations or [])),
            limitations=row.limitations,
            report_version=row.report_version,
            generated_at=row.generated_at,
            generation_ms=row.generation_ms,
            idempotency_key=row.idempotency_key,
            created_at=row.created_at,
        )

    def get(self, report_id: uuid.UUID, org_id: uuid.UUID) -> ReportSnapshot | None:
        row = self._session.execute(
            select(ReportORM).where(ReportORM.id == report_id, ReportORM.organization_id == org_id)
        ).scalar_one_or_none()
        return None if row is None else self._snapshot(row)

    def find_by_idempotency_key(self, org_id: uuid.UUID, key: str) -> ReportSnapshot | None:
        row = self._session.execute(
            select(ReportORM).where(
                ReportORM.organization_id == org_id, ReportORM.idempotency_key == key
            )
        ).scalar_one_or_none()
        return None if row is None else self._snapshot(row)

    def list(
        self,
        org_id: uuid.UUID,
        *,
        kind: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[ReportSnapshot]:
        stmt = (
            select(ReportORM)
            .where(ReportORM.organization_id == org_id)
            .order_by(ReportORM.created_at.desc(), ReportORM.id)
            .limit(limit)
            .offset(offset)
        )
        if kind is not None:
            stmt = stmt.where(ReportORM.kind == kind)
        rows = self._session.execute(stmt).scalars().all()
        return [self._snapshot(row) for row in rows]

    def delete(self, report_id: uuid.UUID, org_id: uuid.UUID) -> bool:
        row = self._session.execute(
            select(ReportORM).where(ReportORM.id == report_id, ReportORM.organization_id == org_id)
        ).scalar_one_or_none()
        if row is None:
            return False
        self._session.delete(row)
        self._session.flush()
        return True


class SqlAlchemyReportInputsProvider:
    """Gathers the real rows each composer consumes (the composition seam)."""

    _OPEN_ALERT_STATUSES = (
        AlertStatus.UNREAD.value,
        AlertStatus.READ.value,
        AlertStatus.ACKNOWLEDGED.value,
    )

    def __init__(self, session: Session) -> None:
        self._session = session
        self._products = SqlAlchemyProductRepository(session)
        self._matches = SqlAlchemyMatchRepository(session)
        self._reader = SqlAlchemyMatchCandidateReader(session)

    # --- shared row gathers -----------------------------------------------------

    def _source_rows(self, org_id: uuid.UUID) -> tuple[SourceHealthRow, ...]:
        rows = (
            self._session.execute(
                select(SourceORM)
                .where(SourceORM.organization_id == org_id)
                .order_by(SourceORM.created_at.desc())
                .limit(_MAX_SOURCES)
            )
            .scalars()
            .all()
        )
        return tuple(
            SourceHealthRow(
                id=row.id,
                name=row.name,
                source_type=row.source_type,
                is_customer_owned=row.is_customer_owned,
                status=row.status,
                last_sync_ok_at=row.last_sync_ok_at,
                next_sync_at=row.next_sync_at,
                failure_streak=row.sync_failure_streak,
                source_url=row.source_url,
            )
            for row in rows
        )

    def _competitor_rows(self, org_id: uuid.UUID) -> tuple[CompetitorRow, ...]:
        competitors = (
            self._session.execute(
                select(CompetitorORM)
                .where(CompetitorORM.organization_id == org_id)
                .order_by(CompetitorORM.created_at.desc())
                .limit(_MAX_COMPETITORS)
            )
            .scalars()
            .all()
        )
        coverage = (
            self._session.execute(
                select(CompetitorCategoryCoverageORM).where(
                    CompetitorCategoryCoverageORM.organization_id == org_id
                )
            )
            .scalars()
            .all()
        )
        by_competitor: dict[uuid.UUID, list[str]] = {}
        for item in coverage:
            by_competitor.setdefault(item.competitor_id, []).append(item.category_slug)
        return tuple(
            CompetitorRow(
                id=competitor.id,
                name=competitor.name,
                lifecycle=competitor.lifecycle,
                classification=competitor.classification,
                origin=competitor.origin,
                coverage_slugs=tuple(sorted(by_competitor.get(competitor.id, []))),
                updated_at=competitor.updated_at,
                canonical_url=competitor.canonical_url,
            )
            for competitor in competitors
        )

    # --- the four gather methods (the port) --------------------------------------

    def gather_snapshot(self, org_id: uuid.UUID) -> SnapshotInputs:
        count_rows = self._session.execute(
            select(
                CategoryDefinitionORM.id,
                CategoryDefinitionORM.slug,
                CategoryDefinitionORM.display_name,
                func.count(ProductORM.id),
            )
            .join(ProductORM, ProductORM.category_id == CategoryDefinitionORM.id, isouter=True)
            .where(CategoryDefinitionORM.organization_id == org_id)
            .group_by(
                CategoryDefinitionORM.id,
                CategoryDefinitionORM.slug,
                CategoryDefinitionORM.display_name,
            )
            .order_by(CategoryDefinitionORM.slug)
            .limit(_MAX_CATEGORIES)
        ).all()
        categories = tuple(
            CategoryCount(id=row_id, slug=slug, display_name=display, product_count=int(count))
            for row_id, slug, display, count in count_rows
        )
        alerts = (
            self._session.execute(
                select(AlertORM)
                .where(
                    AlertORM.organization_id == org_id,
                    AlertORM.status.in_(self._OPEN_ALERT_STATUSES),
                )
                .order_by(AlertORM.created_at.desc())
                .limit(_MAX_ALERTS)
            )
            .scalars()
            .all()
        )
        return SnapshotInputs(
            generated_at=datetime.now(UTC),
            categories=categories,
            sources=self._source_rows(org_id),
            competitors=self._competitor_rows(org_id),
            open_alerts=tuple(
                OpenAlertRow(
                    id=alert.id,
                    title=alert.title,
                    severity=alert.severity,
                    status=alert.status,
                    created_at=alert.created_at,
                    source_url=(
                        alert.evidence.get("source_url")
                        if isinstance(alert.evidence, dict)
                        else None
                    ),
                )
                for alert in alerts
            ),
        )

    def gather_prices(self, org_id: uuid.UUID, *, category_slug: str | None) -> PriceInputs:
        products: list[PriceComparable] = []
        categories = (
            self._session.execute(
                select(CategoryDefinitionORM)
                .where(CategoryDefinitionORM.organization_id == org_id)
                .order_by(CategoryDefinitionORM.slug)
            )
            .scalars()
            .all()
        )
        for category in categories:
            if category_slug is not None and category.slug != category_slug:
                continue
            if len(products) >= _MAX_PRODUCTS:
                break
            for candidate in self._reader.customer_candidates(org_id, category.slug):
                if len(products) >= _MAX_PRODUCTS:
                    break
                comparable = self._price_comparable(org_id, candidate.product_id, category.slug)
                if comparable is not None:
                    products.append(comparable)
        products.sort(key=lambda item: item.product_name)
        return PriceInputs(
            generated_at=datetime.now(UTC),
            category_slug=category_slug,
            products=tuple(products),
        )

    def gather_competitors(self, org_id: uuid.UUID) -> CompetitorInputs:
        return CompetitorInputs(
            generated_at=datetime.now(UTC),
            competitors=self._competitor_rows(org_id),
            sources=self._source_rows(org_id),
        )

    def gather_opportunities(self, org_id: uuid.UUID) -> OpportunityInputs:
        rows = (
            self._session.execute(
                select(OpportunityORM)
                .where(OpportunityORM.organization_id == org_id)
                .order_by(OpportunityORM.score.desc(), OpportunityORM.category_slug)
                .limit(_MAX_COMPETITORS)
            )
            .scalars()
            .all()
        )
        return OpportunityInputs(
            generated_at=datetime.now(UTC),
            opportunities=tuple(
                OpportunityFact(
                    id=row.id,
                    category_slug=row.category_slug,
                    display_name=row.display_name,
                    score=row.score,
                    confidence=row.confidence,
                    status=row.status,
                    score_version=row.score_version,
                    updated_at=row.updated_at,
                )
                for row in rows
            ),
        )

    # --- the like-for-like comparable (the Phase 8 rule, provider-side) ----------

    def _price_comparable(
        self, org_id: uuid.UUID, product_id: uuid.UUID, category_slug: str
    ) -> PriceComparable | None:
        """The customer product's latest accepted price + same-bucket competitor prices.

        Mirrors the Phase 8 service semantics with the SAME adapters: only the
        latest accepted, priced observation is the customer's price; competitor
        prices come from CONFIRMED matches' own latest accepted observation and
        enter ONLY when currency and variant key both match (10.2).
        """
        product = self._products.get(product_id, org_id)
        if product is None:
            return None
        our_point: tuple[Decimal, str, datetime, dict[str, Any]] | None = None
        for observation in self._products.list_observations(
            product_id, org_id, limit=_OBSERVATION_WINDOW
        ):
            if observation.quality_status != "accepted":
                continue
            if observation.price is None or observation.currency is None:
                continue
            our_point = (
                Decimal(observation.price),
                observation.currency,
                observation.observed_at,
                dict(observation.attributes_snapshot),
            )
            break  # newest-first: the first accepted priced row IS the latest
        if our_point is None:
            return None
        our_price, our_currency, observed_at, our_attributes = our_point
        our_variant = variant_key_of(category_slug, our_attributes)
        prices: list[Decimal] = []
        confirmed = self._matches.list_for_organization(
            org_id, status=MatchStatus.CONFIRMED.value, product_id=product_id
        )
        if confirmed:
            listing_to_product = self._reader.product_ids_for_listings(
                org_id, [match.listing_id for match in confirmed]
            )
            seen_products: set[uuid.UUID] = set()
            for match in confirmed:
                competitor_product = listing_to_product.get(match.listing_id)
                if competitor_product is None or competitor_product in seen_products:
                    continue
                seen_products.add(competitor_product)
                for observation in self._products.list_observations(
                    competitor_product, org_id, limit=_OBSERVATION_WINDOW
                ):
                    if (
                        observation.listing_id is not None
                        and observation.listing_id != match.listing_id
                    ):
                        continue  # only the matched listing's series
                    if observation.quality_status != "accepted":
                        continue
                    if observation.price is None or observation.currency is None:
                        continue
                    if observation.currency != our_currency:
                        continue
                    variant = variant_key_of(category_slug, dict(observation.attributes_snapshot))
                    if variant != our_variant:
                        continue
                    prices.append(Decimal(observation.price))
        return PriceComparable(
            product_id=product_id,
            product_name=product.display_name,
            category_slug=category_slug,
            currency=our_currency,
            our_price=our_price,
            competitor_prices=tuple(prices),
            last_observed_at=observed_at,
            canonical_url=product.canonical_url,
        )
