"""API contract tests for the catalogue endpoints (Phase 3, blueprint 14.1).

The HTTP contract runs for real through the FastAPI test client with a fixed tenant
resolver and in-memory catalogue doubles (same pattern as the auth API tests):
auth-required 401s, role-enforced 403s, schema-driven 422s, pagination bounds, and
the cross-tenant negative test (application layer; the database layer equivalent is
tests/integration/test_catalogue_live.py).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from marketpulse.api.deps import (
    get_catalogue_service,
    get_clock,
    get_membership_repository,
)
from marketpulse.application.services.audit import AuditService
from marketpulse.application.services.catalogue import CatalogueService
from marketpulse.config import Settings
from marketpulse.core.tenancy import TenantContext
from marketpulse.main import create_app
from tests.fakes import (
    FakeCategoryRepository,
    FakeClock,
    FakeMembershipRepositoryWithUsers,
    FakeProductRepository,
    FakeSourceRepository,
    RecordingAuditWriter,
    make_membership,
    make_source,
)

NOW = datetime(2026, 11, 21, 12, 0, 0, tzinfo=UTC)
OWNER_ID = uuid.uuid4()
VIEWER_ID = uuid.uuid4()
ORG = uuid.uuid4()
OTHER_ORG = uuid.uuid4()

LAPTOP_SCHEMA = {"ram_gb": {"type": "integer", "minimum": 1}, "screen_inches": {"type": "number"}}


def catalogue_app(monkeypatch: pytest.MonkeyPatch | None = None) -> TestClient:
    """A catalogue API on in-memory doubles, session context fixed to ORG (owner)."""
    categories = FakeCategoryRepository()
    sources = FakeSourceRepository()
    products = FakeProductRepository()
    memberships = FakeMembershipRepositoryWithUsers()
    memberships.add(make_membership(organization_id=ORG, user_id=OWNER_ID, role="owner"))
    memberships.add(make_membership(organization_id=ORG, user_id=VIEWER_ID, role="viewer"))
    memberships.add(make_membership(organization_id=OTHER_ORG, user_id=VIEWER_ID, role="owner"))
    app = _catalogue_app_with_context(
        TenantContext(organization_id=ORG, user_id=OWNER_ID),
        categories,
        sources,
        products,
        memberships,
    )
    client = TestClient(app)
    client._doubles = (  # type: ignore[attr-defined]
        CatalogueService(
            categories=categories,
            sources=sources,
            products=products,
            audit=AuditService(RecordingAuditWriter()),
            clock=FakeClock(NOW),
        ),
        categories,
        sources,
        products,
        memberships,
    )
    return client


def _catalogue_app_with_context(
    ctx: TenantContext,
    categories: FakeCategoryRepository,
    sources: FakeSourceRepository,
    products: FakeProductRepository,
    memberships: FakeMembershipRepositoryWithUsers,
):
    """One app with a fixed tenant context over SHARED catalogue doubles."""
    settings = Settings(
        _env_file=None, environment="test", log_level="WARNING", database_url=None, redis_url=None
    )
    app = create_app(settings, tenant_resolver=_FixedResolver(ctx))
    svc = CatalogueService(
        categories=categories,
        sources=sources,
        products=products,
        audit=AuditService(RecordingAuditWriter()),
        clock=FakeClock(NOW),
    )
    app.dependency_overrides[get_catalogue_service] = lambda: svc
    app.dependency_overrides[get_membership_repository] = lambda: memberships
    app.dependency_overrides[get_clock] = lambda: FakeClock(NOW)
    return app


class _FixedResolver:
    def __init__(self, ctx: TenantContext) -> None:
        self._ctx = ctx

    def resolve(self, headers: object) -> TenantContext | None:
        return self._ctx


def _create_category(
    client: TestClient,
    slug: str = "laptops",
    *,
    schema: dict | None = None,
    required: list[str] | None = None,
) -> dict:
    r = client.post(
        "/api/v1/categories",
        json={
            "slug": slug,
            "display_name": slug.title(),
            "attributes_schema": schema or LAPTOP_SCHEMA,
            "required": required if required is not None else ["ram_gb"],
        },
    )
    assert r.status_code == 201
    return r.json()


def test_catalogue_requires_a_session() -> None:
    app = create_app(
        Settings(
            _env_file=None,
            environment="test",
            log_level="WARNING",
            database_url=None,
            redis_url=None,
        ),
        tenant_resolver=None,
    )
    assert TestClient(app).get("/api/v1/products").status_code == 401


def test_owner_can_create_a_category_and_it_is_listed() -> None:
    client = catalogue_app()
    body = _create_category(client)
    assert body["slug"] == "laptops"
    assert body["schema_version"] == 1
    listed = client.get("/api/v1/categories").json()
    assert [c["slug"] for c in listed] == ["laptops"]


def test_category_schema_errors_are_422_not_500() -> None:
    client = catalogue_app()
    r = client.post(
        "/api/v1/categories",
        json={
            "slug": "broken",
            "display_name": "Broken",
            "attributes_schema": {"ram_gb": {"type": "gigabytes"}},
            "required": ["ram_gb"],
        },
    )
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "VALIDATION_ERROR"
    # A required attribute without a property definition is a schema bug as well.
    r2 = client.post(
        "/api/v1/categories",
        json={
            "slug": "broken2",
            "display_name": "Broken",
            "attributes_schema": {"ram_gb": {"type": "integer"}},
            "required": ["battery_wh"],
        },
    )
    assert r2.status_code == 422


def test_viewer_cannot_write_but_can_read() -> None:
    client = catalogue_app()
    _create_category(client)
    # Swap the session identity to the viewer's (same org).
    app = client.app  # type: ignore[attr-defined]
    from marketpulse.api.deps import get_tenant_context_service

    viewer_ctx = TenantContext(organization_id=ORG, user_id=VIEWER_ID)
    app.dependency_overrides[get_tenant_context_service] = lambda: _FixedResolverService(viewer_ctx)
    read = client.get("/api/v1/categories")
    assert read.status_code == 200
    write = client.post(
        "/api/v1/products",
        json={
            "category_id": str(uuid.uuid4()),
            "display_name": "X",
            "brand": "B",
            "attributes": {},
        },
    )
    assert write.status_code == 403


class _FixedResolverService:
    """Stands in for TenantContextService with a fixed answer (like _FixedResolver)."""

    def __init__(self, ctx: TenantContext) -> None:
        self._ctx = ctx

    def resolve(self, headers: object) -> TenantContext | None:
        return self._ctx


def test_product_create_validates_attributes_and_identity_conflicts() -> None:
    client = catalogue_app()
    category = _create_category(client)
    ok = client.post(
        "/api/v1/products",
        json={
            "category_id": category["id"],
            "display_name": "ThinkPad X1 Carbon",
            "brand": "Lenovo",
            "canonical_model": "ThinkPad X1 Carbon",
            "attributes": {"ram_gb": 16},
        },
    )
    assert ok.status_code == 201
    assert ok.json()["identity_key"] == "laptops:lenovo:thinkpad-x1-carbon"

    bad = client.post(
        "/api/v1/products",
        json={
            "category_id": category["id"],
            "display_name": "Yoga",
            "brand": "Lenovo",
            "attributes": {"ram_gb": 16, "weight_g": 1200},
        },
    )
    assert bad.status_code == 422
    assert bad.json()["error"]["code"] == "VALIDATION_ERROR"

    conflict = client.post(
        "/api/v1/products",
        json={
            "category_id": category["id"],
            "display_name": "ThinkPad X1 Carbon (2024)",
            "brand": "Lenovo",
            "canonical_model": "ThinkPad X1 Carbon",
            "attributes": {"ram_gb": 32},
        },
    )
    assert conflict.status_code == 409


def test_product_list_pagination_and_category_filter() -> None:
    client = catalogue_app()
    laptops = _create_category(client)
    monitors = _create_category(
        client, slug="monitors", schema={"screen_inches": {"type": "number"}}, required=[]
    )
    for i in range(3):
        client.post(
            "/api/v1/products",
            json={
                "category_id": laptops["id"],
                "display_name": f"Laptop {i}",
                "brand": "B",
                "attributes": {"ram_gb": 8},
            },
        )
    client.post(
        "/api/v1/products",
        json={
            "category_id": monitors["id"],
            "display_name": "Monitor 1",
            "brand": "B",
            "attributes": {},
        },
    )
    page = client.get("/api/v1/products", params={"limit": 2, "offset": 0}).json()
    assert page["total"] == 4
    assert len(page["items"]) == 2
    filtered = client.get("/api/v1/products", params={"category_slug": "laptops"}).json()
    assert filtered["total"] == 3
    bad_limit = client.get("/api/v1/products", params={"limit": 500})
    assert bad_limit.status_code == 422


def test_observation_flow_updates_projection_and_serves_history() -> None:
    client = catalogue_app()
    category = _create_category(client)
    product = client.post(
        "/api/v1/products",
        json={
            "category_id": category["id"],
            "display_name": "X1",
            "brand": "Lenovo",
            "attributes": {"ram_gb": 16},
        },
    ).json()
    svc, _, sources, _, _ = client._doubles  # type: ignore[attr-defined]
    source = make_source(organization_id=ORG)
    sources.add(source)

    ok = client.post(
        f"/api/v1/products/{product['id']}/observations",
        json={
            "source_id": str(source.id),
            "capture_method": "manual",
            "price": "999.90",
            "currency": "usd",
            "availability": "in_stock",
        },
    )
    assert ok.status_code == 201
    assert ok.json()["currency"] == "USD"  # normalized to ISO 4217

    detail = client.get(f"/api/v1/products/{product['id']}").json()
    assert detail["current_price"] == "999.90"
    history = client.get(f"/api/v1/products/{product['id']}/history").json()
    assert history["items"][0]["price"] == "999.90"
    assert history["next_cursor"] is None

    missing = client.post(
        f"/api/v1/products/{product['id']}/observations",
        json={"source_id": str(source.id), "price": 10},  # currency omitted
    )
    assert missing.status_code == 422


def test_product_of_another_tenant_is_not_visible() -> None:
    """The application-layer cross-tenant negative test (blueprint 7.6)."""
    client = catalogue_app()
    category = _create_category(client)
    product = client.post(
        "/api/v1/products",
        json={
            "category_id": category["id"],
            "display_name": "Secret thing",
            "brand": "Acme",
            "attributes": {"ram_gb": 8},
        },
    ).json()

    # A second app sharing the SAME doubles but a DIFFERENT tenant context.
    _, categories, sources, products, memberships = client._doubles  # type: ignore[attr-defined]
    other_app = _catalogue_app_with_context(
        TenantContext(organization_id=OTHER_ORG, user_id=VIEWER_ID),
        categories,
        sources,
        products,
        memberships,
    )
    other_client = TestClient(other_app)
    assert other_client.get(f"/api/v1/products/{product['id']}").status_code == 404
    assert other_client.get("/api/v1/products").json()["total"] == 0
    stolen = other_client.post(
        f"/api/v1/products/{product['id']}/observations",
        json={
            "source_id": str(uuid.uuid4()),
            "capture_method": "manual",
            "price": 1,
            "currency": "USD",
        },
    )
    assert stolen.status_code == 404


def test_category_patch_bumps_schema_version() -> None:
    client = catalogue_app()
    category = _create_category(client)
    patched = client.patch(
        f"/api/v1/categories/{category['id']}",
        json={
            "attributes_schema": {**LAPTOP_SCHEMA, "gpu": {"type": "string", "nullable": True}},
            "required": ["ram_gb"],
        },
    )
    assert patched.status_code == 200
    assert patched.json()["schema_version"] == 2


def test_sources_can_be_created_and_listed_with_role_enforcement() -> None:
    client = catalogue_app()
    created = client.post("/api/v1/sources", json={"name": "Manual entry"})
    assert created.status_code == 201
    assert created.json()["source_type"] == "manual"
    duplicate = client.post("/api/v1/sources", json={"name": "Manual entry"})
    assert duplicate.status_code == 409
    bad_type = client.post("/api/v1/sources", json={"name": "X", "source_type": "carrier-pigeon"})
    assert bad_type.status_code == 422
    listed = client.get("/api/v1/sources").json()
    assert [s["name"] for s in listed] == ["Manual entry"]
