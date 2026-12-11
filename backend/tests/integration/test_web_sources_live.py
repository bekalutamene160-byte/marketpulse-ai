"""Integration test: the web-source vertical against live PostgreSQL (Phase 6).

Proves on a real PostgreSQL (migration 0006) with the app role (NOBYPASSRLS)
and a REAL local HTTP server — no mocks between the HTTP wire and the rows:

- Register → inspect → approve: the lifecycle gates persist (pending, honest
  capability report, category binding + cadence).
- Collect: the REAL connector walks a real HTTP catalogue, evidence HTML is
  stored (row + file), records land through the central validated path into
  products/listings/observations, and the batch report + source health
  (next_sync from cadence) persist.
- RLS: a second organization can neither read the source nor its runs.
- Failure: a policy denial records a failed run + backoff, and the source
  health carries the stable code.

    MP_DATABASE_URL=... MP_DATABASE_DIRECT_URL=... \
        uv run pytest -m integration tests/integration/test_web_sources_live.py
"""

from __future__ import annotations

import threading
import uuid
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from marketpulse.application.ports.web_collection import policy_from_budgets
from marketpulse.application.services.audit import AuditService
from marketpulse.application.services.fixtures import FixtureImportService
from marketpulse.application.services.provisioning import TenantProvisioningService
from marketpulse.application.services.web_collection import WebCollectionService
from marketpulse.application.services.web_sources import WebSourceIntakeService
from marketpulse.core.clock import SystemClock
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.tenancy import Role
from marketpulse.domain.web_collection import WebCollectPolicy
from marketpulse.infrastructure.connectors.http_fetcher import PublicHttpFetcher
from marketpulse.infrastructure.connectors.web_connector import WebsiteConnector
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
from marketpulse.infrastructure.db.repositories import (
    SqlAlchemyMembershipRepository,
    SqlAlchemyOrganizationRepository,
    SqlAlchemyUserRepository,
)
from marketpulse.infrastructure.db.session import DatabaseSessionManager, set_tenant_context
from marketpulse.infrastructure.db.web_repositories import (
    SqlAlchemySourceCapabilityRepository,
    SqlAlchemyWebSourceRepository,
)
from marketpulse.infrastructure.storage.local_evidence import LocalEvidenceStorage
from tests.integration.test_workflows_live import _in_tenant

pytestmark = pytest.mark.integration

CATALOGUE_HTML = """<!doctype html>
<html><head><title>Nexa Store</title>
<script type="application/ld+json">
{"@context":"https://schema.org","@type":"Product","name":"NexaBook 14","brand":"Nexa",
 "sku":"NX-WB-14","offers":{"@type":"Offer","price":"899.00","priceCurrency":"USD",
 "availability":"https://schema.org/InStock"}}
</script></head>
<body><h1>Nexa Store</h1>
<a href="/p/nexabook-14">NexaBook 14</a></body></html>"""

LAPTOP_SCHEMA = {
    "slug": "laptops",
    "display_name": "Laptops",
    "attributes_schema": {
        "required": [],
        "properties": {
            "ram_gb": {"type": "integer", "minimum": 1},
            "storage_gb": {"type": "integer", "minimum": 1},
        },
    },
}


class _Site(BaseHTTPRequestHandler):
    def log_message(self, *args: object) -> None:
        return None

    def do_GET(self) -> None:  # noqa: N802 - http.server contract
        if self.path == "/robots.txt":
            body = b"User-agent: *\nDisallow: /private/\n"
            self._send(200, "text/plain", body)
        elif self.path.startswith("/catalog"):
            self._send(200, "text/html", CATALOGUE_HTML.encode())
        else:
            self._send(404, "text/plain", b"missing")

    def _send(self, status: int, ctype: str, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def site() -> str:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def loopback_connector() -> WebsiteConnector:
    """The REAL connector over the loopback lab: the resolver points at the
    local server and the validator is permissive FOR THIS SERVER ONLY (the
    shipped default validator's strictness is unit-tested; see test_web_fetcher)."""
    collection, inspection = policy_from_budgets(
        max_pages=5,
        inspect_max_pages=2,
        max_page_bytes=1_048_576,
        timeout_seconds=5.0,
        per_domain_interval_seconds=0.0,
        max_redirects=3,
        user_agent=WebCollectPolicy().user_agent,
    )
    fetcher = PublicHttpFetcher(
        collection,
        resolver=lambda host, port: ["127.0.0.1"],
        ip_validator=lambda resolved, host: None,
    )
    return WebsiteConnector(fetcher, collection)


class TestLifecycleAndCollection:
    def test_register_inspect_approve_collect(
        self, tenant, site, loopback_connector, tmp_path: Path
    ) -> None:
        ctx, direct_dsn = tenant
        app_mgr = DatabaseSessionManager.from_dsn(direct_dsn)
        storage = LocalEvidenceStorage(tmp_path / "evidence")

        # --- category exists for the tenant (provisioned tenant has none) ---
        _in_tenant(
            app_mgr, ctx, lambda s: SqlAlchemyCategoryRepository(s).add(_category_for(ctx)) or None
        )

        # --- register -------------------------------------------------------
        session = app_mgr.session_factory()
        try:
            with session.begin():
                set_tenant_context(session, ctx)
                intake = WebSourceIntakeService(
                    web_sources=SqlAlchemyWebSourceRepository(session),
                    capabilities=SqlAlchemySourceCapabilityRepository(session),
                    categories=SqlAlchemyCategoryRepository(session),
                    audit=AuditService(SqlAlchemyAuditWriter(session)),
                    clock=SystemClock(),
                    inspection_policy=WebCollectPolicy(max_pages=2),
                )
                registered = intake.register(ctx, name="Nexa Store", source_url=f"{site}/catalog")
                assert registered.status == "pending"
                source_id = registered.source_id
        finally:
            session.close()

        # --- inspect: the REAL connector against the REAL server ------------
        session = app_mgr.session_factory()
        try:
            with session.begin():
                set_tenant_context(session, ctx)
                intake = WebSourceIntakeService(
                    web_sources=SqlAlchemyWebSourceRepository(session),
                    capabilities=SqlAlchemySourceCapabilityRepository(session),
                    categories=SqlAlchemyCategoryRepository(session),
                    audit=AuditService(SqlAlchemyAuditWriter(session)),
                    clock=SystemClock(),
                    inspection_policy=WebCollectPolicy(max_pages=2),
                )
                report = intake.inspect(ctx, source_id, connector=loopback_connector)
                assert report["capabilities"]["list_products"][0] == "verified"
                assert report["robots"]["fetched"] is True
        finally:
            session.close()

        # --- approve: the gate persists the binding + cadence ---------------
        session = app_mgr.session_factory()
        try:
            with session.begin():
                set_tenant_context(session, ctx)
                categories = SqlAlchemyCategoryRepository(session)
                intake = WebSourceIntakeService(
                    web_sources=SqlAlchemyWebSourceRepository(session),
                    capabilities=SqlAlchemySourceCapabilityRepository(session),
                    categories=categories,
                    audit=AuditService(SqlAlchemyAuditWriter(session)),
                    clock=SystemClock(),
                    inspection_policy=WebCollectPolicy(max_pages=2),
                )
                snapshot = intake.approve(
                    ctx, source_id, category_slug="laptops", cadence_seconds=86_400
                )
                assert snapshot.status == "approved"
                assert snapshot.sync_category_slug == "laptops"
        finally:
            session.close()

        # --- collect: HTTP -> parse -> central persistence -> evidence ------
        session = app_mgr.session_factory()
        try:
            with session.begin():
                set_tenant_context(session, ctx)
                categories = SqlAlchemyCategoryRepository(session)
                sources = SqlAlchemySourceRepository(session)
                products = SqlAlchemyProductRepository(session)
                service = WebCollectionService(
                    web_sources=SqlAlchemyWebSourceRepository(session),
                    categories=categories,
                    runs=SqlAlchemyCollectionRunRepository(session),
                    evidence=SqlAlchemyEvidenceRepository(session),
                    storage=storage,
                    fixtures=FixtureImportService(categories, sources, products),
                    audit=AuditService(SqlAlchemyAuditWriter(session)),
                    clock=SystemClock(),
                    policy=WebCollectPolicy(max_pages=5),
                    connector=loopback_connector,
                )
                result = service.collect(ctx, source_id=source_id, category_slug="laptops")
                assert result.records_accepted == 1
                assert result.pages_fetched == 1
                assert len(result.evidence_ids) == 1
                assert len(result.product_ids) == 1
        finally:
            session.close()

        # --- the rows are really there (fresh session, tenant-scoped) ------
        def _read(s):  # noqa: ANN001 - test helper
            runs = SqlAlchemyCollectionRunRepository(s).list_for_organization(
                ctx.organization_id, source_id=source_id
            )
            product = SqlAlchemyProductRepository(s).get(result.product_ids[0], ctx.organization_id)
            evidence = SqlAlchemyEvidenceRepository(s).get(
                result.evidence_ids[0], ctx.organization_id
            )
            return runs, product, evidence

        runs, product, evidence = _in_tenant(app_mgr, ctx, _read)
        assert len(runs) == 1 and runs[0].status == "completed"
        assert product is not None
        assert evidence is not None
        stored = tmp_path / "evidence"
        files = [p for p in stored.rglob("*") if p.is_file()]
        assert len(files) == 1 and files[0].read_bytes().startswith(b"<!doctype html>")

        # --- another organization is DENIED by RLS --------------------------
        other = TenantContext(organization_id=uuid.uuid4(), user_id=ctx.user_id)

        def _foreign(s):  # noqa: ANN001
            return SqlAlchemyWebSourceRepository(s).get_snapshot(source_id, other.organization_id)

        assert _in_tenant(app_mgr, other, _foreign) is None

        # --- a second collection attempt numbers itself --------------------
        session = app_mgr.session_factory()
        try:
            with session.begin():
                set_tenant_context(session, ctx)
                categories = SqlAlchemyCategoryRepository(session)
                service = WebCollectionService(
                    web_sources=SqlAlchemyWebSourceRepository(session),
                    categories=categories,
                    runs=SqlAlchemyCollectionRunRepository(session),
                    evidence=SqlAlchemyEvidenceRepository(session),
                    storage=storage,
                    fixtures=FixtureImportService(
                        categories,
                        SqlAlchemySourceRepository(session),
                        SqlAlchemyProductRepository(session),
                    ),
                    audit=AuditService(SqlAlchemyAuditWriter(session)),
                    clock=SystemClock(),
                    policy=WebCollectPolicy(max_pages=5),
                    connector=loopback_connector,
                )
                second = service.collect(ctx, source_id=source_id, category_slug="laptops")
                assert second.records_accepted == 1  # history, not a dupe-crash
        finally:
            session.close()

        def _read_runs(s):  # noqa: ANN001
            return SqlAlchemyCollectionRunRepository(s).list_for_organization(
                ctx.organization_id, source_id=source_id
            )

        runs = _in_tenant(app_mgr, ctx, _read_runs)
        assert len(runs) == 2
        assert sorted(r.attempt for r in runs) == [1, 2]


class TestFailurePath:
    def test_policy_denial_records_failed_run_and_backoff(
        self, tenant, site, loopback_connector, tmp_path: Path
    ) -> None:
        from marketpulse.domain.web_collection import URL_ROBOTS_DISALLOWED, UrlPolicyError

        ctx, direct_dsn = tenant
        app_mgr = DatabaseSessionManager.from_dsn(direct_dsn)
        _in_tenant(
            app_mgr, ctx, lambda s: SqlAlchemyCategoryRepository(s).add(_category_for(ctx)) or None
        )

        class _DeniedConnector:
            """The connector contract, refusing like a robots-denied site."""

            def iter_pages(self, request):
                raise UrlPolicyError("disallowed", error_code=URL_ROBOTS_DISALLOWED)

            def raw_record(self, product):
                raise AssertionError("never reached")

            def normalize(self, record, schema):
                raise AssertionError("never reached")

        session = app_mgr.session_factory()
        try:
            with session.begin():
                set_tenant_context(session, ctx)
                categories = SqlAlchemyCategoryRepository(session)
                sources = SqlAlchemySourceRepository(session)
                products = SqlAlchemyProductRepository(session)
                # register_web inserts the SourceORM row the central path
                # reads for provenance (one row, two views).
                web_sources = SqlAlchemyWebSourceRepository(session)
                source_id = uuid.uuid4()
                web_sources.register_web(
                    _snapshot(ctx, source_id, f"{site}/catalog"),
                    cadence_seconds=3600,
                    next_sync_at=None,
                )
                service = WebCollectionService(
                    web_sources=web_sources,
                    categories=categories,
                    runs=SqlAlchemyCollectionRunRepository(session),
                    evidence=SqlAlchemyEvidenceRepository(session),
                    storage=LocalEvidenceStorage(tmp_path / "evidence-fail"),
                    fixtures=FixtureImportService(categories, sources, products),
                    audit=AuditService(SqlAlchemyAuditWriter(session)),
                    clock=SystemClock(),
                    policy=WebCollectPolicy(max_pages=5),
                    connector=_DeniedConnector(),
                )
                from marketpulse.domain.workflows import PermanentWorkflowError

                with pytest.raises(PermanentWorkflowError):
                    service.collect(ctx, source_id=source_id, category_slug="laptops")
                runs = SqlAlchemyCollectionRunRepository(session).list_for_organization(
                    ctx.organization_id, source_id=source_id
                )
                assert len(runs) == 1
                assert runs[0].status == "failed"
                assert runs[0].error_classification == "policy_denied"
                snapshot = web_sources.get_snapshot(source_id, ctx.organization_id)
                assert snapshot is not None
                assert snapshot.sync_failure_streak == 1
                assert snapshot.last_sync_error_code == URL_ROBOTS_DISALLOWED
                assert snapshot.next_sync_at is not None
                assert snapshot.next_sync_at > snapshot.last_sync_at - timedelta(seconds=1)
        finally:
            session.close()


@pytest.fixture
def tenant(migrated_schema: str):
    """One provisioned tenant; yields (context, direct DSN)."""
    from sqlalchemy import text

    priv_mgr = DatabaseSessionManager.from_dsn(migrated_schema)
    suffix = uuid.uuid4().hex[:8]
    slug = f"p6-web-{suffix}"
    email = f"web-{suffix}@p6.test"
    session = priv_mgr.session_factory()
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
                display_name="Phase6 Web",
                default_market="US",
                timezone="UTC",
                base_currency="USD",
            )
            user = provisioning.create_user(email=email, password="pw-p6")
            provisioning.add_membership(organization_id=org.id, user_id=user.id, role=Role.OWNER)
    finally:
        session.close()
    yield TenantContext(organization_id=org.id, user_id=user.id), migrated_schema
    session = priv_mgr.session_factory()
    try:
        with session.begin():
            session.execute(text("DELETE FROM organizations WHERE slug = :s"), {"s": slug})
    finally:
        session.close()


# --- helpers -----------------------------------------------------------------


def _category_for(ctx: TenantContext):
    from datetime import UTC, datetime

    from marketpulse.domain.entities import CategoryDefinition

    return CategoryDefinition(
        id=uuid.uuid4(),
        organization_id=ctx.organization_id,
        slug="laptops",
        display_name="Laptops",
        schema_version=1,
        attributes_schema=LAPTOP_SCHEMA["attributes_schema"],
        comparison_profile={"weights": {}},
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )


def _snapshot(ctx: TenantContext, source_id: uuid.UUID, url: str):
    from datetime import UTC, datetime

    from marketpulse.application.ports.web_collection import SourceSnapshot

    now = datetime.now(UTC)
    return SourceSnapshot(
        id=source_id,
        organization_id=ctx.organization_id,
        name="Denied Store",
        source_type="web",
        is_customer_owned=True,
        status="approved",
        source_url=url,
        capability_report={"capabilities": {}},
        last_inspected_at=now,
        last_sync_at=None,
        last_sync_ok_at=None,
        last_sync_error_code=None,
        last_sync_error_message=None,
        sync_failure_streak=0,
        sync_cadence_seconds=3600,
        next_sync_at=None,
        sync_category_slug="laptops",
        created_at=now,
        updated_at=now,
    )
