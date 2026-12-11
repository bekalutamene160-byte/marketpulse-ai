"""The authorized-API reconciliation service over fakes (Phase 14, §8.8):
fetch-verify-persist through the CENTRAL import path, evidence pairing,
collection-run reporting, health, demo stamping, and failure classification."""

from __future__ import annotations

import json
import uuid
from dataclasses import replace
from datetime import UTC, datetime

import pytest
from cryptography.fernet import Fernet

from marketpulse.application.ports.web_collection import SourceSnapshot
from marketpulse.application.services.api_collection import ApiReconciliationService
from marketpulse.application.services.audit import AuditService
from marketpulse.application.services.fixtures import FixtureImportService
from marketpulse.core.crypto import CredentialCrypto
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.workflows import PermanentWorkflowError, TransientWorkflowError
from tests.fakes import (
    FakeCategoryRepository,
    FakeClock,
    FakeCollectionRunRepository,
    FakeEvidenceRepository,
    FakeEvidenceStorage,
    FakeProductRepository,
    FakeSourceRepository,
    FakeWebSourceRepository,
    RecordingAuditWriter,
    make_category,
    make_source,
)

NOW = datetime(2026, 11, 26, 12, 0, 0, tzinfo=UTC)
ORG = uuid.uuid4()
SOURCE_ID = uuid.uuid4()
KEY = Fernet.generate_key().decode()
CONSUMER_KEY = "ck_demo"
CONSUMER_SECRET = "cs_demo"

PRODUCT_ONE = {
    "id": 42,
    "name": "NexaBook Pro 15",
    "sku": "NX-BOOK-15",
    "price": "1200.00",
    "stock_status": "instock",
    "permalink": "http://store.test/p/1",
    "attributes": [{"name": "Brand", "options": ["NexaTech"]}],
    "meta_data": [
        {"key": "is_demo_data", "value": "true"},
        {"key": "currency", "value": "USD"},
    ],
}
PRODUCT_TWO = {
    "id": 43,
    "name": "NexaPhone X",
    "sku": "NX-PHONE-X",
    "price": "799.00",
    "stock_status": "outofstock",
    "permalink": "http://store.test/p/2",
    "attributes": [{"name": "Brand", "options": ["NexaTech"]}],  # identity (FR-020)
    "meta_data": [
        {"key": "is_demo_data", "value": "true"},
        {"key": "currency", "value": "USD"},
    ],
}


class _FakeApiSnapshot(SourceSnapshot):
    pass


def api_snapshot(status: str = "approved") -> SourceSnapshot:
    return SourceSnapshot(
        id=SOURCE_ID,
        organization_id=ORG,
        name="NexaTech store",
        source_type="api",
        is_customer_owned=True,
        status=status,
        source_url="http://127.0.0.1:8001",
        capability_report={"connector": "woocommerce"},
        last_inspected_at=NOW,
        last_sync_at=None,
        last_sync_ok_at=None,
        last_sync_error_code=None,
        last_sync_error_message=None,
        sync_failure_streak=0,
        sync_cadence_seconds=None,
        next_sync_at=None,
        sync_category_slug="laptops",
        created_at=NOW,
        updated_at=NOW,
    )


class FakeClient:
    def __init__(
        self,
        *,
        products: dict[str, dict] | None = None,
        catalogue: list[dict] | None = None,
    ) -> None:
        self._products = products or {}
        self._catalogue = catalogue or []
        self.fetched: list[str] = []

    def get_product(self, *, base_url, consumer_key, consumer_secret, product_id):  # noqa: ANN001
        self.fetched.append(str(product_id))
        assert consumer_key == CONSUMER_KEY and consumer_secret == CONSUMER_SECRET
        product = self._products.get(str(product_id))
        if product is None:
            from marketpulse.infrastructure.connectors.woocommerce_client import ApiSourceError

            raise ApiSourceError("no such product", error_code="API_PRODUCT_NOT_FOUND")
        outcome = type(
            "O",
            (),
            {
                "url": base_url,
                "status": 200,
                "body": json.dumps(product).encode(),
                "content_type": "application/json",
            },
        )()
        return outcome, product

    def list_products(self, *, base_url, consumer_key, consumer_secret, page=1, per_page=50):  # noqa: ANN001
        self.fetched.append(f"page:{page}")
        # a real store paginates: page 1 carries the catalogue, later pages are
        # empty — that is what stops the bounded walk.
        products = self._catalogue if page == 1 else []
        outcome = type(
            "O",
            (),
            {
                "url": base_url,
                "status": 200,
                "body": json.dumps(products).encode(),
                "content_type": "application/json",
            },
        )()
        return outcome, products


def make_service(
    client: FakeClient, *, shared_products: FakeProductRepository | None = None
) -> tuple[
    ApiReconciliationService,
    FakeWebSourceRepository,
    FakeCollectionRunRepository,
    FakeProductRepository,
    RecordingAuditWriter,
]:
    web_sources = FakeWebSourceRepository([api_snapshot()])
    categories = FakeCategoryRepository()
    categories.add(make_category(slug="laptops", organization_id=ORG))
    runs = FakeCollectionRunRepository()
    evidence = FakeEvidenceRepository()
    storage = FakeEvidenceStorage()
    sources = FakeSourceRepository()
    source = make_source(name="NexaTech store", organization_id=ORG, source_type="api")
    source = replace(source, id=SOURCE_ID)
    sources.add(source)
    products = shared_products or FakeProductRepository()
    fixtures = FixtureImportService(categories, sources, products)
    service = ApiReconciliationService(
        web_sources=web_sources,
        categories=categories,
        runs=runs,
        evidence=evidence,
        storage=storage,
        fixtures=fixtures,
        audit=AuditService(RecordingAuditWriter()),
        clock=FakeClock(NOW),
        client=client,
        crypto=CredentialCrypto(KEY),
        encrypted_payload_for=lambda ctx, sid: CredentialCrypto(KEY).encrypt(
            json.dumps(
                {
                    "consumer_key": CONSUMER_KEY,
                    "consumer_secret": CONSUMER_SECRET,
                    "webhook_secret": "ws",
                }
            )
        ),
        transaction_factory=None,
    )
    return service, web_sources, runs, products, service._audit._writer  # noqa: SLF001


CTX = TenantContext(organization_id=ORG)


def test_reconcile_lands_one_product_through_the_central_path() -> None:
    client = FakeClient(products={"42": PRODUCT_ONE})
    service, web_sources, runs, products, audit_writer = make_service(client)
    result = service.reconcile(CTX, source_id=SOURCE_ID, product_ref="42")
    # §8.8: the affected product was re-fetched through the API
    assert client.fetched == ["42"]
    assert result.records_accepted == 1
    assert len(result.product_ids) == 1
    assert result.is_demo_data is True
    assert result.currency == "USD"
    # the central path created product + listing + ONE append-only observation
    product_id = result.product_ids[0]
    product = products.get(product_id, ORG)
    assert product is not None
    assert product.current_price == "1200.00"
    observations_now = [o for o in products._observations if o.product_id == product_id]  # noqa: SLF001
    assert len(observations_now) == 1
    # evidence stored (kind api_response)
    assert len(result.evidence_ids) == 1
    # collection-run row completed
    run = runs.get(result.run_id, ORG)
    assert run is not None
    assert run.status == "completed"
    assert run.records_accepted == 1
    # health: success recorded, streak reset
    snapshot = web_sources.get_snapshot(SOURCE_ID, ORG)
    assert snapshot is not None and snapshot.last_sync_ok_at is not None
    assert snapshot.sync_failure_streak == 0
    # audit
    assert audit_writer.events[-1]["action"].value == "api.reconciliation_completed"


def test_reconcile_appends_history_and_retains_the_previous_price() -> None:
    client = FakeClient(products={"42": PRODUCT_ONE})
    products = FakeProductRepository()
    service, _, _, _, _ = make_service(client, shared_products=products)
    service.reconcile(CTX, source_id=SOURCE_ID, product_ref="42")
    # the price MOVES in the store; the webhook names the same product again
    moved = {**PRODUCT_ONE, "price": "1080.00"}
    client2 = FakeClient(products={"42": moved})
    service2, _, _, _, _ = make_service(client2, shared_products=products)
    # reuse the SAME product (the identity key matches, so import_records reuses it)
    service2.reconcile(CTX, source_id=SOURCE_ID, product_ref="42")
    # the SAME product is reused (identity key match) and BOTH prices remain:
    observations = [o for o in products._observations if o.price is not None]  # noqa: SLF001
    prices = sorted(o.price for o in observations)
    assert prices == ["1080.00", "1200.00"]  # FR-044: history retained, never overwritten
    assert len(observations) == 2


def test_unknown_product_is_permanent_and_records_health() -> None:
    client = FakeClient(products={})
    service, web_sources, runs, _, _ = make_service(client)
    with pytest.raises(PermanentWorkflowError) as exc:
        service.reconcile(CTX, source_id=SOURCE_ID, product_ref="999")
    assert exc.value.error_code == "API_PRODUCT_NOT_FOUND"
    snapshot = web_sources.get_snapshot(SOURCE_ID, ORG)
    assert snapshot is not None and snapshot.sync_failure_streak == 1


def test_not_approved_source_is_permanent() -> None:
    client = FakeClient(products={"42": PRODUCT_ONE})
    service, web_sources, _, _, _ = make_service(client)
    web_sources.set_status(SOURCE_ID, ORG, "paused")
    with pytest.raises(PermanentWorkflowError):
        service.reconcile(CTX, source_id=SOURCE_ID, product_ref="42")


def test_sync_imports_the_bounded_catalogue() -> None:
    client = FakeClient(catalogue=[PRODUCT_ONE, PRODUCT_TWO])
    service, _, runs, _, _ = make_service(client)
    result = service.sync_catalogue(CTX, source_id=SOURCE_ID)
    assert result.records_accepted == 2
    assert result.is_demo_data is True
    # the walk fetches page 2, sees it is EMPTY, and stops (bounded, honest)
    assert client.fetched == ["page:1", "page:2"]
    assert len(result.evidence_ids) == 2


def test_unreachable_store_is_transient() -> None:
    class _Down:
        def get_product(self, **kwargs: object) -> tuple[object, dict]:
            from marketpulse.infrastructure.connectors.woocommerce_client import (
                ApiFetchTransientError,
            )

            raise ApiFetchTransientError("timeout", error_code="API_FETCH_FAILED")

        def list_products(self, **kwargs: object) -> tuple[object, list]:  # noqa: ANN401
            from marketpulse.infrastructure.connectors.woocommerce_client import (
                ApiFetchTransientError,
            )

            raise ApiFetchTransientError("timeout", error_code="API_FETCH_FAILED")

    service, _, _, _, _ = make_service(_Down())  # type: ignore[arg-type]
    with pytest.raises(TransientWorkflowError):
        service.reconcile(CTX, source_id=SOURCE_ID, product_ref="42")
