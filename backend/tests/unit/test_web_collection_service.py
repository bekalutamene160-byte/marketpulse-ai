"""One bounded web collection attempt over in-memory doubles (Phase 6, 8.5/9.2).

The collection service is driven end-to-end over fakes for the SOURCES of I/O
(the page walker, evidence storage, repositories) and the REAL central
persistence (``FixtureImportService``) — proving the connector contract feeds
the shared validated path, not a bypass. Failure classification (permanent
policy vs transient network), attempt numbering, evidence pairing, dedupe and
9.4 backoff are all exercised.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from marketpulse.application.ports.sources import FetchRequest, RawRecord
from marketpulse.application.ports.web_collection import FetchedPage, SourceSnapshot
from marketpulse.application.services.audit import AuditService
from marketpulse.application.services.fixtures import FixtureImportService
from marketpulse.application.services.web_collection import (
    WEB_CATEGORY_MISSING,
    WEB_SOURCE_MISSING,
    WEB_SOURCE_MISSING_URL,
    WEB_SOURCE_NOT_APPROVED,
    WebCollectionService,
)
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.web_collection import (
    ExtractedPage,
    ExtractedProduct,
    FetchOutcome,
    UrlPolicyError,
    WebCollectPolicy,
)
from marketpulse.domain.workflows import (
    PermanentWorkflowError,
    TransientWorkflowError,
)
from marketpulse.infrastructure.connectors.http_fetcher import TransientFetchError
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

NOW = datetime(2026, 11, 22, 12, 0, 0, tzinfo=UTC)
ORG = uuid.uuid4()
USER = uuid.uuid4()
CADENCE = 3_600


def make_snapshot(status: str = "approved", **overrides: Any) -> SourceSnapshot:
    from dataclasses import replace

    base = SourceSnapshot(
        id=uuid.uuid4(),
        organization_id=ORG,
        name="Example Store",
        source_type="web",
        is_customer_owned=True,
        status=status,
        source_url="https://shop.example.com/catalog",
        capability_report={"capabilities": {}},
        last_inspected_at=NOW,
        last_sync_at=None,
        last_sync_ok_at=None,
        last_sync_error_code=None,
        last_sync_error_message=None,
        sync_failure_streak=0,
        sync_cadence_seconds=CADENCE,
        next_sync_at=None,
        sync_category_slug="laptops",
        created_at=NOW,
        updated_at=NOW,
    )
    return replace(base, **overrides)


class FakeWebPageSource:
    """A canned ``WebPageSource``: pages in, products out, errors raisable."""

    def __init__(
        self,
        pages: list[tuple[ExtractedProduct, ...]],
        *,
        error: Exception | None = None,
    ) -> None:
        self._pages = pages
        self._error = error
        self.starts = 0

    def iter_pages(self, request: FetchRequest) -> Iterator[FetchedPage]:
        self.starts += 1
        for index, products in enumerate(self._pages):
            body = f"<html>page {index}</html>".encode()
            outcome = FetchOutcome(
                url=f"https://shop.example.com/catalog?page={index}",
                final_url=f"https://shop.example.com/catalog?page={index}",
                status=200,
                content_type="text/html",
                body=body,
                fetched_at=NOW.timestamp(),
                redirects=0,
            )
            page = ExtractedPage(
                url=outcome.final_url,
                title=f"Page {index}",
                links=(),
                products=products,
                price_hints=(),
            )
            yield FetchedPage(outcome=outcome, page=page)
            if self._error is not None and index == len(self._pages) - 1:
                raise self._error

    def raw_record(self, product: ExtractedProduct) -> RawRecord:
        return RawRecord(
            external_id=product.external_id or "page",
            payload={
                "title": product.title,
                "brand": product.brand,
                "model": product.model,
                "price": product.price,
                "price_text": product.price_text,
                "currency": product.currency,
                "availability": product.availability,
                "external_id": product.external_id,
                "url": product.url,
                "attributes": product.attributes,
            },
            source_url=product.url,
            collected_at=NOW,
        )

    def normalize(self, record: RawRecord, schema: Any) -> Any:
        # The REAL connector normalize (typing + record shape) over faked pages:
        # the unit test proves the pipeline, not a copy of it.
        return _real_connector().normalize(record, schema)


def _real_connector() -> Any:
    """A real WebsiteConnector for normalize(); its fetcher never connects."""
    from marketpulse.infrastructure.connectors.http_fetcher import PublicHttpFetcher
    from marketpulse.infrastructure.connectors.web_connector import WebsiteConnector

    policy = WebCollectPolicy(max_pages=5)
    return WebsiteConnector(PublicHttpFetcher(policy), policy)


def make_products(count: int, *, with_required: bool = True) -> list[ExtractedProduct]:
    products = []
    for n in range(count):
        products.append(
            ExtractedProduct(
                title=f"WebBook {n + 1} 14",
                brand="Nexa",
                model=f"WB-{n + 1}",
                price=Decimal(f"{899 + n}.00"),
                price_text=f"${899 + n}.00",
                currency="USD",
                availability="in_stock",
                external_id=f"WB-{n + 1}",
                url=f"https://shop.example.com/p/webbook-{n + 1}",
                attributes={"ram_gb": "16", "storage_gb": "512"} if with_required else {},
            )
        )
    return products


def make_service(
    *,
    snapshot: SourceSnapshot,
    connector: FakeWebPageSource,
    categories: FakeCategoryRepository | None = None,
) -> tuple[
    WebCollectionService,
    FakeWebSourceRepository,
    FakeCollectionRunRepository,
    FakeEvidenceRepository,
]:
    categories = categories or FakeCategoryRepository()
    category = make_category(slug="laptops", organization_id=ORG)
    categories.add(category)
    web_sources = FakeWebSourceRepository([snapshot])
    sources = FakeSourceRepository()
    source_row = make_source(name="Example Store", organization_id=ORG, source_type="web")
    from dataclasses import replace

    sources.add(replace(source_row, id=snapshot.id))
    runs = FakeCollectionRunRepository()
    evidence = FakeEvidenceRepository()
    storage = FakeEvidenceStorage()
    products = FakeProductRepository()
    fixtures = FixtureImportService(categories, sources, products)
    service = WebCollectionService(
        web_sources=web_sources,
        categories=categories,
        runs=runs,
        evidence=evidence,
        storage=storage,
        fixtures=fixtures,
        audit=AuditService(RecordingAuditWriter()),
        clock=FakeClock(NOW),
        policy=WebCollectPolicy(max_pages=5),
        connector=connector,  # type: ignore[arg-type]
    )
    return service, web_sources, runs, evidence


class TestSuccess:
    def test_full_attempt_lands_records_evidence_and_health(self) -> None:
        snapshot = make_snapshot()
        connector = FakeWebPageSource([tuple(make_products(2))])
        service, web_sources, runs, evidence = make_service(snapshot=snapshot, connector=connector)
        result = service.collect(_ctx(), source_id=snapshot.id, category_slug="laptops")
        assert result.records_accepted == 2
        assert result.records_rejected == 0
        assert result.pages_fetched == 1
        assert len(result.evidence_ids) == 1
        run = runs.get(result.run_id, ORG)
        assert run is not None and run.status == "completed"
        assert run.records_accepted == 2 and run.attempt == 1
        updated = web_sources.get_snapshot(snapshot.id, ORG)
        assert updated is not None
        assert updated.last_sync_ok_at == NOW
        assert updated.sync_failure_streak == 0
        assert updated.next_sync_at == NOW + timedelta(seconds=CADENCE)

    def test_second_attempt_numbers_itself(self) -> None:
        snapshot = make_snapshot()
        connector = FakeWebPageSource([tuple(make_products(1))])
        service, _, runs, _ = make_service(snapshot=snapshot, connector=connector)
        first = service.collect(_ctx(), source_id=snapshot.id, category_slug="laptops")
        connector._pages = [tuple(make_products(3))]
        second = service.collect(_ctx(), source_id=snapshot.id, category_slug="laptops")
        assert (first.attempt if hasattr(first, "attempt") else 1) == 1
        run = runs.get(second.run_id, ORG)
        assert run is not None and run.attempt == 2

    def test_records_dedupe_within_a_run(self) -> None:
        snapshot = make_snapshot()
        dup = make_products(1)[0]
        connector = FakeWebPageSource([tuple(make_products(1)), (dup,)])
        service, _, runs, _ = make_service(snapshot=snapshot, connector=connector)
        result = service.collect(_ctx(), source_id=snapshot.id, category_slug="laptops")
        assert result.records_seen == 1  # the repeat is history, not a row
        run = runs.get(result.run_id, ORG)
        assert run is not None and run.records_accepted == 1

    def test_missing_required_attribute_is_a_reported_rejection(self) -> None:
        snapshot = make_snapshot()
        unrequired = ExtractedProduct(
            title="Mystery Book",
            price=Decimal("100.00"),
            price_text="$100.00",
            currency="USD",
            external_id="WB-NOREQ",
            url="https://shop.example.com/p/mystery",
            attributes={},
        )
        connector = FakeWebPageSource([tuple(make_products(1)) + (unrequired,)])
        service, _, runs, _ = make_service(snapshot=snapshot, connector=connector)
        result = service.collect(_ctx(), source_id=snapshot.id, category_slug="laptops")
        assert result.records_accepted == 1
        assert result.records_rejected == 1
        run = runs.get(result.run_id, ORG)
        assert run is not None and run.error_classification == "row_validation"


class TestPreconditions:
    def test_unknown_source_is_permanent(self) -> None:
        service, _, _, _ = make_service(snapshot=make_snapshot(), connector=FakeWebPageSource([]))
        with pytest.raises(PermanentWorkflowError) as excinfo:
            service.collect(_ctx(), source_id=uuid.uuid4(), category_slug="laptops")
        assert excinfo.value.error_code == WEB_SOURCE_MISSING

    def test_unapproved_source_is_permanent(self) -> None:
        snapshot = make_snapshot(status="pending")
        service, _, _, _ = make_service(snapshot=snapshot, connector=FakeWebPageSource([]))
        with pytest.raises(PermanentWorkflowError) as excinfo:
            service.collect(_ctx(), source_id=snapshot.id, category_slug="laptops")
        assert excinfo.value.error_code == WEB_SOURCE_NOT_APPROVED

    def test_missing_url_is_permanent(self) -> None:
        snapshot = make_snapshot(source_url=None)
        service, _, _, _ = make_service(snapshot=snapshot, connector=FakeWebPageSource([]))
        with pytest.raises(PermanentWorkflowError) as excinfo:
            service.collect(_ctx(), source_id=snapshot.id, category_slug="laptops")
        assert excinfo.value.error_code == WEB_SOURCE_MISSING_URL

    def test_missing_category_is_permanent(self) -> None:
        snapshot = make_snapshot()
        service, _, _, _ = make_service(snapshot=snapshot, connector=FakeWebPageSource([]))
        with pytest.raises(PermanentWorkflowError) as excinfo:
            service.collect(_ctx(), source_id=snapshot.id, category_slug="monitors")
        assert excinfo.value.error_code == WEB_CATEGORY_MISSING


class TestFailureClassification:
    def _failing(
        self, error: Exception
    ) -> tuple[
        WebCollectionService, SourceSnapshot, FakeWebSourceRepository, FakeCollectionRunRepository
    ]:
        snapshot = make_snapshot()
        connector = FakeWebPageSource([tuple(make_products(1))], error=error)
        service, web_sources, runs, _ = make_service(snapshot=snapshot, connector=connector)
        return service, snapshot, web_sources, runs

    def test_policy_error_is_permanent_and_backed_off(self) -> None:
        error = UrlPolicyError("denied", error_code="SOURCE_ACCESS_DENIED")
        service, snapshot, web_sources, runs = self._failing(error)
        with pytest.raises(PermanentWorkflowError):
            service.collect(_ctx(), source_id=snapshot.id, category_slug="laptops")
        run = next(iter(runs.list_for_organization(ORG, source_id=snapshot.id)))
        assert run.status == "failed"
        assert run.error_classification == "policy_denied"
        updated = web_sources.get_snapshot(snapshot.id, ORG)
        assert updated is not None
        assert updated.sync_failure_streak == 1
        assert updated.next_sync_at == NOW + timedelta(seconds=CADENCE * 2)

    def test_transient_error_is_retryable(self) -> None:
        error = TransientFetchError("timeout")
        service, snapshot, web_sources, runs = self._failing(error)
        with pytest.raises(TransientWorkflowError):
            service.collect(_ctx(), source_id=snapshot.id, category_slug="laptops")
        run = next(iter(runs.list_for_organization(ORG, source_id=snapshot.id)))
        assert run.error_classification == "web_fetch"

    def test_no_cadence_still_records_health_without_next_sync(self) -> None:
        snapshot = make_snapshot(sync_cadence_seconds=None)
        service, web_sources, _, _ = make_service(
            snapshot=snapshot, connector=FakeWebPageSource([tuple(make_products(1))])
        )
        result = service.collect(_ctx(), source_id=snapshot.id, category_slug="laptops")
        assert result.records_accepted == 1
        updated = web_sources.get_snapshot(snapshot.id, ORG)
        assert updated is not None and updated.next_sync_at is None

    def test_evidence_and_records_come_from_the_same_walk(self) -> None:
        snapshot = make_snapshot()
        connector = FakeWebPageSource([tuple(make_products(1)), tuple(make_products(1))])
        service, _, _, evidence = make_service(snapshot=snapshot, connector=connector)
        result = service.collect(_ctx(), source_id=snapshot.id, category_slug="laptops")
        assert len(result.evidence_ids) == result.pages_fetched == 2


def _ctx() -> Any:
    return TenantContext(organization_id=ORG, workspace_id=None, user_id=USER)
