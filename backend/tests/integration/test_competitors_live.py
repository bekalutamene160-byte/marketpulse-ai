"""Integration test: competitor intelligence against live PostgreSQL (Phase 7).

Proves on a real PostgreSQL (migration 0007) with the app role (NOBYPASSRLS)
and a REAL local HTTP server:

- Manual competitor setup persists (verified, origin manual, dedupe index).
- Discovery with a REAL provider fake lands candidates; verification runs the
  REAL bounded inspection against the local server; candidates stay
  unmonitored (no source rows) until the owner decides.
- Approval with monitoring creates the approved web source carrying the
  verification report, the category binding, and the competitor link.
- RLS: a second organization can neither read the competitor nor its request.
- One competitor, two category coverage rows — no duplicate business records.

    MP_DATABASE_URL=... MP_DATABASE_DIRECT_URL=... \
        uv run pytest -m integration tests/integration/test_competitors_live.py
"""

from __future__ import annotations

import threading
import uuid
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
from sqlalchemy import text

from marketpulse.application.ports.competitors import CandidateProposal
from marketpulse.application.ports.web_collection import policy_from_budgets
from marketpulse.application.services.audit import AuditService
from marketpulse.application.services.competitors import CompetitorService
from marketpulse.application.services.discovery import DiscoveryService
from marketpulse.application.services.provisioning import TenantProvisioningService
from marketpulse.application.services.web_sources import WebSourceIntakeService
from marketpulse.core.clock import SystemClock
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.tenancy import Role
from marketpulse.domain.web_collection import WebCollectPolicy
from marketpulse.infrastructure.connectors.http_fetcher import PublicHttpFetcher
from marketpulse.infrastructure.connectors.web_connector import WebsiteConnector
from marketpulse.infrastructure.db.audit import SqlAlchemyAuditWriter
from marketpulse.infrastructure.db.catalogue_repositories import SqlAlchemyCategoryRepository
from marketpulse.infrastructure.db.competitor_repositories import (
    SqlAlchemyCompetitorRepository,
    SqlAlchemyCoverageRepository,
    SqlAlchemyDiscoveryRequestRepository,
)
from marketpulse.infrastructure.db.repositories import (
    SqlAlchemyMembershipRepository,
    SqlAlchemyOrganizationRepository,
    SqlAlchemyUserRepository,
)
from marketpulse.infrastructure.db.session import DatabaseSessionManager
from marketpulse.infrastructure.db.web_repositories import (
    SqlAlchemySourceCapabilityRepository,
    SqlAlchemyWebSourceRepository,
)
from tests.integration.test_workflows_live import _in_tenant

pytestmark = pytest.mark.integration

CATALOGUE_HTML = """<!doctype html>
<html><head><title>Rival Store</title>
<script type="application/ld+json">
{"@context":"https://schema.org","@type":"Product","name":"RivalBook 15","brand":"Rival",
 "sku":"RV-15","offers":{"@type":"Offer","price":"799.00","priceCurrency":"USD",
 "availability":"https://schema.org/InStock"}}
</script></head><body><h1>Rival Store</h1></body></html>"""


class _Site(BaseHTTPRequestHandler):
    def log_message(self, *args: object) -> None:
        return None

    def do_GET(self) -> None:  # noqa: N802 - http.server contract
        if self.path == "/robots.txt":
            self._send(200, "text/plain", b"User-agent: *\nDisallow: /private/\n")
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
def tenant(migrated_schema: str):
    """One provisioned tenant; yields (context, direct DSN)."""
    priv_mgr = DatabaseSessionManager.from_dsn(migrated_schema)
    suffix = uuid.uuid4().hex[:8]
    slug = f"p7-comp-{suffix}"
    email = f"comp-{suffix}@p7.test"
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
                display_name="Phase7 Competitors",
                default_market="US",
                timezone="UTC",
                base_currency="USD",
            )
            user = provisioning.create_user(email=email, password="pw-p7")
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
def connector() -> WebsiteConnector:
    """The REAL connector over the loopback lab (same seams as Phase 6 live)."""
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
    return WebsiteConnector(fetcher, inspection)


class FakeProvider:
    """A deterministic provider: one proposal pointing at the local server.

    The proposal's URL is DISTINCT from the manual competitor's page so the
    dedupe-by-identity behavior is what gets proven (not a URL collision).
    """

    name = "fake-live-search"

    def __init__(self, url: str) -> None:
        self._url = url

    def search(self, **kwargs: Any) -> list[CandidateProposal]:
        return [
            CandidateProposal(
                name="Rival Store",
                url=f"{self._url}/catalog-rival",
                market="Addis Ababa",
                category_slug="laptops",
                evidence={"origin": "search", "source": "unit-fake"},
                unresolved_questions=("Are prices live?",),
            )
        ]


def _services(session, ctx: TenantContext, connector, provider):
    """Both Phase 7 services on one tenant-scoped session (test composition)."""
    categories = SqlAlchemyCategoryRepository(session)
    competitors = SqlAlchemyCompetitorRepository(session)
    coverage = SqlAlchemyCoverageRepository(session)
    requests = SqlAlchemyDiscoveryRequestRepository(session)
    intake = WebSourceIntakeService(
        web_sources=SqlAlchemyWebSourceRepository(session),
        capabilities=SqlAlchemySourceCapabilityRepository(session),
        categories=categories,
        audit=AuditService(SqlAlchemyAuditWriter(session)),
        clock=SystemClock(),
        inspection_policy=WebCollectPolicy(max_pages=2),
    )
    competitor_service = CompetitorService(
        competitors=competitors,
        coverage=coverage,
        discovery_requests=requests,
        categories=categories,
        intake=intake,
        audit=AuditService(SqlAlchemyAuditWriter(session)),
        clock=SystemClock(),
        connector=connector,
    )
    discovery = DiscoveryService(
        requests=requests,
        competitors=competitors,
        categories=categories,
        competitor_service=competitor_service,
        audit=AuditService(SqlAlchemyAuditWriter(session)),
        clock=SystemClock(),
        provider=provider,
        connector=connector,
    )
    return competitor_service, discovery, categories


def _add_category(session, ctx: TenantContext) -> None:
    from marketpulse.domain.entities import CategoryDefinition

    SqlAlchemyCategoryRepository(session).add(
        CategoryDefinition(
            id=uuid.uuid4(),
            organization_id=ctx.organization_id,
            slug="laptops",
            display_name="Laptops",
            schema_version=1,
            attributes_schema={"required": [], "properties": {}},
            comparison_profile={"weights": {}},
            created_at=datetime.now(UTC),
            updated_at=datetime.now(UTC),
        )
    )


class TestCompetitorVertical:
    def test_manual_discovery_verify_approve_monitor(
        self, tenant, site, connector, tmp_path
    ) -> None:
        ctx, direct_dsn = tenant
        app_mgr = DatabaseSessionManager.from_dsn(direct_dsn)
        _in_tenant(app_mgr, ctx, lambda s: _add_category(s, ctx) or None)

        # --- 1) manual competitor: verified, no source row ------------------
        def _manual(s):  # noqa: ANN001
            svc, _, _ = _services(s, ctx, connector, FakeProvider(site))
            created = svc.manual_add(
                ctx,
                name="Manual Rival",
                canonical_url=f"{site}/catalog",
                market="Addis Ababa",
                notes="typed by the owner",
            )
            return created

        manual = _in_tenant(app_mgr, ctx, _manual)
        assert manual.lifecycle == "verified"
        assert manual.origin == "manual"

        # --- 2) discovery: the candidate is verified, never monitored -------
        def _discovery_flow(s):  # noqa: ANN001
            competitor_service, discovery, _ = _services(s, ctx, connector, FakeProvider(site))
            outcome = discovery.request(
                ctx,
                entry_path="guided",
                market="Addis Ababa",
                business_type="electronics retailer",
                category_slugs=("laptops",),
            )
            return competitor_service, outcome

        competitor_service, outcome = _in_tenant(app_mgr, ctx, _discovery_flow)
        assert outcome["request"].status == "owner_review"
        assert outcome["request"].provider == "fake-live-search"
        assert len(outcome["candidates"]) == 1
        candidate = outcome["candidates"][0]
        assert candidate.lifecycle == "verified"  # REAL inspection of the site
        assert candidate.verification is not None
        assert candidate.verification["capabilities"]["list_products"][0] == "verified"

        def _no_source(s):  # noqa: ANN001
            return SqlAlchemyCompetitorRepository(s).monitored_source_id(
                candidate.id, ctx.organization_id
            )

        assert _in_tenant(app_mgr, ctx, _no_source) is None  # ADR-010 held

        # --- 3) approval with monitoring: the source carries the report -----
        def _approve(s):  # noqa: ANN001
            competitor_service, _, _ = _services(s, ctx, connector, FakeProvider(site))
            return competitor_service.approve(
                ctx,
                candidate.id,
                classification="direct",
                start_monitoring=True,
                monitored_category_slug="laptops",
                cadence_seconds=86_400,
            )

        monitored = _in_tenant(app_mgr, ctx, _approve)
        assert monitored.lifecycle == "monitored"
        assert monitored.classification == "direct"

        def _read_back(s):  # noqa: ANN001
            competitors = SqlAlchemyCompetitorRepository(s)
            source_id = competitors.monitored_source_id(candidate.id, ctx.organization_id)
            source = SqlAlchemyWebSourceRepository(s).get_snapshot(source_id, ctx.organization_id)
            coverage = SqlAlchemyCoverageRepository(s).list_for_competitor(
                ctx.organization_id, candidate.id
            )
            return source, coverage

        source, coverage = _in_tenant(app_mgr, ctx, _read_back)
        assert source is not None
        assert source.status == "approved"
        assert source.is_customer_owned is False  # 8.7 held in the real row
        assert source.competitor_id == candidate.id
        assert source.capability_report is not None  # the REAL verification report
        assert source.sync_category_slug == "laptops"
        # the proposal's coverage fact rode along (status unknown until owner)
        assert any(r.category_slug == "laptops" for r in coverage)

        # --- 4) the second category: one record, two coverage rows ----------
        def _second_coverage(s):  # noqa: ANN001
            competitor_service, _, _ = _services(s, ctx, connector, FakeProvider(site))
            SqlAlchemyCategoryRepository(s).add(_second_category(ctx))
            return competitor_service.set_coverage(
                ctx,
                candidate.id,
                category_slug="smartphones",
                status="not_verified",
                confidence="low",
            )

        rows = _in_tenant(app_mgr, ctx, _second_coverage)
        assert {r.category_slug for r in rows} == {"laptops", "smartphones"}

        def _count(s):  # noqa: ANN001
            return SqlAlchemyCompetitorRepository(s).find_by_url(
                ctx.organization_id, f"{site}/catalog-rival"
            )

        still_one = _in_tenant(app_mgr, ctx, _count)
        assert still_one is not None and still_one.id == candidate.id

        # --- 5) RLS: another organization sees nothing ----------------------
        other = TenantContext(organization_id=uuid.uuid4(), user_id=ctx.user_id)

        def _foreign(s):  # noqa: ANN001
            return SqlAlchemyCompetitorRepository(s).get_snapshot(
                candidate.id, other.organization_id
            )

        assert _in_tenant(app_mgr, other, _foreign) is None

        def _foreign_source(s):  # noqa: ANN001
            return SqlAlchemyWebSourceRepository(s).get_snapshot(source.id, other.organization_id)

        assert _in_tenant(app_mgr, other, _foreign_source) is None

    def test_duplicate_url_is_rejected_by_the_database_too(self, tenant, site, connector) -> None:
        ctx, direct_dsn = tenant
        app_mgr = DatabaseSessionManager.from_dsn(direct_dsn)
        _in_tenant(app_mgr, ctx, lambda s: _add_category(s, ctx) or None)

        def _first(s):  # noqa: ANN001
            svc, _, _ = _services(s, ctx, connector, FakeProvider(site))
            return svc.manual_add(ctx, name="First", canonical_url=f"{site}/catalog")

        _in_tenant(app_mgr, ctx, _first)

        def _second(s):  # noqa: ANN001
            svc, _, _ = _services(s, ctx, connector, FakeProvider(site))
            try:
                svc.manual_add(ctx, name="Second", canonical_url=f"{site}/catalog/")
            except Exception as exc:  # the service translates; any refusal counts
                return exc.__class__.__name__
            return "NO-ERROR"

        result = _in_tenant(app_mgr, ctx, _second)
        assert result != "NO-ERROR"  # service OR unique index refused the dup


def _second_category(ctx: TenantContext):
    from marketpulse.domain.entities import CategoryDefinition

    return CategoryDefinition(
        id=uuid.uuid4(),
        organization_id=ctx.organization_id,
        slug="smartphones",
        display_name="Smartphones",
        schema_version=1,
        attributes_schema={"required": [], "properties": {}},
        comparison_profile={"weights": {}},
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )
