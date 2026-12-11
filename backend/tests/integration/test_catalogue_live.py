"""Integration test: the catalogue slice against live Neon (Phase 3 gate).

Proves on a real PostgreSQL: the 0003 migration (tables + RLS + grants), the
catalogue services end to end under the application role, tenant isolation by
row-level security (a second org sees nothing), and the append-only observation
history (UPDATE is DENIED at the grant level, not just by convention).

    MP_DATABASE_URL=... MP_DATABASE_DIRECT_URL=... uv run pytest -m integration \
        tests/integration/test_catalogue_live.py
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from marketpulse.application.services.audit import AuditService
from marketpulse.application.services.catalogue import CatalogueService
from marketpulse.application.services.fixtures import FixtureImportService
from marketpulse.core.clock import SystemClock
from marketpulse.core.errors import AppError
from marketpulse.core.tenancy import TenantContext
from marketpulse.infrastructure.db.audit import SqlAlchemyAuditWriter
from marketpulse.infrastructure.db.catalogue_repositories import (
    SqlAlchemyCategoryRepository,
    SqlAlchemyProductRepository,
    SqlAlchemySourceRepository,
)
from marketpulse.infrastructure.db.session import DatabaseSessionManager, set_tenant_context
from tests.fixtures_config import (
    LAPTOP_CONFIG,
    LAPTOP_RECORDS,
    MONITOR_CONFIG,
    MONITOR_RECORDS,
    SMARTPHONE_CONFIG,
    SMARTPHONE_RECORDS,
)

pytestmark = pytest.mark.integration


def _service(session, clock) -> CatalogueService:
    return CatalogueService(
        categories=SqlAlchemyCategoryRepository(session),
        sources=SqlAlchemySourceRepository(session),
        products=SqlAlchemyProductRepository(session),
        audit=AuditService(SqlAlchemyAuditWriter(session)),
        clock=clock,
    )


def _run_in_tenant(session_factory, ctx: TenantContext, fn):
    """Open one tx, set BOTH GUCs (tenant + user), run fn(session), commit."""
    session = session_factory()
    try:
        with session.begin():
            set_tenant_context(session, ctx)
            return fn(session)
    finally:
        session.close()


def test_catalogue_end_to_end_rls_and_append_only(migrated_schema: str, app_role_dsn: str) -> None:
    priv_mgr = DatabaseSessionManager.from_dsn(migrated_schema, pool_size=2, max_overflow=0)
    app_mgr = DatabaseSessionManager.from_dsn(app_role_dsn, pool_size=2, max_overflow=0)
    org_a = uuid.uuid4()
    org_b = uuid.uuid4()
    owner_a = uuid.uuid4()
    try:
        # --- 0) two tenants + an owner membership for org A (privileged bootstrap) ---
        session = priv_mgr.session_factory()
        try:
            with session.begin():
                for org_id, slug in ((org_a, "rls-cat-a"), (org_b, "rls-cat-b")):
                    session.execute(
                        text(
                            "INSERT INTO organizations (id, slug, display_name, default_market,"
                            " timezone, base_currency, is_demo, created_at, updated_at)"
                            " VALUES (:id, :slug, :name, NULL, 'UTC', 'USD', false, now(), now())"
                        ),
                        {"id": org_id, "slug": slug, "name": f"RLS Cat {slug}"},
                    )
                # memberships.user_id is a NOT NULL FK to users.id, so the owner row
                # must exist before the membership (test_tenant_isolation proves the
                # same ordering). password_hash is a placeholder: nothing logs in here.
                session.execute(
                    text("INSERT INTO users (id, email, password_hash) VALUES (:id, :email, '!')"),
                    {"id": owner_a, "email": f"owner-{owner_a}@catalogue.test"},
                )
                session.execute(
                    text(
                        "INSERT INTO memberships (id, organization_id, user_id, role, status,"
                        " created_at) VALUES (:id, :org, :user, 'owner', 'active', now())"
                    ),
                    {"id": uuid.uuid4(), "org": org_a, "user": owner_a},
                )
        finally:
            session.close()

        ctx_a = TenantContext(organization_id=org_a, user_id=owner_a)
        clock = SystemClock()

        # --- 1) config-only: three categories + fixture import under the app role ---
        def _import_all(session):
            catalogue = _service(session, clock)
            fixtures = FixtureImportService(
                categories=SqlAlchemyCategoryRepository(session),
                sources=SqlAlchemySourceRepository(session),
                products=SqlAlchemyProductRepository(session),
            )
            created = {}
            for config in (LAPTOP_CONFIG, SMARTPHONE_CONFIG, MONITOR_CONFIG):
                created[config["slug"]] = catalogue.create_category(
                    ctx=ctx_a,
                    slug=config["slug"],
                    display_name=config["display_name"],
                    attributes_schema=config["attributes_schema"],
                    required=config["required"],
                )
            results = {
                "laptops": fixtures.import_records(
                    ctx=ctx_a,
                    category_slug="laptops",
                    source_name="Live CSV",
                    records=LAPTOP_RECORDS,
                ),
                "smartphones": fixtures.import_records(
                    ctx=ctx_a,
                    category_slug="smartphones",
                    source_name="Live CSV",
                    records=SMARTPHONE_RECORDS,
                ),
                "monitors": fixtures.import_records(
                    ctx=ctx_a,
                    category_slug="monitors",
                    source_name="Live CSV",
                    records=MONITOR_RECORDS,
                ),
            }
            return created, results

        created, results = _run_in_tenant(app_mgr.session_factory, ctx_a, _import_all)
        assert all(r.ok for r in results.values())
        assert results["laptops"].accepted == 2
        assert results["monitors"].accepted == 1

        # --- 2) history + projection: a second observation moves the projection ---
        def _second_observation(session):
            catalogue = _service(session, clock)
            product = results["laptops"].product_ids[0]
            source = SqlAlchemySourceRepository(session).list_for_organization(org_a)[0]
            observation = catalogue.record_observation(
                ctx=ctx_a,
                product_id=product,
                source_id=source.id,
                capture_method="manual",
                price="1249.00",
                currency="USD",
                availability="in_stock",
            )
            history = catalogue.list_history(ctx_a, product)
            return product, observation, history

        product_id, observation, history = _run_in_tenant(
            app_mgr.session_factory, ctx_a, _second_observation
        )
        assert len(history) == 2  # import observation + manual one (append-only)
        assert history[0].price == "1249.00"  # newest first
        assert observation.quality_status == "accepted"

        def _projection(session):
            row = SqlAlchemyProductRepository(session).get(product_id, org_a)
            return row

        projected = _run_in_tenant(app_mgr.session_factory, ctx_a, _projection)
        assert str(projected.current_price) == "1249.00"
        assert projected.current_currency == "USD"

        # --- 3) RLS: org B sees NOTHING of org A's catalogue ---
        ctx_b = TenantContext(organization_id=org_b, user_id=uuid.uuid4())

        def _org_b_view(session):
            products = SqlAlchemyProductRepository(session)
            categories = SqlAlchemyCategoryRepository(session)
            return (
                products.count_for_organization(org_b),
                categories.list_for_organization(org_b),
            )

        count_b, categories_b = _run_in_tenant(app_mgr.session_factory, ctx_b, _org_b_view)
        assert count_b == 0
        assert categories_b == []

        # --- 4) append-only is enforced at the DATABASE: UPDATE is permission-denied ---
        session = app_mgr.session_factory()
        try:
            with pytest.raises(Exception, match="permission denied"), session.begin():
                set_tenant_context(session, ctx_a)
                session.execute(
                    text("UPDATE product_observations SET price = 0 WHERE product_id = :pid"),
                    {"pid": product_id},
                )
        finally:
            session.close()

        # --- 5) DELETE also denied for observations (no grant at all) ---
        session = app_mgr.session_factory()
        try:
            with pytest.raises(Exception, match="permission denied"), session.begin():
                set_tenant_context(session, ctx_a)
                session.execute(
                    text("DELETE FROM product_observations WHERE product_id = :pid"),
                    {"pid": product_id},
                )
        finally:
            session.close()

        # --- 6) future observed_at is refused by the service, not the database ---
        def _future_attempt(session):
            catalogue = _service(session, clock)
            source = SqlAlchemySourceRepository(session).list_for_organization(org_a)[0]
            catalogue.record_observation(
                ctx=ctx_a,
                product_id=product_id,
                source_id=source.id,
                capture_method="manual",
                price=1,
                currency="USD",
                observed_at=datetime.now(UTC) + timedelta(hours=2),
            )

        with pytest.raises(AppError) as err:
            _run_in_tenant(app_mgr.session_factory, ctx_a, _future_attempt)
        assert err.value.status_code == 422
    finally:
        # Cleanup cascades: deleting the orgs removes categories/sources/products/
        # listings/observations; audit events go via the org FK too. The bootstrap
        # user is global (not org-scoped): its membership cascades away with org A,
        # the row itself is deleted explicitly so reruns leave nothing behind.
        session = priv_mgr.session_factory()
        try:
            with session.begin():
                session.execute(
                    text("DELETE FROM organizations WHERE id = ANY(:ids)"),
                    {"ids": [org_a, org_b]},
                )
                session.execute(text("DELETE FROM users WHERE id = :id"), {"id": owner_a})
        finally:
            session.close()
        priv_mgr.dispose()
        app_mgr.dispose()
