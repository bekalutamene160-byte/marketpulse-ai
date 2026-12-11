"""Live integration tests for the business Overview dashboard (§9.6).

Runs against real PostgreSQL (opt-in marker). Follows the suite's established
pattern (test_auth_live.py): the org+owner are provisioned through the
PRIVILEGED manager (signup service), then the test authenticates via the app
role with crafted session cookies, seeds business rows through the real API,
and asserts the overview endpoint reports honest counts and freshness.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient

pytestmark = pytest.mark.integration

PASSWORD = "OverviewPass123!"


def _provision_org_owner(priv_mgr, email: str, slug: str) -> tuple[uuid.UUID, uuid.UUID]:
    """Create an org + owner user + General workspace on the privileged connection."""
    from marketpulse.application.services.audit import AuditService
    from marketpulse.application.services.provisioning import TenantProvisioningService
    from marketpulse.application.services.signup import SignupService
    from marketpulse.application.services.workspaces import WorkspaceService
    from marketpulse.core.clock import SystemClock
    from marketpulse.infrastructure.db.audit import SqlAlchemyAuditWriter
    from marketpulse.infrastructure.db.repositories import (
        SqlAlchemyMembershipRepository,
        SqlAlchemyOrganizationRepository,
        SqlAlchemyUserRepository,
        SqlAlchemyWorkspaceRepository,
    )

    session = priv_mgr.session_factory()
    try:
        with session.begin():
            clock = SystemClock()
            orgs = SqlAlchemyOrganizationRepository(session)
            provisioning = TenantProvisioningService(
                orgs,
                SqlAlchemyUserRepository(session),
                SqlAlchemyMembershipRepository(session),
                AuditService(SqlAlchemyAuditWriter(session)),
                clock,
            )
            workspaces = WorkspaceService(
                SqlAlchemyWorkspaceRepository(session),
                AuditService(SqlAlchemyAuditWriter(session)),
                clock,
            )
            signup = SignupService(provisioning, workspaces, orgs)
            org, user = signup.register(email=email, password=PASSWORD, organization_name=slug)
            return org.id, user.id
    finally:
        session.close()


def _login_cookies(app_mgr, email: str) -> dict[str, str]:
    """Login under the app role; returns the cookie material for TestClient."""
    from marketpulse.application.services.auth import AuthenticationService
    from marketpulse.core.clock import SystemClock
    from marketpulse.infrastructure.db.auth import (
        Argon2PasswordHasher,
        SecretsTokenGenerator,
        SqlAlchemyCredentialReader,
        SqlAlchemyMembershipByUserReader,
        SqlAlchemySessionStore,
        SqlAlchemyTenantScope,
        SqlAlchemyUserAccountReader,
    )
    from marketpulse.infrastructure.db.repositories import SqlAlchemyOrganizationRepository

    session = app_mgr.session_factory()
    try:
        with session.begin():
            auth = AuthenticationService(
                credentials=SqlAlchemyCredentialReader(session),
                sessions=SqlAlchemySessionStore(session),
                memberships=SqlAlchemyMembershipByUserReader(session),
                organizations=SqlAlchemyOrganizationRepository(session),
                users=SqlAlchemyUserAccountReader(session),
                tenant_scope=SqlAlchemyTenantScope(session),
                hasher=Argon2PasswordHasher(),
                tokens=SecretsTokenGenerator(),
                clock=SystemClock(),
            )
            outcome = auth.login(email=email, password=PASSWORD)
            return {
                "mp_session": outcome.tokens.session_token,
                "mp_csrf": outcome.tokens.csrf_token,
            }
    finally:
        session.close()


@pytest.fixture
def overview_client(migrated_schema, app_role_dsn):
    from marketpulse.infrastructure.db.session import DatabaseSessionManager
    from marketpulse.main import create_app

    priv_mgr = DatabaseSessionManager.from_dsn(migrated_schema, pool_size=2, max_overflow=0)
    app_mgr = DatabaseSessionManager.from_dsn(app_role_dsn, pool_size=2, max_overflow=0)

    suffix = uuid.uuid4().hex[:8]
    email = f"overview-{suffix}@example.com"
    _provision_org_owner(priv_mgr, email, f"OverviewOrg{suffix}")

    from marketpulse.config import Settings

    settings = Settings(
        _env_file=None,
        environment="test",
        log_level="WARNING",
        database_url=app_role_dsn,
    )
    app = create_app(settings)
    client = TestClient(app)
    client.cookies.update(_login_cookies(app_mgr, email))
    yield client, {"X-CSRF-Token": client.cookies.get("mp_csrf", "")}
    client.close()
    priv_mgr.dispose()
    app_mgr.dispose()


def _seed_business_rows(client: TestClient, headers: dict[str, str]) -> None:
    category = client.post(
        "/api/v1/categories",
        json={
            "slug": "laptops",
            "display_name": "Laptops",
            "required": ["ram_gb"],
            "attributes_schema": {"ram_gb": {"type": "integer", "minimum": 1, "label": "RAM"}},
        },
        headers=headers,
    )
    assert category.status_code in (200, 201), category.text
    category_id = category.json()["id"]

    source = client.post(
        "/api/v1/sources",
        json={"name": "Overview manual source", "source_type": "manual"},
        headers=headers,
    )
    assert source.status_code in (200, 201), source.text
    source_id = source.json()["id"]

    product = client.post(
        "/api/v1/products",
        json={
            "category_id": category_id,
            "display_name": "Overview Test Laptop",
            "brand": "TestBrand",
            "attributes": {"ram_gb": 16},
        },
        headers=headers,
    )
    assert product.status_code in (200, 201), product.text
    product_id = product.json()["id"]

    observation = client.post(
        f"/api/v1/products/{product_id}/observations",
        json={
            "source_id": source_id,
            "capture_method": "manual",
            "price": 1234.5,
            "currency": "USD",
            "availability": "in_stock",
        },
        headers=headers,
    )
    assert observation.status_code in (200, 201), observation.text

    competitor = client.post(
        "/api/v1/competitors",
        json={
            "name": "Overview Competitor",
            "canonical_url": "https://overview-competitor.example",
            "market": "Addis Ababa",
        },
        headers=headers,
    )
    assert competitor.status_code in (200, 201), competitor.text


def test_overview_reports_seeded_counts_honestly(overview_client) -> None:
    client, headers = overview_client
    _seed_business_rows(client, headers)
    response = client.get("/api/v1/overview")
    assert response.status_code == 200, response.text
    body = response.json()

    metrics = {metric["key"]: metric for metric in body["metrics"]}
    assert metrics["active_products"]["value"] == 1
    assert metrics["observations"]["value"] == 1
    assert metrics["connected_sources"]["value"] == 1
    # The competitor was registered manually (owner assertion -> verified),
    # but NOT approved for monitoring: monitored stays 0 and the detail says
    # 1 registered — honesty over optimism.
    assert metrics["monitored_competitors"]["value"] == 0
    assert "1 registered" in metrics["monitored_competitors"]["detail"]
    assert body["competitor_states"].get("verified", 0) == 1

    freshness = {row["surface"]: row for row in body["freshness"]}
    assert freshness["product_observations"]["rows"] == 1
    assert freshness["product_observations"]["freshness"] == "fresh"
    assert freshness["competitors"]["rows"] == 1
    # No feedback ingested: the customer-voice surface reads as empty.
    assert freshness["customer_voice"]["freshness"] == "empty"
    assert metrics["trend_signals"]["value"] == 0


def test_overview_freshness_states_are_valid(overview_client) -> None:
    client, _ = overview_client
    body = client.get("/api/v1/overview").json()
    for row in body["freshness"]:
        assert row["freshness"] in ("fresh", "aging", "stale", "empty")
        assert row["surface"] in (
            "product_observations",
            "competitors",
            "trend_signals",
            "customer_voice",
            "reports",
        )
    assert "never claims" in body["note"]
