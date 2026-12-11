"""Integration test: the CSV import slice against live Neon (Phase 4 gate).

Proves on a real PostgreSQL: the 0004 migration (tables + RLS + grants), the
upload → preview → commit flow end to end under the application role, the
idempotency rule (same file + mapping = duplicate, NO new observations, 8.4),
rejected rows inspectable as persisted rows, prior observations remaining
(append-only), tenant isolation on the new tables, and the INSERT-only grants
denying UPDATE/DELETE at the permission level.

    MP_DATABASE_URL=... MP_DATABASE_DIRECT_URL=... uv run pytest -m integration \
        tests/integration/test_import_live.py
"""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from sqlalchemy import text

from marketpulse.application.services.audit import AuditService
from marketpulse.application.services.catalogue import CatalogueService
from marketpulse.application.services.fixtures import FixtureImportService
from marketpulse.application.services.imports import ImportService
from marketpulse.core.clock import SystemClock
from marketpulse.core.errors import AppError
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.csv_import import ColumnMapping
from marketpulse.infrastructure.connectors.csv_connector import CsvConnector
from marketpulse.infrastructure.db.audit import SqlAlchemyAuditWriter
from marketpulse.infrastructure.db.catalogue_repositories import (
    SqlAlchemyCategoryRepository,
    SqlAlchemyProductRepository,
    SqlAlchemySourceRepository,
)
from marketpulse.infrastructure.db.import_repositories import (
    SqlAlchemyCollectionRunRepository,
    SqlAlchemyEvidenceRepository,
)
from marketpulse.infrastructure.db.session import DatabaseSessionManager, set_tenant_context
from marketpulse.infrastructure.storage.local_evidence import LocalEvidenceStorage
from tests.fixtures_config import LAPTOP_CONFIG

pytestmark = pytest.mark.integration

MAPPING = {
    "display_name": "Product Name",
    "brand": "Brand",
    "canonical_model": "Model",
    "external_id": "SKU",
    "price": "Price",
    "currency": "Currency",
    "availability": "Availability",
    "attributes.ram_gb": "RAM (GB)",
    "attributes.storage_gb": "Storage (GB)",
    "attributes.screen_inches": "Screen (in)",
    "attributes.processor_family": "CPU",
}

LAPTOP_CSV = (
    "Product Name,Brand,Model,SKU,Price,Currency,Availability,"
    "RAM (GB),Storage (GB),Screen (in),CPU\n"
    "NexaBook Pro 15,Nexa,NexaBook Pro 15,NB-PRO-15,1299.99,USD,in_stock,16,512,15.6,intel\n"
    "Aero Slim 14,Aero,Aero Slim 14,AERO-14,899.50,EUR,out_of_stock,8,256,14,amd\n"
)


def _connector() -> CsvConnector:
    return CsvConnector(ColumnMapping(fields=dict(MAPPING)))


def _catalogue(session, clock) -> CatalogueService:
    return CatalogueService(
        categories=SqlAlchemyCategoryRepository(session),
        sources=SqlAlchemySourceRepository(session),
        products=SqlAlchemyProductRepository(session),
        audit=AuditService(SqlAlchemyAuditWriter(session)),
        clock=clock,
    )


def _imports(session, storage) -> ImportService:
    return ImportService(
        evidence=SqlAlchemyEvidenceRepository(session),
        runs=SqlAlchemyCollectionRunRepository(session),
        storage=storage,
        fixtures=FixtureImportService(
            categories=SqlAlchemyCategoryRepository(session),
            sources=SqlAlchemySourceRepository(session),
            products=SqlAlchemyProductRepository(session),
        ),
        sources=SqlAlchemySourceRepository(session),
        categories=SqlAlchemyCategoryRepository(session),
        audit=AuditService(SqlAlchemyAuditWriter(session)),
        clock=SystemClock(),
        max_upload_bytes=1024 * 1024,
        max_rows=100,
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


def test_import_end_to_end_rls_idempotency_and_row_report(
    migrated_schema: str, app_role_dsn: str, tmp_path: Path
) -> None:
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
                for org_id, slug in ((org_a, "rls-imp-a"), (org_b, "rls-imp-b")):
                    session.execute(
                        text(
                            "INSERT INTO organizations (id, slug, display_name, default_market,"
                            " timezone, base_currency, is_demo, created_at, updated_at)"
                            " VALUES (:id, :slug, :name, NULL, 'UTC', 'USD', false, now(), now())"
                        ),
                        {"id": org_id, "slug": slug, "name": f"RLS Imp {slug}"},
                    )
                session.execute(
                    text("INSERT INTO users (id, email, password_hash) VALUES (:id, :email, '!')"),
                    {"id": owner_a, "email": f"owner-{owner_a}@import.test"},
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
        ctx_b = TenantContext(organization_id=org_b, user_id=uuid.uuid4())
        clock = SystemClock()
        storage = LocalEvidenceStorage(tmp_path / "evidence")

        # --- 1) configuration only: category + source ---
        def _setup(session):
            catalogue = _catalogue(session, clock)
            catalogue.create_category(
                ctx=ctx_a,
                slug=LAPTOP_CONFIG["slug"],
                display_name=LAPTOP_CONFIG["display_name"],
                attributes_schema=LAPTOP_CONFIG["attributes_schema"],
                required=LAPTOP_CONFIG["required"],
            )
            source = catalogue.create_source(ctx=ctx_a, name="Feed CSV", source_type="csv")
            return source.id

        source_id = _run_in_tenant(app_mgr.session_factory, ctx_a, _setup)

        # --- 2) upload → preview → commit: a real CSV updates the catalogue ---
        def _upload(session):
            return _imports(session, storage).upload(
                ctx_a,
                source_id=source_id,
                filename="feed.csv",
                content_type="text/csv",
                data=LAPTOP_CSV.encode(),
            )

        upload = _run_in_tenant(app_mgr.session_factory, ctx_a, _upload)
        assert upload.row_count == 2
        assert upload.columns[0] == "Product Name"

        def _preview(session):
            return _imports(session, storage).preview(
                ctx_a,
                source_id=source_id,
                evidence_id=upload.evidence_id,
                category_slug="laptops",
                mapping=ColumnMapping(fields=dict(MAPPING)),
                connector=_connector(),
            )

        preview = _run_in_tenant(app_mgr.session_factory, ctx_a, _preview)
        assert preview.accepted == 2
        assert preview.samples[0].price == "1299.99"

        def _commit(session):
            return _imports(session, storage).commit(
                ctx_a,
                source_id=source_id,
                evidence_id=upload.evidence_id,
                category_slug="laptops",
                mapping=ColumnMapping(fields=dict(MAPPING)),
                connector=_connector(),
            )

        first = _run_in_tenant(app_mgr.session_factory, ctx_a, _commit)
        assert first.status == "committed" and first.accepted == 2

        def _counts(session):
            products = SqlAlchemyProductRepository(session)
            return (
                products.count_for_organization(org_a),
                products.list_observations(first.product_ids[0], org_a),
            )

        product_count, history = _run_in_tenant(app_mgr.session_factory, ctx_a, _counts)
        assert product_count == 2  # a real CSV upload changed the catalogue
        assert len(history) == 1

        # --- 3) re-commit the SAME file + mapping: IDEMPOTENT (blueprint 8.4) ---
        second = _run_in_tenant(app_mgr.session_factory, ctx_a, _commit)
        assert second.status == "duplicate"
        assert second.run_id == first.run_id

        product_count, history = _run_in_tenant(app_mgr.session_factory, ctx_a, _counts)
        assert product_count == 2
        assert len(history) == 1  # no duplicate observation was created

        # --- 4) a CHANGED file creates a new batch; prior observations remain ---
        changed = LAPTOP_CSV.replace("1299.99", "1249.00")

        def _upload_changed(session):
            return _imports(session, storage).upload(
                ctx_a,
                source_id=source_id,
                filename="feed.csv",
                content_type="text/csv",
                data=changed.encode(),
            )

        upload2 = _run_in_tenant(app_mgr.session_factory, ctx_a, _upload_changed)
        third = _run_in_tenant(
            app_mgr.session_factory,
            ctx_a,
            lambda s: _imports(s, storage).commit(
                ctx_a,
                source_id=source_id,
                evidence_id=upload2.evidence_id,
                category_slug="laptops",
                mapping=ColumnMapping(fields=dict(MAPPING)),
                connector=_connector(),
            ),
        )
        assert third.status == "committed" and third.run_id != first.run_id
        _, history = _run_in_tenant(app_mgr.session_factory, ctx_a, _counts)
        assert len(history) == 2  # append-only: the old price observation remains
        assert [o.price for o in history] == ["1249.00", "1299.99"]

        # --- 5) rejected rows are persisted and inspectable ---
        messy = LAPTOP_CSV.replace(",in_stock,", ",vanished,", 1)

        def _upload_messy(session):
            return _imports(session, storage).upload(
                ctx_a,
                source_id=source_id,
                filename="messy.csv",
                content_type="text/csv",
                data=messy.encode(),
            )

        upload3 = _run_in_tenant(app_mgr.session_factory, ctx_a, _upload_messy)
        fourth = _run_in_tenant(
            app_mgr.session_factory,
            ctx_a,
            lambda s: _imports(s, storage).commit(
                ctx_a,
                source_id=source_id,
                evidence_id=upload3.evidence_id,
                category_slug="laptops",
                mapping=ColumnMapping(fields=dict(MAPPING)),
                connector=_connector(),
            ),
        )
        assert fourth.status == "committed"
        assert fourth.accepted == 1 and len(fourth.rejected) == 1

        def _rejected(session):
            return SqlAlchemyCollectionRunRepository(session).list_items(
                fourth.run_id, org_a, status="rejected"
            )

        rejected_items = _run_in_tenant(app_mgr.session_factory, ctx_a, _rejected)
        assert len(rejected_items) == 1
        assert rejected_items[0].row_index == 0
        assert "availability" in (rejected_items[0].error_reason or "")

        # --- 6) RLS on the NEW tables: org B sees NOTHING of org A's imports ---
        def _org_b_view(session):
            runs = SqlAlchemyCollectionRunRepository(session)
            evidence = SqlAlchemyEvidenceRepository(session)
            return (
                runs.list_for_organization(org_b),
                runs.get(first.run_id, org_b),
                runs.list_items(first.run_id, org_b),
                evidence.get(upload.evidence_id, org_b),
            )

        runs_b, run_b, items_b, evidence_b = _run_in_tenant(
            app_mgr.session_factory, ctx_b, _org_b_view
        )
        assert runs_b == [] and run_b is None and items_b == [] and evidence_b is None

        # --- 7) the cross-tenant negative through the SERVICE (404, not empty) ---
        with pytest.raises(AppError) as err:
            _run_in_tenant(
                app_mgr.session_factory,
                ctx_b,
                lambda s: _imports(s, storage).get_run(ctx_b, first.run_id),
            )
        assert err.value.status_code == 404

        # --- 8) evidence + items are INSERT-only at the GRANT level ---
        session = app_mgr.session_factory()
        try:
            with pytest.raises(Exception, match="permission denied"), session.begin():
                set_tenant_context(session, ctx_a)
                session.execute(
                    text("UPDATE evidence_items SET size_bytes = 0 WHERE organization_id = :org"),
                    {"org": str(org_a)},
                )
            with pytest.raises(Exception, match="permission denied"), session.begin():
                set_tenant_context(session, ctx_a)
                session.execute(
                    text("DELETE FROM collection_run_items WHERE organization_id = :org"),
                    {"org": str(org_a)},
                )
            with pytest.raises(Exception, match="permission denied"), session.begin():
                set_tenant_context(session, ctx_a)
                session.execute(
                    text(
                        "UPDATE collection_run_items SET status = 'accepted'"
                        " WHERE organization_id = :org"
                    ),
                    {"org": str(org_a)},
                )
        finally:
            session.close()
    finally:
        # Cleanup cascades: orgs take sources/evidence/runs/items with them; the
        # bootstrap user is global and is deleted explicitly (rerun-safe).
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
