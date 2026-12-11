"""Price intelligence over in-memory doubles (Phase 8, blueprint 10.2 + 13.4).

Proves the exit gate end to end at the service layer: a confirmed match feeds
the comparable set, buckets never mix currencies/variants, position is honest,
and the history+changes projection is deterministic. Also proves that an
AMBIGUOUS (pending) match's prices NEVER leak into a comparable set.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from marketpulse.application.ports.matching import (
    CustomerCandidate,
)
from marketpulse.application.services.price_intelligence import PriceIntelligenceService
from marketpulse.core.errors import AppError
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.entities import (
    CategoryDefinition,
    Product,
    ProductListing,
    ProductObservation,
)
from tests.fakes import (
    FakeCategoryRepository,
    FakeMatchCandidateReader,
    FakeMatchRepository,
    FakeProductRepository,
    FakeSourceRepository,
)

T0 = datetime(2026, 11, 1, 12, 0, 0, tzinfo=UTC)
ORG = uuid.uuid4()
USER = uuid.uuid4()
CTX = TenantContext(organization_id=ORG, user_id=USER)
CATEGORY = uuid.uuid4()
CUSTOMER_PRODUCT = uuid.uuid4()
COMP_PRODUCT = uuid.uuid4()
LISTING = uuid.uuid4()
CUST_SOURCE = uuid.uuid4()
COMP_SOURCE = uuid.uuid4()


def make_service() -> tuple[
    PriceIntelligenceService,
    FakeProductRepository,
    FakeMatchRepository,
    FakeMatchCandidateReader,
    FakeSourceRepository,
]:
    products = FakeProductRepository()
    sources = FakeSourceRepository()
    categories = FakeCategoryRepository()
    categories.add(
        CategoryDefinition(
            id=CATEGORY,
            organization_id=ORG,
            slug="laptops",
            display_name="Laptops",
            schema_version=1,
            attributes_schema={"required": [], "properties": {}},
            comparison_profile={"weights": {}},
            created_at=T0,
            updated_at=T0,
        )
    )
    matches = FakeMatchRepository()
    reader = FakeMatchCandidateReader()
    service = PriceIntelligenceService(
        products=products,
        sources=sources,
        categories=categories,
        matches=matches,
        reader=reader,
    )
    return service, products, matches, reader, sources


def add_product(products: FakeProductRepository, product_id: uuid.UUID, **overrides: Any) -> None:
    defaults: dict = {
        "id": product_id,
        "organization_id": ORG,
        "category_id": CATEGORY,
        "display_name": "Dell XPS 15",
        "brand": "Dell",
        "manufacturer": None,
        "canonical_model": "XPS 15 9530",
        "sku": None,
        "gtin": None,
        "canonical_url": None,
        "attributes": {"storage_gb": 512},
        "attributes_schema_version": 1,
        "identity_key": f"laptops|dell|xps 15 9530|{product_id.hex[:8]}",
        "lifecycle_status": "active",
        "current_price": None,
        "current_currency": None,
        "current_availability": None,
        "last_observed_at": None,
        "created_at": T0,
        "updated_at": T0,
    }
    defaults.update(overrides)
    products.add(Product(**defaults))


def add_observation(
    products: FakeProductRepository,
    *,
    product_id: uuid.UUID,
    price: str,
    currency: str = "USD",
    at: datetime = T0,
    listing_id: uuid.UUID | None = LISTING,
    source_id: uuid.UUID = CUST_SOURCE,
    attributes: dict | None = None,
    quality: str = "accepted",
) -> None:
    products.add_observation(
        ProductObservation(
            id=uuid.uuid4(),
            organization_id=ORG,
            product_id=product_id,
            listing_id=listing_id,
            source_id=source_id,
            capture_method="web" if source_id == COMP_SOURCE else "csv",
            observed_at=at,
            collected_at=at,
            price=price,
            currency=currency,
            availability="in_stock",
            attributes_snapshot=attributes if attributes is not None else {"storage_gb": 512},
            source_url=None,
            content_hash=None,
            quality_status=quality,
        )
    )


def add_listing(products: FakeProductRepository) -> None:
    products.add_listing(
        ProductListing(
            id=LISTING,
            organization_id=ORG,
            product_id=COMP_PRODUCT,
            source_id=COMP_SOURCE,
            external_id="nexa-1",
            title="Dell XPS 15 9530",
            listing_url=None,
            listing_status="active",
            first_seen_at=T0,
            last_seen_at=T0,
            created_at=T0,
            updated_at=T0,
        )
    )


def seed_confirmed_match(matches: FakeMatchRepository, reader: FakeMatchCandidateReader) -> None:
    from marketpulse.application.ports.matching import MatchSnapshot

    matches.create(
        MatchSnapshot(
            id=uuid.uuid4(),
            organization_id=ORG,
            listing_id=LISTING,
            product_id=CUSTOMER_PRODUCT,
            match_type="exact",
            status="confirmed",
            score=Decimal("1.0000"),
            method="identifier",
            matched_fields=("gtin",),
            conflicts=(),
            detail={},
            category_slug="laptops",
            schema_version=1,
            proposed_at=T0,
            reviewer_id=None,
            reviewed_at=None,
            created_at=T0,
            updated_at=T0,
        )
    )
    reader.listing_to_product[LISTING] = COMP_PRODUCT


def seed_sources(sources) -> None:
    from marketpulse.domain.entities import Source

    sources.add(
        Source(
            id=CUST_SOURCE,
            organization_id=ORG,
            name="Owner CSV",
            source_type="csv",
            is_customer_owned=True,
            created_at=T0,
            updated_at=T0,
        )
    )
    sources.add(
        Source(
            id=COMP_SOURCE,
            organization_id=ORG,
            name="NexaTech",
            source_type="web",
            is_customer_owned=False,
            created_at=T0,
            updated_at=T0,
        )
    )


class TestComparableSet:
    def test_confirmed_match_feeds_the_bucket(self) -> None:
        service, products, matches, reader, sources = make_service()
        seed_sources(sources)
        add_product(products, CUSTOMER_PRODUCT)
        add_product(products, COMP_PRODUCT, display_name="NexaBook listing")
        add_listing(products)
        seed_confirmed_match(matches, reader)
        # the customer's own price + two competitor observations over time
        add_observation(
            products,
            product_id=CUSTOMER_PRODUCT,
            price="899.00",
            listing_id=None,
            source_id=CUST_SOURCE,
        )
        add_observation(
            products, product_id=COMP_PRODUCT, price="799.00", at=T0, source_id=COMP_SOURCE
        )
        add_observation(
            products,
            product_id=COMP_PRODUCT,
            price="849.50",
            at=T0 + timedelta(days=1),
            source_id=COMP_SOURCE,
        )
        outcome = service.comparable_set(CTX, CUSTOMER_PRODUCT)
        assert outcome["competitor_points"] == 2
        assert outcome["customer_points"] == 1
        buckets = outcome["buckets"]
        assert len(buckets) == 1
        assert buckets[0].currency == "USD"
        assert buckets[0].minimum == Decimal("799.00")
        assert buckets[0].maximum == Decimal("849.50")
        assert buckets[0].sample_count == 2
        assert buckets[0].sources == ("NexaTech",)
        position = outcome["position"]
        assert position.comparable is True
        assert position.customer_price == Decimal("899.00")
        assert position.absolute_to_median == Decimal("899.00") - Decimal("824.25")

    def test_pending_match_prices_never_leak(self) -> None:
        service, products, matches, reader, sources = make_service()
        seed_sources(sources)
        add_product(products, CUSTOMER_PRODUCT)
        add_product(products, COMP_PRODUCT)
        add_listing(products)
        # the match is PENDING (ambiguous) — its prices must NOT be comparable
        from marketpulse.application.ports.matching import MatchSnapshot

        matches.create(
            MatchSnapshot(
                id=uuid.uuid4(),
                organization_id=ORG,
                listing_id=LISTING,
                product_id=CUSTOMER_PRODUCT,
                match_type="ambiguous",
                status="pending",
                score=Decimal("0.6000"),
                method="rules",
                matched_fields=(),
                conflicts=("capacity",),
                detail={},
                category_slug="laptops",
                schema_version=1,
                proposed_at=T0,
                reviewer_id=None,
                reviewed_at=None,
                created_at=T0,
                updated_at=T0,
            )
        )
        reader.listing_to_product[LISTING] = COMP_PRODUCT
        add_observation(
            products,
            product_id=CUSTOMER_PRODUCT,
            price="899.00",
            listing_id=None,
            source_id=CUST_SOURCE,
        )
        add_observation(products, product_id=COMP_PRODUCT, price="799.00")
        outcome = service.comparable_set(CTX, CUSTOMER_PRODUCT)
        assert outcome["competitor_points"] == 0
        assert outcome["buckets"] == []
        assert outcome["position"].comparable is False

    def test_mixed_currencies_stay_separate_buckets(self) -> None:
        service, products, matches, reader, sources = make_service()
        seed_sources(sources)
        add_product(products, CUSTOMER_PRODUCT)
        add_product(products, COMP_PRODUCT)
        add_listing(products)
        seed_confirmed_match(matches, reader)
        add_observation(
            products,
            product_id=CUSTOMER_PRODUCT,
            price="899.00",
            listing_id=None,
            source_id=CUST_SOURCE,
        )
        add_observation(products, product_id=COMP_PRODUCT, price="799.00", source_id=COMP_SOURCE)
        add_observation(
            products,
            product_id=COMP_PRODUCT,
            price="12000.00",
            currency="ETB",
            source_id=COMP_SOURCE,
        )
        outcome = service.comparable_set(CTX, CUSTOMER_PRODUCT)
        currencies = {b.currency for b in outcome["buckets"]}
        assert currencies == {"USD", "ETB"}  # two buckets, never one
        # the customer's USD price positions only against the USD bucket
        assert outcome["position"].comparable is True

    def test_variant_difference_is_a_separate_bucket(self) -> None:
        service, products, matches, reader, sources = make_service()
        seed_sources(sources)
        add_product(products, CUSTOMER_PRODUCT)
        add_product(products, COMP_PRODUCT)
        add_listing(products)
        seed_confirmed_match(matches, reader)
        add_observation(
            products,
            product_id=CUSTOMER_PRODUCT,
            price="899.00",
            listing_id=None,
            source_id=CUST_SOURCE,
        )
        # a competitor observation of the 256GB variant — NOT comparable
        add_observation(
            products,
            product_id=COMP_PRODUCT,
            price="799.00",
            attributes={"storage_gb": 256},
            source_id=COMP_SOURCE,
        )
        outcome = service.comparable_set(CTX, CUSTOMER_PRODUCT)
        variants = {b.variant_key for b in outcome["buckets"]}
        assert variants == {"base[capacity=256]"}  # ONLY the competitor point
        assert outcome["position"].comparable is False  # no bucket for the customer's

    def test_unknown_product_is_404(self) -> None:
        service, _, _, _, _ = make_service()
        with pytest.raises(AppError) as excinfo:
            service.comparable_set(CTX, uuid.uuid4())
        assert excinfo.value.status_code == 404


class TestHistory:
    def _seed_history(self) -> tuple[PriceIntelligenceService, FakeProductRepository]:
        service, products, matches, reader, sources = make_service()
        seed_sources(sources)
        add_product(products, CUSTOMER_PRODUCT)
        add_product(products, COMP_PRODUCT)
        add_listing(products)
        seed_confirmed_match(matches, reader)
        add_observation(
            products,
            product_id=CUSTOMER_PRODUCT,
            price="899.00",
            listing_id=None,
            source_id=CUST_SOURCE,
            at=T0,
        )
        add_observation(
            products, product_id=COMP_PRODUCT, price="799.00", at=T0, source_id=COMP_SOURCE
        )
        add_observation(
            products,
            product_id=COMP_PRODUCT,
            price="849.50",
            at=T0 + timedelta(days=1),
            source_id=COMP_SOURCE,
        )
        add_observation(
            products, product_id=COMP_PRODUCT, price="849.50", at=T0 + timedelta(days=2)
        )  # equal → no change event
        return service, products

    def test_series_and_changes_per_bucket(self) -> None:
        service, _ = self._seed_history()
        outcome = service.history(CTX, CUSTOMER_PRODUCT, currency="USD")
        assert outcome["currency"] == "USD"
        assert outcome["variant_key"] == "base[capacity=512]"
        assert len(outcome["customer_series"]) == 1
        assert len(outcome["competitor_series"]) == 3
        changes = outcome["changes"]
        assert len(changes) == 1  # per-side projection: 799 → 849.50 (equal = no event)
        assert changes[0].before == Decimal("799.00")
        assert changes[0].after == Decimal("849.50")
        assert changes[0].confidence.value == "confirmed"
        # movement is the OWNER's own price movement (single point → honest None)
        assert outcome["movement"]["movement"] is None

    def test_history_requires_currency_guard(self) -> None:
        service, _ = self._seed_history()
        outcome = service.history(CTX, CUSTOMER_PRODUCT, currency="GBP")
        assert outcome["series"] == []
        assert outcome["changes"] == []
        assert "no observations" in outcome["note"]

    def test_history_with_explicit_variant(self) -> None:
        service, _ = self._seed_history()
        outcome = service.history(
            CTX, CUSTOMER_PRODUCT, currency="USD", variant="base[capacity=256]"
        )
        assert outcome["changes"] == []  # a different variant bucket is empty


class TestSummary:
    def test_rows_carry_range_and_confidence(self) -> None:
        service, products, matches, reader, sources = make_service()
        seed_sources(sources)
        add_product(products, CUSTOMER_PRODUCT)
        add_product(products, COMP_PRODUCT)
        add_listing(products)
        seed_confirmed_match(matches, reader)
        reader.customer_facts["laptops"] = [
            CustomerCandidate(
                product_id=CUSTOMER_PRODUCT,
                category_slug="laptops",
                brand="Dell",
                canonical_model="XPS 15 9530",
                sku=None,
                gtin=None,
                attributes={"storage_gb": 512},
                title="Dell XPS 15 9530",
            )
        ]
        add_observation(
            products,
            product_id=CUSTOMER_PRODUCT,
            price="899.00",
            listing_id=None,
            source_id=CUST_SOURCE,
        )
        add_observation(products, product_id=COMP_PRODUCT, price="799.00", source_id=COMP_SOURCE)
        rows = service.summary(CTX)
        assert len(rows) == 1
        row = rows[0]
        assert row["product_name"] == "Dell XPS 15"
        assert row["match_confidence"] == "exact"
        assert row["match_count"] == 1
        assert row["position"].comparable is True

    def test_products_without_observations_produce_no_rows(self) -> None:
        service, products, _, _, _ = make_service()
        add_product(products, CUSTOMER_PRODUCT)
        assert service.summary(CTX) == []
