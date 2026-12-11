"""Fixture import tests — the Phase 3 exit gate mechanism.

The gate: "import test fixtures for laptops, smartphones, and one third category
using configuration only; invalid category attributes are rejected". These tests
prove that adding the THIRD category (monitors) requires only a category
definition — configuration, zero code — and that invalid rows are rejected with
row-level reasons without blocking the rest. The same configuration drives the
live integration test (tests/integration/test_catalogue_live.py).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest

from marketpulse.application.services.audit import AuditService
from marketpulse.application.services.catalogue import CatalogueService
from marketpulse.application.services.fixtures import FixtureImportService
from marketpulse.core.errors import AppError
from marketpulse.core.tenancy import TenantContext
from tests.fakes import (
    FakeCategoryRepository,
    FakeClock,
    FakeProductRepository,
    FakeSourceRepository,
    RecordingAuditWriter,
)
from tests.fixtures_config import (
    LAPTOP_CONFIG,
    LAPTOP_RECORDS,
    MONITOR_CONFIG,
    MONITOR_RECORDS,
    SMARTPHONE_CONFIG,
    SMARTPHONE_RECORDS,
)

NOW = datetime(2026, 11, 21, 12, 0, 0, tzinfo=UTC)
ORG = uuid.uuid4()
CTX = TenantContext(organization_id=ORG, user_id=uuid.uuid4())


def _services(
    categories: FakeCategoryRepository | None = None,
) -> tuple[
    CatalogueService,
    FixtureImportService,
    FakeCategoryRepository,
    FakeSourceRepository,
    FakeProductRepository,
]:
    categories = categories or FakeCategoryRepository()
    sources = FakeSourceRepository()
    products = FakeProductRepository()
    catalogue = CatalogueService(
        categories=categories,
        sources=sources,
        products=products,
        audit=AuditService(RecordingAuditWriter()),
        clock=FakeClock(NOW),
    )
    fixtures = FixtureImportService(categories=categories, sources=sources, products=products)
    return catalogue, fixtures, categories, sources, products


def _seed_all_categories(catalogue: CatalogueService, categories: FakeCategoryRepository) -> None:
    for config in (LAPTOP_CONFIG, SMARTPHONE_CONFIG, MONITOR_CONFIG):
        catalogue.create_category(
            ctx=CTX,
            slug=config["slug"],
            display_name=config["display_name"],
            attributes_schema=config["attributes_schema"],
            required=config["required"],
        )


def test_fixtures_import_three_categories_using_configuration_only() -> None:
    categories = FakeCategoryRepository()
    catalogue, fixtures, categories, sources, products = _services(categories)
    _seed_all_categories(catalogue, categories)

    laptop_result = fixtures.import_records(
        ctx=CTX, category_slug="laptops", source_name="Catalogue CSV", records=LAPTOP_RECORDS
    )
    phone_result = fixtures.import_records(
        ctx=CTX,
        category_slug="smartphones",
        source_name="Catalogue CSV",
        records=SMARTPHONE_RECORDS,
    )
    monitor_result = fixtures.import_records(
        ctx=CTX, category_slug="monitors", source_name="Catalogue CSV", records=MONITOR_RECORDS
    )
    assert laptop_result.ok and phone_result.ok and monitor_result.ok
    assert laptop_result.accepted == 2
    assert phone_result.accepted == 1 and monitor_result.accepted == 1
    assert products.count_for_organization(ORG) == 4
    # The current projections landed with the import.
    for pid in monitor_result.product_ids:
        monitor = products.get(pid, ORG)
        assert monitor.current_price == "379.00"
        assert monitor.current_currency == "USD"


def test_invalid_attribute_rows_are_rejected_with_reasons() -> None:
    catalogue, fixtures, _, _, products = _services()
    catalogue.create_category(
        ctx=CTX,
        slug=LAPTOP_CONFIG["slug"],
        display_name=LAPTOP_CONFIG["display_name"],
        attributes_schema=LAPTOP_CONFIG["attributes_schema"],
        required=LAPTOP_CONFIG["required"],
    )
    records = [
        {
            # Missing the required storage_gb entirely.
            "display_name": "Bad Laptop",
            "brand": "Nope",
            "external_id": "BAD-1",
            "attributes": {"ram_gb": 16},
        },
        {
            # Unknown attribute: fail closed, not silently dropped.
            "display_name": "Typo Laptop",
            "brand": "Nope",
            "external_id": "BAD-2",
            "attributes": {"ram_gb": 16, "storage_gb": 512, "ram_size": 16},
        },
        {
            # Availability outside the closed vocabulary.
            "display_name": "Weird Laptop",
            "brand": "Nope",
            "external_id": "BAD-3",
            "attributes": {"ram_gb": 16, "storage_gb": 512},
            "availability": "vanished",
        },
        {
            # Valid row AFTER the bad ones: rejection must not block the rest.
            "display_name": "Good Laptop",
            "brand": "Fine",
            "external_id": "GOOD-1",
            "attributes": {"ram_gb": 32, "storage_gb": 1024},
        },
    ]
    result = fixtures.import_records(
        ctx=CTX, category_slug="laptops", source_name="CSV", records=records
    )
    assert result.accepted == 1
    assert [r.row_index for r in result.rejected] == [0, 1, 2]
    assert any("missing required attribute 'storage_gb'" in r.reason for r in result.rejected)
    assert any("unknown attribute 'ram_size'" in r.reason for r in result.rejected)
    assert products.count_for_organization(ORG) == 1


def test_reimport_is_idempotent_for_products_and_listings() -> None:
    catalogue, fixtures, _, _, products = _services()
    catalogue.create_category(
        ctx=CTX,
        slug=LAPTOP_CONFIG["slug"],
        display_name=LAPTOP_CONFIG["display_name"],
        attributes_schema=LAPTOP_CONFIG["attributes_schema"],
        required=LAPTOP_CONFIG["required"],
    )
    first = fixtures.import_records(
        ctx=CTX, category_slug="laptops", source_name="CSV", records=LAPTOP_RECORDS
    )
    second = fixtures.import_records(
        ctx=CTX, category_slug="laptops", source_name="CSV", records=LAPTOP_RECORDS
    )
    assert first.accepted == 2 and second.accepted == 2
    assert products.count_for_organization(ORG) == 2  # no duplicate products
    assert len(products.all_listings) == 2  # no duplicate listings
    assert len(products.all_observations) == 4  # but NEW observations each run (append-only)


def test_importing_an_unknown_category_is_a_clean_404() -> None:
    _, fixtures, _, _, _ = _services()
    with pytest.raises(AppError) as err:
        fixtures.import_records(ctx=CTX, category_slug="gaming-pcs", source_name="CSV", records=[])
    assert err.value.status_code == 404


def test_price_and_currency_must_travel_together() -> None:
    catalogue, fixtures, _, _, _ = _services()
    catalogue.create_category(
        ctx=CTX,
        slug=LAPTOP_CONFIG["slug"],
        display_name=LAPTOP_CONFIG["display_name"],
        attributes_schema=LAPTOP_CONFIG["attributes_schema"],
        required=LAPTOP_CONFIG["required"],
    )
    result = fixtures.import_records(
        ctx=CTX,
        category_slug="laptops",
        source_name="CSV",
        records=[
            {
                "display_name": "Half Price",
                "brand": "B",
                "price": "500.00",
                "attributes": {"ram_gb": 8, "storage_gb": 256},
            }
        ],
    )
    assert result.accepted == 0
    assert "price and currency" in result.rejected[0].reason
