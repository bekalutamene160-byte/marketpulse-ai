"""Unit tests for the catalogue use cases on in-memory fakes (Phase 3).

Covers the business rules the exit gate cares about: schema-driven validation,
deterministic identity + per-tenant uniqueness, the append-only observation history
with a replaceable current projection (ADR-005), and honest input validation.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from marketpulse.application.services.audit import AuditService
from marketpulse.application.services.catalogue import CatalogueService
from marketpulse.core.errors import AppError
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.normalization import identity_key
from tests.fakes import (
    FakeCategoryRepository,
    FakeClock,
    FakeProductRepository,
    FakeSourceRepository,
    RecordingAuditWriter,
    make_source,
)

NOW = datetime(2026, 11, 21, 12, 0, 0, tzinfo=UTC)
ORG = uuid.uuid4()
CTX = TenantContext(organization_id=ORG, user_id=uuid.uuid4())


def _service(
    *,
    categories: FakeCategoryRepository | None = None,
    sources: FakeSourceRepository | None = None,
    products: FakeProductRepository | None = None,
) -> tuple[CatalogueService, FakeCategoryRepository, FakeSourceRepository, FakeProductRepository]:
    categories = categories or FakeCategoryRepository()
    sources = sources or FakeSourceRepository()
    products = products or FakeProductRepository()
    svc = CatalogueService(
        categories=categories,
        sources=sources,
        products=products,
        audit=AuditService(RecordingAuditWriter()),
        clock=FakeClock(NOW),
    )
    return svc, categories, sources, products


def test_create_category_normalizes_slug_and_stores_versioned_schema() -> None:
    svc, categories, _, _ = _service()
    category = svc.create_category(
        ctx=CTX,
        slug="Gaming Laptops",
        display_name="Gaming laptops",
        attributes_schema={"ram_gb": {"type": "integer"}},
        required=["ram_gb"],
    )
    assert category.slug == "gaming-laptops"
    assert category.schema_version == 1
    stored = categories.get_by_slug("gaming-laptops", ORG)
    assert stored is not None
    assert stored.attributes_schema["schema_version"] == 1


def test_duplicate_category_slug_is_a_conflict() -> None:
    svc, _, _, _ = _service()
    svc.create_category(
        ctx=CTX,
        slug="laptops",
        display_name="Laptops",
        attributes_schema={"ram_gb": {"type": "integer"}},
    )
    with pytest.raises(AppError) as err:
        svc.create_category(
            ctx=CTX,
            slug="laptops",
            display_name="Laptops again",
            attributes_schema={"ram_gb": {"type": "integer"}},
        )
    assert err.value.status_code == 409


def test_update_category_always_bumps_the_schema_version() -> None:
    svc, categories, _, _ = _service()
    category = svc.create_category(
        ctx=CTX,
        slug="laptops",
        display_name="Laptops",
        attributes_schema={"ram_gb": {"type": "integer"}},
    )
    updated = svc.update_category(
        ctx=CTX,
        category_id=category.id,
        attributes_schema={
            "ram_gb": {"type": "integer"},
            "gpu": {"type": "string", "nullable": True},
        },
        required=["ram_gb"],
    )
    assert updated.schema_version == 2
    assert categories.get(category.id, ORG).schema_version == 2  # noqa: SLF001 - read via port


def test_product_attributes_are_validated_against_the_category_schema() -> None:
    svc, _, _, _ = _service()
    category = svc.create_category(
        ctx=CTX,
        slug="laptops",
        display_name="Laptops",
        attributes_schema={"ram_gb": {"type": "integer"}},
        required=["ram_gb"],
    )
    with pytest.raises(AppError) as err:
        svc.create_product(
            ctx=CTX,
            category_id=category.id,
            display_name="X1 Carbon",
            brand="Lenovo",
            attributes={"ram_gb": "sixteen"},
        )
    assert err.value.status_code == 422
    assert "must be an integer" in (err.value.diagnostic or "")


def test_product_identity_is_deterministic_and_unique_per_tenant() -> None:
    svc, _, _, products = _service()
    category = svc.create_category(
        ctx=CTX,
        slug="laptops",
        display_name="Laptops",
        attributes_schema={"ram_gb": {"type": "integer"}},
        required=["ram_gb"],
    )
    product = svc.create_product(
        ctx=CTX,
        category_id=category.id,
        display_name="ThinkPad X1 Carbon",
        brand="Lenovo",
        canonical_model="ThinkPad X1 Carbon",
        attributes={"ram_gb": 16},
    )
    assert product.identity_key == identity_key(
        category_slug="laptops", brand="Lenovo", model="ThinkPad X1 Carbon"
    )
    with pytest.raises(AppError) as err:
        svc.create_product(
            ctx=CTX,
            category_id=category.id,
            display_name="ThinkPad X1 Carbon (2024)",
            brand="Lenovo",
            canonical_model="ThinkPad X1 Carbon",
            attributes={"ram_gb": 32},
        )
    assert err.value.status_code == 409
    assert products.count_for_organization(ORG) == 1


def test_observation_appends_history_and_replaces_only_the_projection() -> None:
    svc, _, sources, products = _service()
    category = svc.create_category(
        ctx=CTX,
        slug="laptops",
        display_name="Laptops",
        attributes_schema={"ram_gb": {"type": "integer"}},
        required=["ram_gb"],
    )
    product = svc.create_product(
        ctx=CTX,
        category_id=category.id,
        display_name="ThinkPad X1",
        brand="Lenovo",
        attributes={"ram_gb": 16},
    )
    source = make_source(organization_id=ORG)
    sources.add(source)

    svc.record_observation(
        ctx=CTX,
        product_id=product.id,
        source_id=source.id,
        capture_method="manual",
        price="1299.99",
        currency="USD",
        availability="in_stock",
        observed_at=NOW - timedelta(hours=2),
    )
    svc.record_observation(
        ctx=CTX,
        product_id=product.id,
        source_id=source.id,
        capture_method="manual",
        price="1199.00",
        currency="USD",
        availability="in_stock",
        observed_at=NOW,
    )
    assert product.id in {p.id for p in products.list_for_organization(ORG)}
    projected = products.get(product.id, ORG)
    assert str(projected.current_price) == "1199.00"  # noqa: PLR2004 - exact money check
    assert projected.current_currency == "USD"
    history = svc.list_history(CTX, product.id)
    assert [h.price for h in history] == ["1199.00", "1299.99"]  # newest first
    assert projected.last_observed_at == NOW


def test_history_cursor_pages_newest_first() -> None:
    svc, _, sources, _ = _service()
    category = svc.create_category(
        ctx=CTX,
        slug="laptops",
        display_name="Laptops",
        attributes_schema={"ram_gb": {"type": "integer"}},
        required=["ram_gb"],
    )
    product = svc.create_product(
        ctx=CTX,
        category_id=category.id,
        display_name="X1",
        brand="Lenovo",
        attributes={"ram_gb": 16},
    )
    source = make_source(organization_id=ORG)
    sources.add(source)
    for hour in range(4):
        svc.record_observation(
            ctx=CTX,
            product_id=product.id,
            source_id=source.id,
            capture_method="manual",
            price=1000 + hour,
            currency="USD",
            observed_at=NOW - timedelta(hours=4 - hour),
        )
    page1 = svc.list_history(CTX, product.id, limit=2)
    page2 = svc.list_history(CTX, product.id, limit=2, before=page1[-1].observed_at)
    assert len(page1) == 2
    assert [o.price for o in page1] == ["1003.00", "1002.00"]  # canonical money text
    assert [o.price for o in page2] == ["1001.00", "1000.00"]


def test_observation_input_rules_are_enforced() -> None:
    svc, _, sources, _ = _service()
    category = svc.create_category(
        ctx=CTX,
        slug="laptops",
        display_name="Laptops",
        attributes_schema={"ram_gb": {"type": "integer"}},
        required=["ram_gb"],
    )
    product = svc.create_product(
        ctx=CTX,
        category_id=category.id,
        display_name="X1",
        brand="Lenovo",
        attributes={"ram_gb": 16},
    )
    source = make_source(organization_id=ORG)
    sources.add(source)
    with pytest.raises(AppError) as future_err:
        svc.record_observation(
            ctx=CTX,
            product_id=product.id,
            source_id=source.id,
            capture_method="manual",
            price=10,
            currency="USD",
            observed_at=NOW + timedelta(hours=1),
        )
    assert future_err.value.status_code == 422
    with pytest.raises(AppError):
        svc.record_observation(
            ctx=CTX,
            product_id=product.id,
            source_id=source.id,
            capture_method="manual",
            price=10,
            currency=None,
        )
    with pytest.raises(AppError):
        svc.record_observation(
            ctx=CTX, product_id=product.id, source_id=source.id, capture_method="telepathy"
        )
    with pytest.raises(AppError):
        svc.record_observation(
            ctx=CTX,
            product_id=product.id,
            source_id=source.id,
            capture_method="manual",
            availability="disappeared",
        )


def test_unknown_product_or_source_is_not_found_not_500() -> None:
    svc, _, sources, _ = _service()
    source = make_source(organization_id=ORG)
    sources.add(source)
    with pytest.raises(AppError) as err:
        svc.record_observation(
            ctx=CTX, product_id=uuid.uuid4(), source_id=source.id, capture_method="manual"
        )
    assert err.value.status_code == 404
    with pytest.raises(AppError) as src_err:
        svc.record_observation(
            ctx=CTX, product_id=uuid.uuid4(), source_id=uuid.uuid4(), capture_method="manual"
        )
    assert src_err.value.status_code == 404
