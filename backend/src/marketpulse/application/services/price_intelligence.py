"""Price intelligence use cases (Phase 8, blueprint 10.2 + 9.3 + 13.4 + FR-042..046).

Reads the append-only observation history through the Phase 3 repositories,
converts it into the domain's ``PricePoint`` series, and answers the §10.2
questions — WITHOUT ever combining incomparable values:

- Comparability is (currency, variant_key) per point; buckets never mix.
- The history endpoint REQUIRES currency + variant (an API cannot even ask
  for a mixed series — 13.4's "never graph uncomparable series").
- Changes/movement are pure projections over accepted observations (FR-044:
  history never mutated; FR-045: partial/failed extraction is not a change —
  non-accepted rows never become points; FR-046: equal values are no events).
- Competitor points come through CONFIRMED matches only: an ambiguous
  candidate's prices never leak into a product's comparable set.
"""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any, cast

from marketpulse.application.ports.catalogue import (
    CategoryRepository,
    ProductRepository,
    SourceRepository,
)
from marketpulse.application.ports.matching import (
    MatchCandidateReader,
    MatchRepository,
)
from marketpulse.core.errors import AppError, ErrorCode
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.competitors import (
    COMPETITOR_NOT_FOUND,
)
from marketpulse.domain.matching import MatchStatus
from marketpulse.domain.matching import variant_key as variant_key_of
from marketpulse.domain.price_intelligence import (
    Position,
    PriceBasis,
    PriceChange,
    PricePoint,
    bucket_for,
    comparable_buckets,
    detect_changes,
    movement,
    position_against,
)

_PRICE_STATUS_ACCEPTED = "accepted"
# 10.1 ladder rank for display: exact is the strongest statement.
_CONFIDENCE_RANK = {"exact": 0, "probable": 1, "ambiguous": 2}


class PriceIntelligenceService:
    """Comparable sets, position, history + changes — currency-safe reads."""

    def __init__(
        self,
        *,
        products: ProductRepository,
        sources: SourceRepository,
        categories: CategoryRepository,
        matches: MatchRepository,
        reader: MatchCandidateReader,
    ) -> None:
        self._products = products
        self._sources = sources
        self._categories = categories
        self._matches = matches
        self._reader = reader

    # --- point conversion (the only place entities become domain points) -------

    def _to_point(self, observation: Any, *, category_slug: str) -> PricePoint | None:
        """One accepted observation → one PricePoint; anything else is dropped.

        Non-accepted observations (rejected/flagged) NEVER enter the math
        (FR-045); a priceless observation is availability-only, not a price.
        """
        if observation.quality_status != _PRICE_STATUS_ACCEPTED:
            return None
        if observation.price is None or observation.currency is None:
            return None
        return PricePoint(
            observation_id=str(observation.id),
            listing_id=str(observation.listing_id) if observation.listing_id else None,
            source_id=str(observation.source_id),
            source_name=None,  # resolved in bulk by the caller (one map lookup)
            product_id=str(observation.product_id),
            price=Decimal(observation.price),
            currency=observation.currency,
            observed_at=observation.observed_at,
            variant_key=variant_key_of(category_slug, dict(observation.attributes_snapshot)),
            price_basis=PriceBasis.UNKNOWN,  # 7.7: tax/shipping flags when known (later)
            extractor_version=observation.capture_method,  # the recorded extraction method
            attributes=dict(observation.attributes_snapshot),
            source_url=observation.source_url,
        )

    def _source_names(self, org_id: uuid.UUID) -> dict[uuid.UUID, str]:
        return {source.id: source.name for source in self._sources.list_for_organization(org_id)}

    def _competitor_points(
        self, ctx: TenantContext, product_id: uuid.UUID, category_slug: str
    ) -> list[PricePoint]:
        """Observations behind CONFIRMED matches, as domain points."""
        confirmed = self._matches.list_for_organization(
            ctx.organization_id,
            status=MatchStatus.CONFIRMED.value,
            product_id=product_id,
        )
        if not confirmed:
            return []
        listing_ids = [m.listing_id for m in confirmed]
        listing_to_product = self._reader.product_ids_for_listings(ctx.organization_id, listing_ids)
        names = self._source_names(ctx.organization_id)
        points: list[PricePoint] = []
        seen_products: set[uuid.UUID] = set()
        for listing_id in listing_ids:
            competitor_product = listing_to_product.get(listing_id)
            if competitor_product is None or competitor_product in seen_products:
                continue
            seen_products.add(competitor_product)
            for observation in self._products.list_observations(
                competitor_product, ctx.organization_id, limit=500
            ):
                if observation.listing_id is not None and observation.listing_id != listing_id:
                    continue  # only the matched listing's series
                point = self._to_point(observation, category_slug=category_slug)
                if point is not None:
                    points.append(
                        PricePoint(
                            observation_id=point.observation_id,
                            listing_id=point.listing_id,
                            source_id=point.source_id,
                            source_name=names.get(observation.source_id),
                            product_id=point.product_id,
                            price=point.price,
                            currency=point.currency,
                            observed_at=point.observed_at,
                            variant_key=point.variant_key,
                            price_basis=point.price_basis,
                            extractor_version=point.extractor_version,
                            attributes=point.attributes,
                            source_url=point.source_url,
                        )
                    )
        return points

    def _customer_points(
        self, ctx: TenantContext, product_id: uuid.UUID, category_slug: str
    ) -> list[PricePoint]:
        product = self._products.get(product_id, ctx.organization_id)
        if product is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                "The product does not exist for this organization.",
                status_code=404,
                diagnostic=f"{COMPETITOR_NOT_FOUND}: {product_id}",
            )
        names = self._source_names(ctx.organization_id)
        points: list[PricePoint] = []
        for observation in self._products.list_observations(
            product_id, ctx.organization_id, limit=500
        ):
            point = self._to_point(observation, category_slug=category_slug)
            if point is not None:
                points.append(
                    PricePoint(
                        observation_id=point.observation_id,
                        listing_id=point.listing_id,
                        source_id=point.source_id,
                        source_name=names.get(observation.source_id),
                        product_id=point.product_id,
                        price=point.price,
                        currency=point.currency,
                        observed_at=point.observed_at,
                        variant_key=point.variant_key,
                        price_basis=point.price_basis,
                        extractor_version=point.extractor_version,
                        attributes=point.attributes,
                        source_url=point.source_url,
                    )
                )
        return points

    def _category_slug_for(self, ctx: TenantContext, product_id: uuid.UUID) -> str:
        product = self._products.get(product_id, ctx.organization_id)
        if product is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                "The product does not exist for this organization.",
                status_code=404,
                diagnostic=f"{COMPETITOR_NOT_FOUND}: {product_id}",
            )
        category = self._categories.get(product.category_id, ctx.organization_id)
        if category is None:  # unrepresentable: the product references its category
            raise AppError(
                ErrorCode.INTERNAL_ERROR,
                "The product's category vanished mid-transaction.",
                status_code=500,
            )
        return category.slug

    # --- 1) the comparable set + position (10.2) --------------------------------

    def comparable_set(self, ctx: TenantContext, product_id: uuid.UUID) -> dict[str, Any]:
        """Buckets per (currency, variant) + the customer position (guarded)."""
        category_slug = self._category_slug_for(ctx, product_id)
        customer_points = self._customer_points(ctx, product_id, category_slug)
        competitor_points = self._competitor_points(ctx, product_id, category_slug)
        buckets = comparable_buckets(competitor_points)
        position = position_against(customer_points, buckets)
        return {
            "product_id": str(product_id),
            "buckets": buckets,
            "position": position,
            "customer_points": len(customer_points),
            "competitor_points": len(competitor_points),
        }

    def position(self, ctx: TenantContext, product_id: uuid.UUID) -> Position:
        outcome = self.comparable_set(ctx, product_id)
        position = outcome["position"]
        return cast(Position, position)

    # --- 2) history + changes (9.3 projection; currency+variant REQUIRED) -------

    def history(
        self,
        ctx: TenantContext,
        product_id: uuid.UUID,
        *,
        currency: str,
        variant: str | None = None,
    ) -> dict[str, Any]:
        """One bucket's series per source + the change projection (never mixed).

        ``variant`` defaults to the product's CURRENT deterministic variant key
        (its own attributes) — still exactly one bucket, never a mixture.
        """
        category_slug = self._category_slug_for(ctx, product_id)
        if variant is None:
            product = self._products.get(product_id, ctx.organization_id)
            if product is None:
                raise AppError(
                    ErrorCode.NOT_FOUND,
                    "The product does not exist for this organization.",
                    status_code=404,
                    diagnostic=f"{COMPETITOR_NOT_FOUND}: {product_id}",
                )
            variant = variant_key_of(category_slug, dict(product.attributes))
        customer_points = self._customer_points(ctx, product_id, category_slug)
        competitor_points = self._competitor_points(ctx, product_id, category_slug)
        all_points = customer_points + competitor_points
        bucket = bucket_for(all_points, currency=currency, variant=variant)
        if bucket is None:
            return {
                "product_id": str(product_id),
                "currency": currency,
                "variant_key": variant,
                "series": [],
                "changes": [],
                "movement": movement([], currency=currency, variant=variant),
                "note": "no observations in this currency/variant bucket",
            }
        customer_series = sorted(
            (p for p in customer_points if p.currency == currency and p.variant_key == variant),
            key=lambda p: p.observed_at,
        )
        competitor_series = sorted(
            (p for p in competitor_points if p.currency == currency and p.variant_key == variant),
            key=lambda p: p.observed_at,
        )
        # 9.3 change detection is PER SERIES: the customer's own price and each
        # competitor's price are different sellers' facts — never one sequence.
        changes: list[PriceChange] = detect_changes(customer_series) + detect_changes(
            competitor_series
        )
        return {
            "product_id": str(product_id),
            "currency": currency,
            "variant_key": variant,
            "bucket": bucket,
            "customer_series": customer_series,
            "competitor_series": competitor_series,
            "changes": changes,
            # movement is the OWNER's own price movement (their price, their trend)
            "movement": movement(customer_series, currency=currency, variant=variant),
        }

    # --- 3) the §13.4 comparison table -------------------------------------------

    def summary(
        self,
        ctx: TenantContext,
        *,
        product_id: uuid.UUID | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """Per-product rows: customer price vs the comparable range + freshness.

        Only customer-owned catalogue products with at least one observation
        produce rows; a product without a comparable competitor set reports an
        honest empty range (never a fabricated number).
        """
        # §13.4 rows describe the CUSTOMER's catalogue: the candidate reader's
        # customer-owned products (competitor auto-products never appear).
        if product_id is not None:
            candidates = [
                c
                for c in self._reader.customer_candidates(
                    ctx.organization_id, self._category_slug_for(ctx, product_id)
                )
                if c.product_id == product_id
            ]
            products: list[Any] = [
                self._products.get(c.product_id, ctx.organization_id) for c in candidates
            ]
            products = [p for p in products if p is not None]
        else:
            products = []
            for category in self._categories.list_for_organization(ctx.organization_id):
                for candidate in self._reader.customer_candidates(
                    ctx.organization_id, category.slug
                ):
                    product = self._products.get(candidate.product_id, ctx.organization_id)
                    if product is not None:
                        products.append(product)
        rows: list[dict[str, Any]] = []
        for product in products[:limit]:
            category_slug = self._category_slug_for(ctx, product.id)
            customer_points = self._customer_points(ctx, product.id, category_slug)
            if not customer_points:
                continue
            competitor_points = self._competitor_points(ctx, product.id, category_slug)
            buckets = comparable_buckets(competitor_points)
            position = position_against(customer_points, buckets)
            matches = self._matches.list_for_organization(
                ctx.organization_id,
                status=MatchStatus.CONFIRMED.value,
                product_id=product.id,
            )
            rows.append(
                {
                    "product_id": str(product.id),
                    "product_name": product.display_name,
                    "category_slug": category_slug,
                    "position": position,
                    "buckets": buckets,
                    "match_count": len(matches),
                    # the BEST confidence among confirmed matches (exact wins)
                    "match_confidence": (
                        min(
                            (m.match_type for m in matches),
                            key=lambda t: _CONFIDENCE_RANK.get(t, 99),
                        )
                        if matches
                        else None
                    ),
                }
            )
        return rows
