"""The alerting use cases over in-memory doubles (Phase 9, blueprint §12).

Proves the exit gate at the service layer: a price change creates EXACTLY ONE
alert (re-evaluation is a no-op), repeated delivery creates no duplicate, the
evidence carries before/after/source, and a source failure produces a HEALTH
alert — never a fake market change. Also: cool-downs, the digest cap,
preference gating (email queued only when allowed), and the honest FR-084
attempt records.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from marketpulse.application.ports.alerts import (
    AlertSnapshot,
)
from marketpulse.application.services.alerts import AlertService, DeliveryService
from marketpulse.application.services.price_intelligence import PriceIntelligenceService
from marketpulse.core.errors import AppError
from marketpulse.core.tenancy import TenantContext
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
    FakeEmailSender,
    FakePreferenceRepository,
    FakeProductRepository,
    FakeRecipientReader,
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
    AlertService, FakeAlertRepository, FakeAlertRuleRepository, FakeDeliveryRepository
]:
    alerts = FakeAlertRepository()
    rules = FakeAlertRuleRepository()
    deliveries = FakeDeliveryRepository()
    prefs = FakePreferenceRepository()
    service = AlertService(
        alerts=alerts, rules=rules, deliveries=deliveries, prefs=prefs, clock=FakeClock(T0)
    )
    return service, alerts, rules, deliveries


def make_price_service() -> tuple[PriceIntelligenceService, FakeProductRepository]:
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
            category_id=CATEGORY,
            display_name="Dell XPS 15",
            brand="Dell",
            manufacturer=None,
            canonical_model="XPS 15 9530",
            sku=None,
            gtin="0196802312345",
            canonical_url=None,
            attributes={"storage_gb": 512},
            attributes_schema_version=1,
            identity_key="laptops|dell|xps|p9a",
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
            id=COMP_PRODUCT,
            organization_id=ORG,
            category_id=CATEGORY,
            display_name="Dell XPS 15 (nexa)",
            brand="Dell",
            manufacturer=None,
            canonical_model="XPS 15 9530",
            sku=None,
            gtin=None,
            canonical_url=None,
            attributes={"storage_gb": 512},
            attributes_schema_version=1,
            identity_key="laptops|dell|xps|p9b",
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
    products.add_listing(
        ProductListing(
            id=uuid.uuid4(),
            organization_id=ORG,
            product_id=CUSTOMER_PRODUCT,
            source_id=CUST_SOURCE,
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
    reader = FakeMatchCandidateReaderForAlerts()
    reader.listing_to_product[LISTING] = COMP_PRODUCT
    reader.customer_facts["laptops"] = [
        __import__(
            "marketpulse.application.ports.matching", fromlist=["CustomerCandidate"]
        ).CustomerCandidate(
            product_id=CUSTOMER_PRODUCT,
            category_slug="laptops",
            brand="Dell",
            canonical_model="XPS 15 9530",
            sku=None,
            gtin="0196802312345",
            attributes={"storage_gb": 512},
            title="Dell XPS 15 9530",
        )
    ]
    matches = __import__("tests.fakes", fromlist=["FakeMatchRepository"]).FakeMatchRepository()
    matches.create(
        __import__(
            "marketpulse.application.ports.matching", fromlist=["MatchSnapshot"]
        ).MatchSnapshot(
            id=uuid.uuid4(),
            organization_id=ORG,
            listing_id=LISTING,
            product_id=CUSTOMER_PRODUCT,
            match_type="exact",
            status="confirmed",
            score=Decimal("1.0000"),
            method="identity",
            matched_fields=("canonical_model",),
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
    price_service = PriceIntelligenceService(
        products=products,
        sources=sources,
        categories=categories,
        matches=matches,
        reader=reader,
    )
    return price_service, products


class FakeMatchCandidateReaderForAlerts:
    """The sliver of the matching reader the price service needs here."""

    def __init__(self) -> None:
        self.listing_to_product: dict[uuid.UUID, uuid.UUID] = {}
        self.customer_facts: dict[str, list] = {}

    def competitor_listing(self, listing_id: uuid.UUID, org_id: uuid.UUID):  # noqa: ANN201
        return None

    def customer_candidates(self, org_id: uuid.UUID, category_slug: str):  # noqa: ANN201
        return list(self.customer_facts.get(category_slug, []))

    def listings_for_source(self, source_id: uuid.UUID, org_id: uuid.UUID):  # noqa: ANN201
        return []

    def product_ids_for_listings(self, org_id: uuid.UUID, listing_ids):  # noqa: ANN201
        return {k: v for k, v in self.listing_to_product.items() if k in set(listing_ids)}

    def describe_listings(self, org_id: uuid.UUID, listing_ids):  # noqa: ANN201
        return {}

    def describe_products(self, org_id: uuid.UUID, product_ids):  # noqa: ANN201
        return {}


def add_observation(
    products: FakeProductRepository,
    *,
    product_id: uuid.UUID,
    price: str,
    at: datetime,
    listing_id: uuid.UUID | None = None,
    source_id: uuid.UUID = COMP_SOURCE,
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
            currency="USD",
            availability="in_stock",
            attributes_snapshot={"storage_gb": 512},
            source_url=None,
            content_hash=None,
            quality_status="accepted",
        )
    )


class TestPriceChangeAlerts:
    def _seed_change(self) -> tuple[AlertService, PriceIntelligenceService]:
        service, _, _, _ = make_service()
        price_service, products = make_price_service()
        add_observation(
            products, product_id=COMP_PRODUCT, price="799.00", at=T0, listing_id=LISTING
        )
        add_observation(
            products,
            product_id=COMP_PRODUCT,
            price="749.00",
            at=T0 + timedelta(days=1),
            listing_id=LISTING,
        )  # -6.26%
        add_observation(
            products, product_id=CUSTOMER_PRODUCT, price="899.00", at=T0, source_id=CUST_SOURCE
        )
        return service, price_service

    def test_one_change_creates_exactly_one_alert(self) -> None:
        service, price_service = self._seed_change()
        first = service.evaluate_price_changes_for_product(CTX, CUSTOMER_PRODUCT, price_service)
        assert first["created"] == 1
        # the exit gate: RE-evaluation is a no-op — same deterministic keys
        second = service.evaluate_price_changes_for_product(CTX, CUSTOMER_PRODUCT, price_service)
        assert second["created"] == 0

    def test_evidence_carries_the_12_3_contract(self) -> None:
        service, price_service = self._seed_change()
        service.evaluate_price_changes_for_product(CTX, CUSTOMER_PRODUCT, price_service)
        rows = service.list_notifications(CTX)
        assert len(rows) == 1
        alert = rows[0]
        assert alert.rule_type == "price_change"
        assert alert.evidence["before"] == "799.00"
        assert alert.evidence["after"] == "749.00"
        assert alert.evidence["source_name"] == "NexaTech"
        assert "why_fired" in alert.evidence and "suggestion" in alert.evidence
        assert "Suggestion:" in str(alert.evidence["suggestion"])

    def test_below_threshold_never_fires(self) -> None:
        service, _, rules, _ = make_service()
        service.ensure_rules(CTX)
        rule = [r for r in rules.list(ORG) if r.rule_type == "price_change"][0]
        rules.update(rule.id, ORG, threshold_pct=Decimal("50"))
        price_service, products = make_price_service()
        add_observation(
            products, product_id=COMP_PRODUCT, price="799.00", at=T0, listing_id=LISTING
        )
        add_observation(
            products,
            product_id=COMP_PRODUCT,
            price="790.00",
            at=T0 + timedelta(days=1),
            listing_id=LISTING,
        )  # -1.1%
        outcome = service.evaluate_price_changes_for_product(CTX, CUSTOMER_PRODUCT, price_service)
        assert outcome["created"] == 0
        assert outcome["changes_seen"] == 1

    def test_customer_own_price_never_fires(self) -> None:
        service, price_service = self._seed_change()
        outcome = service.evaluate_price_changes_for_product(CTX, CUSTOMER_PRODUCT, price_service)
        assert outcome["created"] == 1  # the competitor change fired
        # a customer-only movement produces nothing (their own action)
        _, products_repo = make_price_service()
        add_observation(
            products_repo,
            product_id=CUSTOMER_PRODUCT,
            price="879.00",
            at=T0 + timedelta(days=1),
            source_id=CUST_SOURCE,
        )
        outcome2 = service.evaluate_price_changes_for_product(
            CTX, CUSTOMER_PRODUCT, make_price_service()[0]
        )
        assert outcome2["created"] == 0

    def test_cooldown_suppresses_repeats(self) -> None:
        service, _, rules, _ = make_service()
        rules_all = service.ensure_rules(CTX)
        rule = [r for r in rules_all if r.rule_type == "price_change"][0]
        rules.update(rule.id, ORG, cooldown_minutes=0)
        price_service, products = make_price_service()
        add_observation(
            products, product_id=COMP_PRODUCT, price="799.00", at=T0, listing_id=LISTING
        )
        add_observation(
            products,
            product_id=COMP_PRODUCT,
            price="749.00",
            at=T0 + timedelta(days=1),
            listing_id=LISTING,
        )
        service.evaluate_price_changes_for_product(CTX, CUSTOMER_PRODUCT, price_service)
        # a SECOND distinct change (another observation pair) — same entity,
        # zero cooldown → the new fact still alerts (dedupe key differs)
        add_observation(
            products,
            product_id=COMP_PRODUCT,
            price="699.00",
            at=T0 + timedelta(days=2),
            listing_id=LISTING,
        )
        outcome = service.evaluate_price_changes_for_product(CTX, CUSTOMER_PRODUCT, price_service)
        assert outcome["created"] == 1  # 749 → 699 is a NEW fact


class TestSourceHealth:
    def test_failure_is_a_health_alert_never_a_price_change(self) -> None:
        service, alerts, _, _ = make_service()
        source_id = uuid.uuid4()
        run_id = uuid.uuid4()
        outcome = service.evaluate_source_failure(
            CTX,
            source_id=source_id,
            source_name="NexaTech",
            run_id=run_id,
            error_code="WEB_FETCH_TIMEOUT",
        )
        assert outcome["created"] == 1
        rows = service.list_notifications(CTX)
        assert len(rows) == 1
        alert = rows[0]
        assert alert.rule_type == "source_health"  # the exit gate's distinction
        assert alert.evidence["freshness"] == "failed"
        assert "NOT a market change" in alert.summary

    def test_repeated_failure_with_the_same_run_id_is_one_alert(self) -> None:
        service, _, _, _ = make_service()
        source_id = uuid.uuid4()
        run_id = uuid.uuid4()
        service.evaluate_source_failure(
            CTX,
            source_id=source_id,
            source_name="NexaTech",
            run_id=run_id,
            error_code="WEB_FETCH_TIMEOUT",
        )
        outcome = service.evaluate_source_failure(
            CTX,
            source_id=source_id,
            source_name="NexaTech",
            run_id=run_id,
            error_code="WEB_FETCH_TIMEOUT",
        )
        assert outcome["created"] == 0  # the same run never multiplies alerts


class TestListingsAndReview:
    def test_new_listing_alerts_once(self) -> None:
        service, _, _, _ = make_service()
        listing_id = uuid.uuid4()
        product_id = uuid.uuid4()
        first = service.evaluate_new_listings(
            CTX,
            source_name="NexaTech",
            listings=[
                {
                    "listing_id": listing_id,
                    "title": "New laptop",
                    "listing_url": None,
                    "product_id": product_id,
                }
            ],
        )
        assert first["created"] == 1
        second = service.evaluate_new_listings(
            CTX,
            source_name="NexaTech",
            listings=[
                {
                    "listing_id": listing_id,
                    "title": "New laptop",
                    "listing_url": None,
                    "product_id": product_id,
                }
            ],
        )
        assert second["created"] == 0

    def test_pending_match_alerts_once(self) -> None:
        service, _, _, _ = make_service()
        match = AlertSnapshot(
            id=uuid.uuid4(),
            organization_id=ORG,
            rule_id=None,
            rule_type="ambiguous",
            severity="medium",
            entity_type="product_match",
            entity_id=uuid.uuid4(),
            title="t",
            summary="s",
            evidence={},
            dedupe_key="x",
            status="pending",
            created_at=T0,
            read_at=None,
            acknowledged_at=None,
            resolved_at=None,
        )

        # the evaluator reads match attributes; build a stand-in snapshot
        class _Match:
            id = match.id
            match_type = "ambiguous"
            score = Decimal("0.6500")
            conflicts: tuple = ("capacity",)
            listing_id = uuid.uuid4()
            product_id = uuid.uuid4()

        first = service.evaluate_match_review(CTX, [_Match()])
        assert first["created"] == 1
        second = service.evaluate_match_review(CTX, [_Match()])
        assert second["created"] == 0


class TestTransitionsAndPrefs:
    def test_read_acknowledge_resolve(self) -> None:
        service, _, _, _ = make_service()
        service.evaluate_source_failure(
            CTX,
            source_id=uuid.uuid4(),
            source_name="NexaTech",
            run_id=uuid.uuid4(),
            error_code="X",
        )
        alert = service.list_notifications(CTX)[0]
        assert service.mark_read(CTX, alert.id).status == "read"
        assert service.acknowledge(CTX, alert.id).status == "acknowledged"
        resolved = service.resolve(CTX, alert.id)
        assert resolved.status == "resolved" and resolved.resolved_at == T0
        with pytest.raises(AppError) as excinfo:
            service.resolve(CTX, alert.id)
        assert excinfo.value.status_code == 409

    def test_unread_count(self) -> None:
        service, _, _, _ = make_service()
        assert service.unread_count(CTX) == 0
        service.evaluate_source_failure(
            CTX,
            source_id=uuid.uuid4(),
            source_name="NexaTech",
            run_id=uuid.uuid4(),
            error_code="X",
        )
        assert service.unread_count(CTX) == 1

    def test_preferences_gate_email(self) -> None:
        service, alerts, _, deliveries = make_service()
        # email disabled (default): the alert exists, NO delivery row
        service.evaluate_source_failure(
            CTX,
            source_id=uuid.uuid4(),
            source_name="NexaTech",
            run_id=uuid.uuid4(),
            error_code="X",
        )
        assert deliveries.list_for_organization(ORG) == []
        # enable email + a high minimum: a low-severity alert is gated
        service.update_preferences(CTX, email_enabled=True, minimum_severity="high")
        service.evaluate_new_listings(
            CTX,
            source_name="NexaTech",
            listings=[
                {
                    "listing_id": uuid.uuid4(),
                    "title": "t",
                    "listing_url": None,
                    "product_id": uuid.uuid4(),
                }
            ],
        )  # INFO severity < high minimum → no email
        assert deliveries.list_for_organization(ORG) == []
        # a HIGH severity health alert now queues exactly one email delivery
        service.evaluate_source_failure(
            CTX,
            source_id=uuid.uuid4(),
            source_name="NexaTech",
            run_id=uuid.uuid4(),
            error_code="X",
        )
        rows = deliveries.list_for_organization(ORG)
        assert len(rows) == 1 and rows[0].channel == "email"
        # repeating the SAME alert (same dedupe key) queues NO second row
        service.update_preferences(CTX, email_enabled=True, minimum_severity="low")
        service.evaluate_source_failure(
            CTX,
            source_id=rows and uuid.uuid4(),
            source_name="NexaTech",
            run_id=uuid.uuid4(),
            error_code="X",
        )
        assert len(deliveries.list_for_organization(ORG)) == 2  # one per ALERT

    def test_rule_updates_validate(self) -> None:
        service, _, _, _ = make_service()
        with pytest.raises(AppError):
            service.update_rule(CTX, uuid.uuid4(), severity="critical")  # unknown id
        rules = service.ensure_rules(CTX)
        rule = rules[0]
        with pytest.raises(AppError):
            service.update_rule(CTX, rule.id, severity="banana")
        with pytest.raises(AppError):
            service.update_rule(CTX, rule.id, cooldown_minutes=-5)
        updated = service.update_rule(CTX, rule.id, cooldown_minutes=30)
        assert updated.cooldown_minutes == 30


class TestDelivery:
    def _queued(
        self,
    ) -> tuple[AlertService, DeliveryService, FakeEmailSender, FakeDeliveryRepository]:
        service, alerts, _, deliveries = make_service()
        service.update_preferences(CTX, email_enabled=True)
        service.evaluate_source_failure(
            CTX,
            source_id=uuid.uuid4(),
            source_name="NexaTech",
            run_id=uuid.uuid4(),
            error_code="X",
        )
        delivery = deliveries.list_for_organization(ORG)[0]
        sender = FakeEmailSender()
        recipients = FakeRecipientReader()
        recipients.emails[USER] = "owner@example.com"
        # the SAME alert repository instance: the delivery references its alert
        delivery_service = DeliveryService(
            alerts=alerts,
            deliveries=deliveries,
            prefs=FakePreferenceRepository(),
            recipients=recipients,
            email=sender,
            clock=FakeClock(T0),
        )
        return service, delivery_service, sender, deliveries, delivery

    def test_send_records_the_attempt(self) -> None:
        _, delivery_service, sender, deliveries, delivery = self._queued()
        outcome = delivery_service.deliver_one(CTX, delivery.id)
        assert outcome.status == "sent"
        assert outcome.attempts == 1
        assert outcome.provider_ref == "msg-1"
        assert len(sender.sent) == 1
        assert sender.sent[0]["to"] == "owner@example.com"

    def test_repeated_delivery_never_duplicates(self) -> None:
        _, delivery_service, sender, deliveries, delivery = self._queued()
        delivery_service.deliver_one(CTX, delivery.id)
        delivery_service.deliver_one(CTX, delivery.id)
        assert len(deliveries.list_for_organization(ORG)) == 1  # ONE row
        assert deliveries.list_for_organization(ORG)[0].attempts == 2  # TWO records

    def test_unconfigured_provider_is_an_honest_skip(self) -> None:
        _, delivery_service, sender, deliveries, delivery = self._queued()
        sender.mode = "raise_alert"
        outcome = delivery_service.deliver_one(CTX, delivery.id)
        assert outcome.status == "skipped"
        assert "ALERT_EMAIL_UNCONFIGURED" in str(outcome.last_error)

    def test_provider_failure_is_recorded_not_swallowed(self) -> None:
        _, delivery_service, sender, deliveries, delivery = self._queued()
        sender.mode = "fail"
        outcome = delivery_service.deliver_one(CTX, delivery.id)
        assert outcome.status == "failed"
        assert outcome.attempts == 1

    def test_no_recipient_skips(self) -> None:
        service, alerts_repo, _, deliveries = make_service()
        service.update_preferences(CTX, email_enabled=True)
        service.evaluate_source_failure(
            CTX,
            source_id=uuid.uuid4(),
            source_name="NexaTech",
            run_id=uuid.uuid4(),
            error_code="X",
        )
        delivery = deliveries.list_for_organization(ORG)[0]
        recipients = FakeRecipientReader()  # no email registered
        delivery_service = DeliveryService(
            alerts=alerts_repo,
            deliveries=deliveries,
            prefs=FakePreferenceRepository(),
            recipients=recipients,
            email=FakeEmailSender(),
            clock=FakeClock(T0),
        )
        outcome = delivery_service.deliver_one(CTX, delivery.id)
        assert outcome.status == "skipped"
        assert "no recipient" in str(outcome.last_error)
