"""Integration test: trends + customer voice on live PostgreSQL (Phase 10).

Proves the Phase 10 exit gate on a REAL PostgreSQL (migration 0010) with the
app role (NOBYPASSRLS) and RLS:

- Every insight shows source/date/geography/sample metadata when available
  (the ingestion REJECTS payloads without methodology/limitations).
- Small samples are labelled (derived from the source's own metadata).
- Trends do not masquerade as local sales data: the unit field is
  relative_0_100, the trend rows live in their own table, and the themes are
  derived in their own scope with evidence links (FR-052) — re-extraction
  replaces, never duplicates.
- Ingestion is idempotent: re-imported signals/items report duplicates.
- RLS denies a foreign organization.

    MP_DATABASE_URL=... MP_DATABASE_DIRECT_URL=... \
        uv run pytest -m integration tests/integration/test_trends_live.py
"""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest

from marketpulse.application.services.audit import AuditService
from marketpulse.application.services.provisioning import TenantProvisioningService
from marketpulse.application.services.trends import FeedbackService, TrendsService
from marketpulse.core.clock import SystemClock
from marketpulse.core.errors import AppError
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.tenancy import Role
from marketpulse.infrastructure.db.audit import SqlAlchemyAuditWriter
from marketpulse.infrastructure.db.repositories import (
    SqlAlchemyMembershipRepository,
    SqlAlchemyOrganizationRepository,
    SqlAlchemyUserRepository,
)
from marketpulse.infrastructure.db.trends_repositories import (
    SqlAlchemyFeedbackItemRepository,
    SqlAlchemyFeedbackThemeRepository,
    SqlAlchemyTrendRepository,
)
from tests.integration.test_workflows_live import _in_tenant

pytestmark = pytest.mark.integration

TODAY = date(2026, 11, 25)


def _trend_payload(**overrides):  # noqa: ANN003 - test helper
    from marketpulse.domain.trends import TrendSignalPayload

    values = {
        "topic": "ultrabook laptops",
        "geography": "US",
        "period_start": TODAY - timedelta(days=7),
        "period_end": TODAY,
        "source_name": "Google Trends",
        "source_url": None,
        "measure": "search_interest",
        "unit": "relative_0_100",
        "value": Decimal("62.5"),
        "methodology": "Normalized relative interest.",
        "limitations": "Sampled; not purchases.",
        "sample_metadata": {"sample_size": 3},
    }
    values.update(overrides)
    return TrendSignalPayload(**values)


def _item_payload(**overrides):  # noqa: ANN003 - test helper
    from marketpulse.domain.feedback import FeedbackItemPayload

    values = {
        "source_name": "PublicReviews",
        "source_url": "https://publicreviews.example/p/1",
        "external_ref": f"r-{uuid.uuid4().hex[:8]}",
        "published_at": TODAY - timedelta(days=1),
        "text": "Battery drains fast but the screen is great.",
        "permission_basis": "Public reviews; terms permit aggregation.",
        "reuse_permitted": True,
        "product_id": None,
        "category_slug": "laptops",
    }
    values.update(overrides)
    return FeedbackItemPayload(**values)


@pytest.fixture
def tenant(migrated_schema: str):
    """One provisioned tenant; yields (context, direct DSN)."""
    from marketpulse.infrastructure.db.session import DatabaseSessionManager

    mgr = DatabaseSessionManager.from_dsn(migrated_schema)
    suffix = uuid.uuid4().hex[:8]
    slug = f"p10-voice-{suffix}"
    email = f"voice-{suffix}@p10.test"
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
                display_name="Phase10 Voice",
                default_market="US",
                timezone="UTC",
                base_currency="USD",
            )
            user = provisioning.create_user(email=email, password="pw-p10")
            provisioning.add_membership(organization_id=org.id, user_id=user.id, role=Role.OWNER)
    finally:
        session.close()
    yield TenantContext(organization_id=org.id, user_id=user.id), migrated_schema
    session = mgr.session_factory()
    try:
        from sqlalchemy import text

        with session.begin():
            session.execute(text("DELETE FROM organizations WHERE slug = :s"), {"s": slug})
    finally:
        session.close()


class TestTrendsVoiceVertical:
    def test_ingestion_themes_and_rls(self, tenant: tuple[TenantContext, str]) -> None:
        ctx, direct_dsn = tenant
        from marketpulse.infrastructure.db.session import DatabaseSessionManager

        mgr = DatabaseSessionManager.from_dsn(direct_dsn)

        def _ingest(session):  # noqa: ANN001
            audit = AuditService(SqlAlchemyAuditWriter(session))
            trends = TrendsService(
                trends=SqlAlchemyTrendRepository(session), audit=audit, clock=SystemClock()
            )
            feedback = FeedbackService(
                items=SqlAlchemyFeedbackItemRepository(session),
                themes=SqlAlchemyFeedbackThemeRepository(session),
                audit=audit,
                clock=SystemClock(),
            )
            trend_outcome = trends.ingest(ctx, [_trend_payload()])
            trend_repeat = trends.ingest(ctx, [_trend_payload()])
            rejected = trends.ingest(ctx, [_trend_payload(limitations="")])
            item_outcome = feedback.ingest(
                ctx,
                [_item_payload() for _ in range(2)],
            )
            regen = feedback.regenerate_themes(ctx, product_id=None, category_slug="laptops")
            regen_again = feedback.regenerate_themes(ctx, product_id=None, category_slug="laptops")
            theme_rows = feedback.list_themes(ctx, category_slug="laptops")
            trend_rows = trends.list(ctx)
            return (
                trend_outcome,
                trend_repeat,
                rejected,
                item_outcome,
                regen,
                regen_again,
                theme_rows,
                trend_rows,
            )

        (
            trend_outcome,
            trend_repeat,
            rejected,
            item_outcome,
            regen,
            regen_again,
            theme_rows,
            trend_rows,
        ) = _in_tenant(mgr, ctx, _ingest)

        # idempotent ingestion; invalid payloads rejected and counted
        assert trend_outcome.created == 1
        assert trend_repeat.created == 0 and trend_repeat.duplicates == 1
        assert rejected.created == 0 and rejected.rejected == 1
        assert item_outcome.created == 2
        # deterministic regeneration: same items → same themes, no duplicates
        assert regen["themes"] == regen_again["themes"] >= 1
        assert len(theme_rows) == regen["themes"]
        # the exit gate fields are on every trend row
        signal = trend_rows[0]
        assert signal.source_name == "Google Trends" and signal.geography == "US"
        assert signal.unit == "relative_0_100"  # the anti-masquerade field
        assert signal.is_small_sample is True  # sample_size 3 < 5
        assert signal.methodology and signal.limitations
        # themes: derived, linked, versioned, labelled
        battery = next(t for t in theme_rows if t.theme == "battery life")
        assert len(battery.evidence_item_ids) == 2
        assert battery.is_small_sample and battery.extractor_version == 1
        assert "not representative surveys" in battery.limitations

        # privacy: sanitized text stored; the API-shaped read honors reuse
        def _read_items(session):  # noqa: ANN001
            feedback = FeedbackService(
                items=SqlAlchemyFeedbackItemRepository(session),
                themes=SqlAlchemyFeedbackThemeRepository(session),
                audit=AuditService(SqlAlchemyAuditWriter(session)),
                clock=SystemClock(),
            )
            return feedback.list_items(ctx, category_slug="laptops")

        items = _in_tenant(mgr, ctx, _read_items)
        assert items[0]["text_included"] is True
        assert "@" not in items[0]["text"]  # the sanitizer ran before storage

        # RLS: another organization sees nothing
        other = TenantContext(organization_id=uuid.uuid4(), user_id=ctx.user_id)

        def _foreign(session):  # noqa: ANN001
            return SqlAlchemyTrendRepository(session).list(other.organization_id)

        assert _in_tenant(mgr, other, _foreign) == []


class TestDeletesLive:
    def test_trend_and_feedback_delete_org_scoped(self, tenant: tuple[TenantContext, str]) -> None:
        """v9.2: deletes work on real tables, org-scoped under RLS."""
        ctx, direct_dsn = tenant
        from marketpulse.infrastructure.db.session import DatabaseSessionManager

        mgr = DatabaseSessionManager.from_dsn(direct_dsn)

        def _services(session):  # noqa: ANN001
            audit = AuditService(SqlAlchemyAuditWriter(session))
            trends = TrendsService(
                trends=SqlAlchemyTrendRepository(session), audit=audit, clock=SystemClock()
            )
            feedback = FeedbackService(
                items=SqlAlchemyFeedbackItemRepository(session),
                themes=SqlAlchemyFeedbackThemeRepository(session),
                audit=audit,
                clock=SystemClock(),
            )
            return trends, feedback

        def _ingest(session):  # noqa: ANN001
            trends, feedback = _services(session)
            trends.ingest(ctx, [_trend_payload()])
            feedback.ingest(ctx, [_item_payload()])
            return trends.list(ctx)[0].id, feedback.list_items(ctx)[0]["id"]

        trend_id, item_id = _in_tenant(mgr, ctx, _ingest)

        # a foreign org's delete is an honest 404, never a cross-tenant removal
        other_ctx = TenantContext(organization_id=uuid.uuid4(), user_id=ctx.user_id)

        def _foreign_delete(session):  # noqa: ANN001
            trends, feedback = _services(session)
            with pytest.raises(AppError):
                trends.delete(other_ctx, trend_id)
            with pytest.raises(AppError):
                feedback.delete_item(other_ctx, item_id)
            return True

        assert _in_tenant(mgr, ctx, _foreign_delete) is True

        def _delete(session):  # noqa: ANN001
            trends, feedback = _services(session)
            trends.delete(ctx, trend_id)
            feedback.delete_item(ctx, item_id)
            return trends.list(ctx), feedback.list_items(ctx)

        trend_rows, item_rows = _in_tenant(mgr, ctx, _delete)
        assert trend_rows == [] and item_rows == []
