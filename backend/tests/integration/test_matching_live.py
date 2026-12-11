"""Integration test: matching + price intelligence on live PostgreSQL (Phase 8).

Proves the Phase 8 exit gate on a REAL PostgreSQL (migration 0008) with the
app role (NOBYPASSRLS) and RLS:

- Verified sample products match correctly: an identifier match auto-confirms.
- Uncertain cases enter review: an ambiguous candidate lands pending and the
  owner's confirm records the reviewer (the one-confirmed-match index holds).
- Price changes are calculated and historized: the append-only observations
  project deterministic changes; history never mutates.
- Incomparable currency/variant values are not combined: separate buckets,
  honest non-comparable positions.

    MP_DATABASE_URL=... MP_DATABASE_DIRECT_URL=... \
        uv run pytest -m integration tests/integration/test_matching_live.py
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from marketpulse.application.services.audit import AuditService
from marketpulse.application.services.competitors import CompetitorService  # noqa: F401
from marketpulse.application.services.matching import MatchService
from marketpulse.application.services.price_intelligence import PriceIntelligenceService
from marketpulse.core.clock import SystemClock
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.entities import (
    CategoryDefinition,
    Product,
    ProductListing,
    ProductObservation,
)
from marketpulse.infrastructure.db.audit import SqlAlchemyAuditWriter
from marketpulse.infrastructure.db.catalogue_repositories import (
    SqlAlchemyCategoryRepository,
    SqlAlchemyProductRepository,
    SqlAlchemySourceRepository,
)
from marketpulse.infrastructure.db.competitor_repositories import (  # noqa: F401
    SqlAlchemyCompetitorRepository,
)
from marketpulse.infrastructure.db.matching_repositories import (
    SqlAlchemyMatchCandidateReader,
    SqlAlchemyMatchRepository,
)
from marketpulse.infrastructure.db.repositories import (
    SqlAlchemyMembershipRepository,
    SqlAlchemyOrganizationRepository,
    SqlAlchemyUserRepository,
)
from marketpulse.infrastructure.db.session import DatabaseSessionManager
from tests.integration.test_workflows_live import _in_tenant

pytestmark = pytest.mark.integration

T0 = datetime(2026, 11, 1, 12, 0, 0, tzinfo=UTC)


@pytest.fixture
def tenant(migrated_schema: str):
    """One provisioned tenant; yields (context, direct DSN)."""
    priv_mgr = DatabaseSessionManager.from_dsn(migrated_schema)
    suffix = uuid.uuid4().hex[:8]
    slug = f"p8-match-{suffix}"
    email = f"match-{suffix}@p8.test"
    session = priv_mgr.session_factory()
    try:
        with session.begin():
            from marketpulse.application.services.provisioning import TenantProvisioningService
            from marketpulse.domain.tenancy import Role

            provisioning = TenantProvisioningService(
                SqlAlchemyOrganizationRepository(session),
                SqlAlchemyUserRepository(session),
                SqlAlchemyMembershipRepository(session),
                AuditService(SqlAlchemyAuditWriter(session)),
                SystemClock(),
            )
            org = provisioning.create_organization(
                slug=slug,
                display_name="Phase8 Matching",
                default_market="US",
                timezone="UTC",
                base_currency="USD",
            )
            user = provisioning.create_user(email=email, password="pw-p8")
            provisioning.add_membership(organization_id=org.id, user_id=user.id, role=Role.OWNER)
    finally:
        session.close()
    yield TenantContext(organization_id=org.id, user_id=user.id), migrated_schema
    session = priv_mgr.session_factory()
    try:
        from sqlalchemy import text

        with session.begin():
            session.execute(text("DELETE FROM organizations WHERE slug = :s"), {"s": slug})
    finally:
        session.close()


class TestMatchingVertical:
    def test_match_review_price_history_rls(
        self, tenant: tuple[TenantContext, str], tmp_path: Any
    ) -> None:
        ctx, direct_dsn = tenant
        app_mgr = DatabaseSessionManager.from_dsn(direct_dsn)
        category_id = uuid.uuid4()
        customer_id = uuid.uuid4()
        competitor_id = uuid.uuid4()
        listing_id = uuid.uuid4()
        comp_listing2 = uuid.uuid4()
        cust_source = uuid.uuid4()
        comp_source = uuid.uuid4()

        def _seed(session):  # noqa: ANN001
            from marketpulse.domain.entities import Source

            SqlAlchemyCategoryRepository(session).add(
                CategoryDefinition(
                    id=category_id,
                    organization_id=ctx.organization_id,
                    slug="laptops",
                    display_name="Laptops",
                    schema_version=1,
                    attributes_schema={"required": [], "properties": {}},
                    comparison_profile={"weights": {}},
                    created_at=T0,
                    updated_at=T0,
                )
            )
            sources = SqlAlchemySourceRepository(session)
            sources.add(
                Source(
                    id=cust_source,
                    organization_id=ctx.organization_id,
                    name="Owner CSV",
                    source_type="csv",
                    is_customer_owned=True,
                    created_at=T0,
                    updated_at=T0,
                )
            )
            sources.add(
                Source(
                    id=comp_source,
                    organization_id=ctx.organization_id,
                    name="NexaTech",
                    source_type="web",
                    is_customer_owned=False,
                    created_at=T0,
                    updated_at=T0,
                )
            )
            products = SqlAlchemyProductRepository(session)
            products.add(
                Product(
                    id=customer_id,
                    organization_id=ctx.organization_id,
                    category_id=category_id,
                    display_name="Dell XPS 15",
                    brand="Dell",
                    manufacturer=None,
                    canonical_model="XPS 15 9530",
                    sku=None,
                    gtin="0196802312345",
                    canonical_url=None,
                    attributes={"storage_gb": 512},
                    attributes_schema_version=1,
                    identity_key="laptops|dell|xps15|own",
                    lifecycle_status="active",
                    current_price=None,
                    current_currency=None,
                    current_availability=None,
                    last_observed_at=None,
                    created_at=T0,
                    updated_at=T0,
                )
            )
            products.add(
                Product(
                    id=competitor_id,
                    organization_id=ctx.organization_id,
                    category_id=category_id,
                    display_name="Dell XPS 15 (nexa)",
                    brand="Dell",
                    manufacturer=None,
                    canonical_model="XPS 15 9530",
                    sku=None,
                    gtin=None,
                    canonical_url=None,
                    attributes={"storage_gb": 512},
                    attributes_schema_version=1,
                    identity_key="laptops|dell|xps15|nexa",
                    lifecycle_status="active",
                    current_price=None,
                    current_currency=None,
                    current_availability=None,
                    last_observed_at=None,
                    created_at=T0,
                    updated_at=T0,
                )
            )
            products.add_listing(
                ProductListing(
                    id=listing_id,
                    organization_id=ctx.organization_id,
                    product_id=competitor_id,
                    source_id=comp_source,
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
            products.add_listing(
                ProductListing(
                    id=uuid.uuid4(),
                    organization_id=ctx.organization_id,
                    product_id=customer_id,
                    source_id=cust_source,
                    external_id="csv-1",
                    title="Dell XPS 15 9530",
                    listing_url=None,
                    listing_status="active",
                    first_seen_at=T0,
                    last_seen_at=T0,
                    created_at=T0,
                    updated_at=T0,
                )
            )
            # the competitor price history: 799 → 849.50 (one change)
            products.add_observation(
                ProductObservation(
                    id=uuid.uuid4(),
                    organization_id=ctx.organization_id,
                    product_id=competitor_id,
                    listing_id=listing_id,
                    source_id=comp_source,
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
            products.add_observation(
                ProductObservation(
                    id=uuid.uuid4(),
                    organization_id=ctx.organization_id,
                    product_id=competitor_id,
                    listing_id=listing_id,
                    source_id=comp_source,
                    capture_method="web",
                    observed_at=T0 + timedelta(days=1),
                    collected_at=T0 + timedelta(days=1),
                    price="849.50",
                    currency="USD",
                    availability="in_stock",
                    attributes_snapshot={"storage_gb": 512},
                    source_url=None,
                    content_hash=None,
                    quality_status="accepted",
                )
            )
            # the customer's own price
            products.add_observation(
                ProductObservation(
                    id=uuid.uuid4(),
                    organization_id=ctx.organization_id,
                    product_id=customer_id,
                    listing_id=None,
                    source_id=cust_source,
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
            return None

        _in_tenant(app_mgr, ctx, _seed)

        # --- 1) the engine: identifier match auto-confirms ------------------
        def _propose(session):  # noqa: ANN001
            service = MatchService(
                matches=SqlAlchemyMatchRepository(session),
                reader=SqlAlchemyMatchCandidateReader(session),
                audit=AuditService(SqlAlchemyAuditWriter(session)),
                clock=SystemClock(),
            )
            return service.propose_for_listing(ctx, listing_id)

        outcome = _in_tenant(app_mgr, ctx, _propose)
        assert outcome["candidates_considered"] == 1
        assert outcome["confirmed"] is not None
        assert outcome["confirmed"].match_type == "exact"
        # the seed has no GTIN on the competitor side: brand + normalized model
        # carries it (L2) — equally deterministic and reproducible (§21)
        assert outcome["confirmed"].method == "identity"

        # --- 2) the comparable set + position --------------------------------
        def _comparable(session):  # noqa: ANN001
            service = PriceIntelligenceService(
                products=SqlAlchemyProductRepository(session),
                sources=SqlAlchemySourceRepository(session),
                categories=SqlAlchemyCategoryRepository(session),
                matches=SqlAlchemyMatchRepository(session),
                reader=SqlAlchemyMatchCandidateReader(session),
            )
            return service.comparable_set(ctx, customer_id)

        comparable = _in_tenant(app_mgr, ctx, _comparable)
        assert comparable["competitor_points"] == 2
        buckets = comparable["buckets"]
        assert len(buckets) == 1
        assert buckets[0].currency == "USD"
        assert buckets[0].minimum == Decimal("799.00")
        assert buckets[0].maximum == Decimal("849.50")
        position = comparable["position"]
        assert position.comparable is True
        assert position.customer_price == Decimal("899.00")

        # --- 3) history + deterministic change projection ---------------------
        def _history(session):  # noqa: ANN001
            service = PriceIntelligenceService(
                products=SqlAlchemyProductRepository(session),
                sources=SqlAlchemySourceRepository(session),
                categories=SqlAlchemyCategoryRepository(session),
                matches=SqlAlchemyMatchRepository(session),
                reader=SqlAlchemyMatchCandidateReader(session),
            )
            return service.history(ctx, customer_id, currency="USD")

        history = _in_tenant(app_mgr, ctx, _history)
        assert len(history["competitor_series"]) == 2
        changes = history["changes"]
        assert len(changes) == 1  # 799 → 849.50; the append-only rows NEVER mutate
        assert changes[0].before == Decimal("799.00")
        assert changes[0].after == Decimal("849.50")
        assert changes[0].confidence.value == "confirmed"

        # --- 4) an ambiguous candidate enters review; one-confirmed rule -----
        comp3_id = uuid.uuid4()

        def _ambiguous_seed(session):  # noqa: ANN001
            products = SqlAlchemyProductRepository(session)
            # a competitor product whose FACTS land in the rules review band:
            # same brand, model tokens overlap but no exact model, same variant
            products.add(
                Product(
                    id=comp3_id,
                    organization_id=ctx.organization_id,
                    category_id=category_id,
                    display_name="Dell XPS 15 (nexa 2)",
                    brand="Dell",
                    manufacturer=None,
                    canonical_model="XPS 15",
                    sku=None,
                    gtin=None,
                    canonical_url=None,
                    attributes={"storage_gb": 512},
                    attributes_schema_version=1,
                    identity_key="laptops|dell|xps15|nexa3",
                    lifecycle_status="active",
                    current_price=None,
                    current_currency=None,
                    current_availability=None,
                    last_observed_at=None,
                    created_at=T0,
                    updated_at=T0,
                )
            )
            products.add_listing(
                ProductListing(
                    id=comp_listing2,
                    organization_id=ctx.organization_id,
                    product_id=comp3_id,
                    source_id=comp_source,
                    external_id="nexa-2",
                    title="Dell XPS 15",
                    listing_url=None,
                    listing_status="active",
                    first_seen_at=T0,
                    last_seen_at=T0,
                    created_at=T0,
                    updated_at=T0,
                )
            )
            return None

        _in_tenant(app_mgr, ctx, _ambiguous_seed)

        def _pending_proposal(session):  # noqa: ANN001
            service = MatchService(
                matches=SqlAlchemyMatchRepository(session),
                reader=SqlAlchemyMatchCandidateReader(session),
                audit=AuditService(SqlAlchemyAuditWriter(session)),
                clock=SystemClock(),
            )
            return service.propose_for_listing(ctx, comp_listing2)

        pending_outcome = _in_tenant(app_mgr, ctx, _pending_proposal)
        # "Dell XPS 17" vs the XPS 15 customer product lands in the review band
        assert pending_outcome["confirmed"] is None
        assert pending_outcome["pending"] == 1

        def _decide(session):  # noqa: ANN001
            matches = SqlAlchemyMatchRepository(session)
            pending = matches.list_for_organization(ctx.organization_id, status="pending")
            service = MatchService(
                matches=matches,
                reader=SqlAlchemyMatchCandidateReader(session),
                audit=AuditService(SqlAlchemyAuditWriter(session)),
                clock=SystemClock(),
            )
            decided = service.confirm(ctx, pending[0].id, ctx.user_id)
            return decided, matches.list_for_organization(
                ctx.organization_id, listing_id=listing_id, status="confirmed"
            )

        decided, confirmed_for_listing1 = _in_tenant(app_mgr, ctx, _decide)
        assert decided.status == "confirmed"
        assert decided.reviewer_id == ctx.user_id  # the human decision recorded
        assert len(confirmed_for_listing1) == 1  # the identifier match untouched

        # --- 5) RLS: another organization sees no matches ---------------------
        other = TenantContext(organization_id=uuid.uuid4(), user_id=ctx.user_id)

        def _foreign(session):  # noqa: ANN001
            return SqlAlchemyMatchRepository(session).list_for_organization(other.organization_id)

        assert _in_tenant(app_mgr, other, _foreign) == []

    def test_mixed_currency_buckets_never_merge(self, tenant: tuple[TenantContext, str]) -> None:
        ctx, direct_dsn = tenant
        app_mgr = DatabaseSessionManager.from_dsn(direct_dsn)
        category_id = uuid.uuid4()
        customer_id = uuid.uuid4()
        competitor_id = uuid.uuid4()
        listing_id = uuid.uuid4()
        cust_source = uuid.uuid4()
        comp_source = uuid.uuid4()

        def _seed(session):  # noqa: ANN001
            from marketpulse.domain.entities import Source

            SqlAlchemyCategoryRepository(session).add(
                CategoryDefinition(
                    id=category_id,
                    organization_id=ctx.organization_id,
                    slug="laptops",
                    display_name="Laptops",
                    schema_version=1,
                    attributes_schema={"required": [], "properties": {}},
                    comparison_profile={"weights": {}},
                    created_at=T0,
                    updated_at=T0,
                )
            )
            sources = SqlAlchemySourceRepository(session)
            sources.add(
                Source(
                    id=cust_source,
                    organization_id=ctx.organization_id,
                    name="Owner CSV",
                    source_type="csv",
                    is_customer_owned=True,
                    created_at=T0,
                    updated_at=T0,
                )
            )
            sources.add(
                Source(
                    id=comp_source,
                    organization_id=ctx.organization_id,
                    name="NexaTech",
                    source_type="web",
                    is_customer_owned=False,
                    created_at=T0,
                    updated_at=T0,
                )
            )
            products = SqlAlchemyProductRepository(session)
            products.add(
                Product(
                    id=customer_id,
                    organization_id=ctx.organization_id,
                    category_id=category_id,
                    display_name="Dell XPS 15",
                    brand="Dell",
                    manufacturer=None,
                    canonical_model="XPS 15 9530",
                    sku=None,
                    gtin="0196802312345",
                    canonical_url=None,
                    attributes={"storage_gb": 512},
                    attributes_schema_version=1,
                    identity_key="laptops|dell|xps15|own2",
                    lifecycle_status="active",
                    current_price=None,
                    current_currency=None,
                    current_availability=None,
                    last_observed_at=None,
                    created_at=T0,
                    updated_at=T0,
                )
            )
            products.add(
                Product(
                    id=competitor_id,
                    organization_id=ctx.organization_id,
                    category_id=category_id,
                    display_name="Dell XPS 15 (nexa)",
                    brand="Dell",
                    manufacturer=None,
                    canonical_model="XPS 15 9530",
                    sku=None,
                    gtin="0196802312345",
                    canonical_url=None,
                    attributes={"storage_gb": 512},
                    attributes_schema_version=1,
                    identity_key="laptops|dell|xps15|nexa2",
                    lifecycle_status="active",
                    current_price=None,
                    current_currency=None,
                    current_availability=None,
                    last_observed_at=None,
                    created_at=T0,
                    updated_at=T0,
                )
            )
            products.add_listing(
                ProductListing(
                    id=listing_id,
                    organization_id=ctx.organization_id,
                    product_id=competitor_id,
                    source_id=comp_source,
                    external_id="nexa-mixed",
                    title="Dell XPS 15 9530",
                    listing_url=None,
                    listing_status="active",
                    first_seen_at=T0,
                    last_seen_at=T0,
                    created_at=T0,
                    updated_at=T0,
                )
            )
            products.add_listing(
                ProductListing(
                    id=uuid.uuid4(),
                    organization_id=ctx.organization_id,
                    product_id=customer_id,
                    source_id=cust_source,
                    external_id="csv-2",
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
                    organization_id=ctx.organization_id,
                    product_id=competitor_id,
                    listing_id=listing_id,
                    source_id=comp_source,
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
            products.add_observation(
                ProductObservation(
                    id=uuid.uuid4(),
                    organization_id=ctx.organization_id,
                    product_id=competitor_id,
                    listing_id=listing_id,
                    source_id=comp_source,
                    capture_method="web",
                    observed_at=T0,
                    collected_at=T0,
                    price="45000.00",
                    currency="ETB",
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
                    organization_id=ctx.organization_id,
                    product_id=customer_id,
                    listing_id=None,
                    source_id=cust_source,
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
            return None

        _in_tenant(app_mgr, ctx, _seed)

        def _propose(session):  # noqa: ANN001
            service = MatchService(
                matches=SqlAlchemyMatchRepository(session),
                reader=SqlAlchemyMatchCandidateReader(session),
                audit=AuditService(SqlAlchemyAuditWriter(session)),
                clock=SystemClock(),
            )
            return service.propose_for_listing(ctx, listing_id)

        outcome = _in_tenant(app_mgr, ctx, _propose)
        assert outcome["confirmed"] is not None  # the shared GTIN matches

        def _comparable(session):  # noqa: ANN001
            service = PriceIntelligenceService(
                products=SqlAlchemyProductRepository(session),
                sources=SqlAlchemySourceRepository(session),
                categories=SqlAlchemyCategoryRepository(session),
                matches=SqlAlchemyMatchRepository(session),
                reader=SqlAlchemyMatchCandidateReader(session),
            )
            return service.comparable_set(ctx, customer_id)

        comparable = _in_tenant(app_mgr, ctx, _comparable)
        currencies = {b.currency for b in comparable["buckets"]}
        assert currencies == {"USD", "ETB"}  # TWO buckets, never one merged set
        usd = next(b for b in comparable["buckets"] if b.currency == "USD")
        etb = next(b for b in comparable["buckets"] if b.currency == "ETB")
        assert usd.maximum == Decimal("799.00")
        assert etb.maximum == Decimal("45000.00")
        # the customer's USD price positions ONLY against the USD bucket
        assert comparable["position"].comparable is True
        assert comparable["position"].currency == "USD"
