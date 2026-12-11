"""Live-PostgreSQL regression tests for two v9.8 hotfixes found during the
real-data E2E verification walk:

1. GET /ops/overview crashed with TypeError (naive DB timestamps vs the aware
   clock) the moment a source had ever synced — the Monitoring page was
   effectively dead for any tenant with real data.
2. PATCH /categories/{id} ALWAYS returned 500: the repository re-inserted the
   existing primary key (pk_category_definitions UniqueViolation) instead of
   updating the row, so a schema change was impossible through the API.

Both tests run against the real schema with the application role; they skip
cleanly when no database is configured, like every other live test.
"""

from __future__ import annotations

import uuid
from datetime import datetime

import pytest
from sqlalchemy import text

from marketpulse.application.services.audit import AuditService
from marketpulse.application.services.catalogue import CatalogueService
from marketpulse.application.services.ops import OpsService
from marketpulse.application.services.provisioning import TenantProvisioningService
from marketpulse.core.clock import SystemClock
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.tenancy import Role
from marketpulse.infrastructure.db.audit import SqlAlchemyAuditWriter
from marketpulse.infrastructure.db.catalogue_repositories import (
    SqlAlchemyCategoryRepository,
)
from marketpulse.infrastructure.db.ops_repositories import SqlAlchemyOpsReader
from marketpulse.infrastructure.db.repositories import (
    SqlAlchemyMembershipRepository,
    SqlAlchemyOrganizationRepository,
    SqlAlchemyUserRepository,
)
from marketpulse.infrastructure.db.session import (
    DatabaseSessionManager,
    set_tenant_context,
)

pytestmark = pytest.mark.integration


def _provision(mgr: DatabaseSessionManager, slug: str, display: str) -> TenantContext:
    session = mgr.session_factory()
    try:
        with session.begin():
            provisioning = TenantProvisioningService(
                SqlAlchemyOrganizationRepository(session),
                SqlAlchemyUserRepository(session),
                SqlAlchemyMembershipRepository(session),
                AuditService(SqlAlchemyAuditWriter(session)),
                SystemClock(),
            )
            org = provisioning.create_organization(
                slug=slug,
                display_name=display,
                default_market="US",
                timezone="UTC",
                base_currency="USD",
            )
            user = provisioning.create_user(email=f"{slug}@p13.test", password="pw-p13")
            provisioning.add_membership(organization_id=org.id, user_id=user.id, role=Role.OWNER)
            return TenantContext(organization_id=org.id, user_id=user.id)
    finally:
        session.close()


def _cleanup(mgr: DatabaseSessionManager, slug: str) -> None:
    session = mgr.session_factory()
    try:
        with session.begin():
            session.execute(text("DELETE FROM organizations WHERE slug = :s"), {"s": slug})
    finally:
        session.close()


@pytest.fixture
def ops_tenant(migrated_schema: str):
    """One tenant + a source row with NAIVE timestamps, exactly the shape
    PostgreSQL returns for TIMESTAMP WITHOUT TIME ZONE columns."""
    mgr = DatabaseSessionManager.from_dsn(migrated_schema)
    suffix = uuid.uuid4().hex[:8]
    slug = f"p13-ops-{suffix}"
    ctx = _provision(mgr, slug, "Ops naive timestamps")
    session = mgr.session_factory()
    try:
        with session.begin():
            set_tenant_context(session, ctx)
            session.execute(
                text(
                    "INSERT INTO sources (id, organization_id, name, source_type, "
                    "is_customer_owned, status, last_sync_ok_at, next_sync_at, "
                    "sync_failure_streak, created_at, updated_at) VALUES "
                    "(:id, :org, 'Naive store', 'api', true, 'approved', :synced, "
                    ":next, 0, now(), now())"
                ),
                {
                    "id": uuid.uuid4(),
                    "org": ctx.organization_id,
                    "synced": datetime(2026, 12, 10, 10, 0, 0),  # NAIVE
                    "next": datetime(2026, 12, 10, 12, 0, 0),  # NAIVE
                },
            )
            session.execute(
                text(
                    "INSERT INTO scheduler_leases (name, owner, lease_until) "
                    "VALUES ('collection-loop', 'worker-1', :until) "
                    "ON CONFLICT (name) DO UPDATE SET lease_until = EXCLUDED.lease_until"
                ),
                {"until": datetime(2026, 12, 10, 23, 0, 0)},  # NAIVE
            )
    finally:
        session.close()
    yield ctx, mgr
    _cleanup(mgr, slug)


class TestOpsOverviewLive:
    def test_monitoring_overview_with_naive_db_timestamps(self, ops_tenant) -> None:
        """The v9.8 crash: naive last_sync_ok_at / next_sync_at / lease_until
        compared against the UTC-aware clock raised TypeError."""
        ctx, mgr = ops_tenant
        session = mgr.session_factory()
        try:
            with session.begin():
                set_tenant_context(session, ctx)
                snapshot = OpsService(
                    ops=SqlAlchemyOpsReader(session),
                    usage=None,
                    clock=SystemClock(),
                ).overview(ctx)
        finally:
            session.close()
        assert snapshot.sources_total == 1
        assert snapshot.sources_never_synced == 0
        assert snapshot.sources_failing == 0
        # the naive timestamps were normalized, not crashed on
        assert snapshot.runs_by_status == {}
        assert any(lease.name == "collection-loop" for lease in snapshot.leases)


class TestCategorySchemaUpdateLive:
    def test_schema_update_is_an_update_not_a_pk_violation(
        self, migrated_schema: str
    ) -> None:
        """PATCH /categories/{id} was a guaranteed 500 (UniqueViolation on
        pk_category_definitions) before the v9.8 upsert fix."""
        mgr = DatabaseSessionManager.from_dsn(migrated_schema)
        suffix = uuid.uuid4().hex[:8]
        slug = f"p13-cat-{suffix}"
        ctx = _provision(mgr, slug, "Category upsert regression")
        session = mgr.session_factory()
        try:
            with session.begin():
                set_tenant_context(session, ctx)
                service = CatalogueService(
                    categories=SqlAlchemyCategoryRepository(session),
                    sources=SqlAlchemySourceRepoStub(),
                    products=SqlAlchemyProductRepoStub(),
                    audit=AuditService(SqlAlchemyAuditWriter(session)),
                    clock=SystemClock(),
                )
                created = service.create_category(
                    ctx=ctx,
                    slug=f"regress-{suffix}",
                    display_name="Regression category",
                    attributes_schema={"brand": {"type": "string", "label": "Brand"}},
                    required=[],
                )
                updated = service.update_category(
                    ctx=ctx,
                    category_id=created.id,
                    attributes_schema={"brand": {"type": "string", "label": "Brand"}},
                    required=["brand"],
                )
                assert updated.schema_version == created.schema_version + 1
        finally:
            session.close()
        _cleanup(mgr, slug)


class SqlAlchemySourceRepoStub:
    """create_category/update_category never touch sources; a stub keeps the
    constructor satisfied without pulling the real dependency graph."""

    def __getattr__(self, name):  # noqa: ANN204
        raise AssertionError(f"sources repository should not be used here ({name})")


class SqlAlchemyProductRepoStub:
    def __getattr__(self, name):  # noqa: ANN204
        raise AssertionError(f"products repository should not be used here ({name})")
