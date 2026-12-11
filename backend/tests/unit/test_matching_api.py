"""The matching/price-intelligence API contracts over HTTP (Phase 8, §10/13.4).

Real FastAPI routing, real tenant resolution and role enforcement, in-memory
doubles behind the dependency overrides — how the Price Intelligence page and
the review queue drive the system.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal

from fastapi.testclient import TestClient

from marketpulse.api.deps import (
    get_match_service,
    get_membership_repository,
    get_price_intelligence_service,
)
from marketpulse.application.ports.matching import (
    CompetitorListingFacts,
    CustomerCandidate,
    MatchSnapshot,
)
from marketpulse.application.services.audit import AuditService
from marketpulse.application.services.matching import MatchService
from marketpulse.application.services.price_intelligence import PriceIntelligenceService
from marketpulse.config import Settings
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.entities import (
    Product,
    ProductListing,
    ProductObservation,
    Source,
)
from marketpulse.main import create_app
from tests.fakes import (
    FakeCategoryRepository,
    FakeClock,
    FakeMatchCandidateReader,
    FakeMatchRepository,
    FakeMembershipRepositoryWithUsers,
    FakeProductRepository,
    FakeSourceRepository,
    RecordingAuditWriter,
    make_category,
    make_membership,
)

T0 = datetime(2026, 11, 23, 12, 0, 0, tzinfo=UTC)
OWNER_ID = uuid.uuid4()
ORG = uuid.uuid4()
CATEGORY = uuid.uuid4()
CUSTOMER_PRODUCT = uuid.uuid4()
COMP_PRODUCT = uuid.uuid4()
LISTING = uuid.uuid4()
CUST_SOURCE = uuid.uuid4()
COMP_SOURCE = uuid.uuid4()
MATCH_ID = uuid.uuid4()


class _FixedResolver:
    def __init__(self, ctx: TenantContext) -> None:
        self._ctx = ctx

    def resolve(self, headers: object) -> TenantContext | None:
        return self._ctx


def _world() -> tuple[
    MatchService,
    PriceIntelligenceService,
    FakeMatchRepository,
    FakeMatchCandidateReader,
    FakeProductRepository,
]:
    memberships = FakeMembershipRepositoryWithUsers()
    memberships.add(make_membership(organization_id=ORG, user_id=OWNER_ID, role="owner"))
    categories = FakeCategoryRepository()
    laptops = make_category(slug="laptops", organization_id=ORG)
    categories.add(laptops)
    products = FakeProductRepository()
    sources = FakeSourceRepository()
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
    products.add(
        Product(
            id=CUSTOMER_PRODUCT,
            organization_id=ORG,
            category_id=laptops.id,
            display_name="Dell XPS 15",
            brand="Dell",
            manufacturer=None,
            canonical_model="XPS 15 9530",
            sku=None,
            gtin=None,
            canonical_url=None,
            attributes={"storage_gb": 512},
            attributes_schema_version=1,
            identity_key="laptops|dell|xps|1",
            lifecycle_status="active",
            current_price="899.00",
            current_currency="USD",
            current_availability="in_stock",
            last_observed_at=T0,
            created_at=T0,
            updated_at=T0,
        )
    )
    products.add(
        Product(
            id=COMP_PRODUCT,
            organization_id=ORG,
            category_id=laptops.id,
            display_name="Dell XPS 15 (nexa)",
            brand="Dell",
            manufacturer=None,
            canonical_model="XPS 15 9530",
            sku=None,
            gtin=None,
            canonical_url=None,
            attributes={"storage_gb": 512},
            attributes_schema_version=1,
            identity_key="laptops|dell|xps|2",
            lifecycle_status="active",
            current_price="799.00",
            current_currency="USD",
            current_availability="in_stock",
            last_observed_at=T0,
            created_at=T0,
            updated_at=T0,
        )
    )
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
    products.add_observation(
        ProductObservation(
            id=uuid.uuid4(),
            organization_id=ORG,
            product_id=CUSTOMER_PRODUCT,
            listing_id=None,
            source_id=CUST_SOURCE,
            capture_method="csv",
            observed_at=T0,
            collected_at=T0,
            price="899.00",
            currency="USD",
            availability="in_stock",
            attributes_snapshot={"storage_gb": 512},
            source_url=None,
            content_hash=None,
            quality_status="accepted",
        )
    )
    products.add_observation(
        ProductObservation(
            id=uuid.uuid4(),
            organization_id=ORG,
            product_id=COMP_PRODUCT,
            listing_id=LISTING,
            source_id=COMP_SOURCE,
            capture_method="web",
            observed_at=T0,
            collected_at=T0,
            price="799.00",
            currency="USD",
            availability="in_stock",
            attributes_snapshot={"storage_gb": 512},
            source_url=None,
            content_hash=None,
            quality_status="accepted",
        )
    )
    matches_repo = FakeMatchRepository()
    reader = FakeMatchCandidateReader()
    reader.listing_to_product[LISTING] = COMP_PRODUCT
    reader.listing_titles[LISTING] = "Dell XPS 15 9530"
    reader.product_names[CUSTOMER_PRODUCT] = "Dell XPS 15"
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
    reader.competitor_facts[LISTING] = CompetitorListingFacts(
        listing_id=LISTING,
        competitor_product_id=COMP_PRODUCT,
        category_slug="laptops",
        brand="Dell",
        canonical_model="XPS 15 9530",
        sku=None,
        gtin="0196802312345",
        attributes={"storage_gb": 512},
        title="Dell XPS 15 9530",
        source_is_customer_owned=False,
    )
    matches_repo.create(
        MatchSnapshot(
            id=MATCH_ID,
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
    match_service = MatchService(
        matches=matches_repo,
        reader=reader,
        audit=AuditService(RecordingAuditWriter()),
        clock=FakeClock(T0),
    )
    price_service = PriceIntelligenceService(
        products=products,
        sources=sources,
        categories=categories,
        matches=matches_repo,
        reader=reader,
    )
    return match_service, price_service, matches_repo, reader, products


def _client() -> TestClient:
    match_service, price_service, _, _, _ = _world()
    memberships = FakeMembershipRepositoryWithUsers()
    memberships.add(make_membership(organization_id=ORG, user_id=OWNER_ID, role="owner"))
    ctx = TenantContext(organization_id=ORG, user_id=OWNER_ID)
    settings = Settings(
        _env_file=None, environment="test", log_level="WARNING", database_url=None, redis_url=None
    )
    app = create_app(settings, tenant_resolver=_FixedResolver(ctx))
    app.dependency_overrides[get_membership_repository] = lambda: memberships
    app.dependency_overrides[get_match_service] = lambda: match_service
    app.dependency_overrides[get_price_intelligence_service] = lambda: price_service
    return TestClient(app)


class TestReviewQueueAndDecisions:
    def test_queue_shows_pending_with_context(self) -> None:
        client = _client()
        response = client.get("/api/v1/matches/review-queue")
        assert response.status_code == 200
        items = response.json()
        assert len(items) == 1
        assert items[0]["listing_title"] == "Dell XPS 15 9530"
        assert items[0]["product_name"] == "Dell XPS 15"
        assert items[0]["match"]["status"] == "pending"

    def test_confirm_records_the_reviewer(self) -> None:
        client = _client()
        response = client.post(f"/api/v1/matches/{MATCH_ID}/confirm")
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "confirmed"
        assert body["reviewer_id"] == str(OWNER_ID)
        assert body["reviewed_at"] is not None

    def test_viewer_cannot_confirm(self) -> None:
        match_service, price_service, _, _, _ = _world()
        memberships = FakeMembershipRepositoryWithUsers()
        viewer = uuid.uuid4()
        memberships.add(make_membership(organization_id=ORG, user_id=viewer, role="viewer"))
        ctx = TenantContext(organization_id=ORG, user_id=viewer)
        settings = Settings(
            _env_file=None,
            environment="test",
            log_level="WARNING",
            database_url=None,
            redis_url=None,
        )
        app = create_app(settings, tenant_resolver=_FixedResolver(ctx))
        app.dependency_overrides[get_membership_repository] = lambda: memberships
        app.dependency_overrides[get_match_service] = lambda: match_service
        app.dependency_overrides[get_price_intelligence_service] = lambda: price_service
        client = TestClient(app)
        response = client.post(f"/api/v1/matches/{MATCH_ID}/confirm")
        assert response.status_code == 403


class TestProposeAndPriceReads:
    def test_propose_on_demand(self) -> None:
        client = _client()
        # the seeded competitor listing carries a GTIN the customer candidate
        # lacks — the engine scores rules → the queue grows honestly
        response = client.post(f"/api/v1/listings/{LISTING}/propose-match")
        assert response.status_code == 200
        body = response.json()
        assert body["candidates_considered"] == 1
        assert body["listing_id"] == str(LISTING)

    def test_comparable_set_endpoint(self) -> None:
        client = _client()
        # the pending match's prices must NOT be comparable (queue discipline)
        response = client.get(f"/api/v1/products/{CUSTOMER_PRODUCT}/price-intelligence")
        assert response.status_code == 200
        body = response.json()
        assert body["buckets"] == []
        assert body["position"]["comparable"] is False

    def test_history_requires_currency(self) -> None:
        client = _client()
        missing = client.get(f"/api/v1/products/{CUSTOMER_PRODUCT}/price-history")
        assert missing.status_code == 422  # currency is REQUIRED (no mixed series)
        present = client.get(
            f"/api/v1/products/{CUSTOMER_PRODUCT}/price-history", params={"currency": "USD"}
        )
        assert present.status_code == 200
        body = present.json()
        assert body["variant_key"] == "base[capacity=512]"  # the product's own variant
        assert len(body["customer_series"]) == 1

    def test_summary_endpoint(self) -> None:
        client = _client()
        response = client.get("/api/v1/price-intelligence")
        assert response.status_code == 200
        rows = response.json()
        assert len(rows) == 1  # ONLY the customer catalogue product
        assert rows[0]["product_name"] == "Dell XPS 15"
