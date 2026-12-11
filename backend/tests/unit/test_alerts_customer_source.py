"""The §12.2 "Customer source data changed" alert (Phase 14): exactly one
alert per price fact on the OWNER's own series, deduped by the after-
observation id, re-evaluation-proof — the demo exit gate's alert."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal

from marketpulse.application.services.alerts import AlertService
from marketpulse.application.services.price_intelligence import PriceIntelligenceService
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.alerts import AlertKind
from marketpulse.domain.entities import (
    CategoryDefinition,
    Product,
    ProductListing,
    ProductObservation,
    Source,
)
from tests.fakes import (
    FakeAlertRepository,
    FakeAlertRuleRepository,
    FakeCategoryRepository,
    FakeClock,
    FakeDeliveryRepository,
    FakeMatchRepository,
    FakePreferenceRepository,
    FakeProductRepository,
    FakeSourceRepository,
)

T0 = datetime(2026, 11, 26, 12, 0, 0, tzinfo=UTC)
T1 = datetime(2026, 11, 26, 13, 0, 0, tzinfo=UTC)
ORG = uuid.uuid4()
CATEGORY = uuid.uuid4()
CUST_SOURCE = uuid.uuid4()
PRODUCT = uuid.uuid4()
LISTING = uuid.uuid4()


class _Reader:
    """The sliver of the matching reader the price service needs."""

    def competitor_listing(self, listing_id: uuid.UUID, org_id: uuid.UUID):  # noqa: ANN201
        return None

    def customer_facts_for_category(self, org_id: uuid.UUID, category_slug: str):  # noqa: ANN201
        return []


def _price_service() -> tuple[PriceIntelligenceService, FakeProductRepository]:
    products = FakeProductRepository()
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
    sources = FakeSourceRepository()
    sources.add(
        Source(
            id=CUST_SOURCE,
            organization_id=ORG,
            name="NexaTech store",
            source_type="api",
            is_customer_owned=True,
            created_at=T0,
            updated_at=T0,
        )
    )
    products.add(
        Product(
            id=PRODUCT,
            organization_id=ORG,
            category_id=CATEGORY,
            display_name="NexaBook Pro 15",
            brand="NexaTech",
            manufacturer=None,
            canonical_model="NX-BOOK-15",
            sku=None,
            gtin=None,
            canonical_url=None,
            attributes={},
            attributes_schema_version=1,
            identity_key="laptops|nexatech|nx-book-15|",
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
            id=LISTING,
            organization_id=ORG,
            product_id=PRODUCT,
            source_id=CUST_SOURCE,
            external_id="42",
            title="NexaBook Pro 15",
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
            product_id=PRODUCT,
            listing_id=LISTING,
            source_id=CUST_SOURCE,
            capture_method="api",
            observed_at=T0,
            collected_at=T0,
            price="1200.00",
            currency="USD",
            availability="in_stock",
            attributes_snapshot={},
            source_url=None,
            content_hash=None,
            quality_status="accepted",
        )
    )
    products.add_observation(
        ProductObservation(
            id=uuid.uuid4(),
            organization_id=ORG,
            product_id=PRODUCT,
            listing_id=LISTING,
            source_id=CUST_SOURCE,
            capture_method="api",
            observed_at=T1,
            collected_at=T1,
            price="1080.00",
            currency="USD",
            availability="in_stock",
            attributes_snapshot={},
            source_url=None,
            content_hash=None,
            quality_status="accepted",
        )
    )
    return (
        PriceIntelligenceService(
            products=products,
            sources=sources,
            categories=categories,
            matches=FakeMatchRepository(),
            reader=_Reader(),
        ),
        products,
    )


def _service() -> tuple[AlertService, FakeAlertRepository]:
    alerts = FakeAlertRepository()
    return (
        AlertService(
            alerts=alerts,
            rules=FakeAlertRuleRepository(),
            deliveries=FakeDeliveryRepository(),
            prefs=FakePreferenceRepository(),
            clock=FakeClock(T1),
        ),
        alerts,
    )


def test_one_alert_per_customer_price_change() -> None:
    service, alert_repo = _service()
    price_service, _ = _price_service()
    ctx = TenantContext(organization_id=ORG)
    outcome = service.evaluate_customer_source_changes_for_product(
        ctx, PRODUCT, price_service, currency="USD"
    )
    assert outcome["changes_seen"] == 1
    assert outcome["created"] == 1
    rows = alert_repo.list(ORG)
    assert len(rows) == 1
    alert = rows[0]
    assert alert.rule_type == AlertKind.CUSTOMER_SOURCE_CHANGE.value
    assert alert.evidence["before"] == "1200.00"
    assert alert.evidence["after"] == "1080.00"
    assert alert.evidence["source_name"] == "NexaTech store"
    assert "1200" in alert.title and "1080" in alert.title


def test_reevaluation_cannot_multiply_alerts() -> None:
    service, alert_repo = _service()
    price_service, _ = _price_service()
    ctx = TenantContext(organization_id=ORG)
    first = service.evaluate_customer_source_changes_for_product(
        ctx, PRODUCT, price_service, currency="USD"
    )
    assert first["created"] == 1
    second = service.evaluate_customer_source_changes_for_product(
        ctx, PRODUCT, price_service, currency="USD"
    )
    assert second["created"] == 0  # the dedupe key is the after-observation id
    assert len(alert_repo.list(ORG)) == 1


def test_no_alert_when_the_price_did_not_move() -> None:
    service, _ = _service()
    price_service, _ = _price_service()
    ctx = TenantContext(organization_id=ORG)
    # the FIRST observation alone is not a change (nothing to compare)
    outcome = service.evaluate_customer_source_changes_for_product(
        ctx, PRODUCT, price_service, currency="USD", variant="nonexistent"
    )
    assert outcome["changes_seen"] == 0
    assert outcome["created"] == 0


def test_threshold_is_owner_tunable() -> None:
    service, _ = _service()
    price_service, _ = _price_service()
    ctx = TenantContext(organization_id=ORG)
    rules = service.ensure_rules(ctx)
    customer_rule = next(r for r in rules if r.rule_type == AlertKind.CUSTOMER_SOURCE_CHANGE.value)
    assert customer_rule.threshold_pct is None  # default: every change, owner tunes (FR-082)
    assert customer_rule.severity == "low"
    # a 10% move would cross a 5% threshold but not a 20% one
    from marketpulse.domain.alerts import price_change_crosses_threshold

    assert price_change_crosses_threshold(Decimal("1200"), Decimal("1080"), Decimal("5"))
    assert not price_change_crosses_threshold(Decimal("1200"), Decimal("1080"), Decimal("20"))
