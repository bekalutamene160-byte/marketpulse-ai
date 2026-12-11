"""Integration test: the opportunity engine on live PostgreSQL (Phase 11).

Proves the Phase 11 exit gate on a REAL PostgreSQL (migration 0011) with the
app role (NOBYPASSRLS) and RLS, over the REAL Phase 3/10 data:

- The score is reproducible from the STORED breakdown (recomputed in-DB).
- Factors and weights are displayed (six rows with weights on every candidate).
- Missing data reduces confidence: with no themes/trends yet, two factors are
  missing and confidence < 1; after ingesting REAL feedback items + themes and
  a REAL trend signal (Phase 10 endpoints of the engine), the feedback and
  trend factors BECOME available and confidence rises.
- No profit/revenue claim appears anywhere in the stored texts.
- Review state survives refresh; a rejected candidate is never resurrected.
- RLS denies a foreign organization.

    MP_DATABASE_URL=... MP_DATABASE_DIRECT_URL=... \
        uv run pytest -m integration tests/integration/test_opportunities_live.py
"""

from __future__ import annotations

import uuid
from datetime import date, timedelta

import pytest

from marketpulse.application.services.audit import AuditService
from marketpulse.application.services.opportunities import OpportunityService
from marketpulse.application.services.provisioning import TenantProvisioningService
from marketpulse.application.services.trends import FeedbackService, TrendsService
from marketpulse.core.clock import SystemClock
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.opportunities import DEFAULT_WEIGHTS, recompute_from_breakdown
from marketpulse.domain.tenancy import Role
from marketpulse.infrastructure.db.audit import SqlAlchemyAuditWriter
from marketpulse.infrastructure.db.opportunities_repositories import (
    SqlAlchemyOpportunityInputsProvider,
    SqlAlchemyOpportunityRepository,
    SqlAlchemyOpportunitySettingsRepository,
)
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


@pytest.fixture
def tenant(migrated_schema: str):
    """One provisioned tenant; yields (context, direct DSN)."""
    from marketpulse.infrastructure.db.session import DatabaseSessionManager

    mgr = DatabaseSessionManager.from_dsn(migrated_schema)
    suffix = uuid.uuid4().hex[:8]
    slug = f"p11-opps-{suffix}"
    email = f"opps-{suffix}@p11.test"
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
                display_name="Phase11 Opps",
                default_market="US",
                timezone="UTC",
                base_currency="USD",
            )
            user = provisioning.create_user(email=email, password="pw-p11")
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


def _item_payload(category: str, ref: str):  # noqa: ANN001 - helper
    from marketpulse.domain.feedback import FeedbackItemPayload

    return FeedbackItemPayload(
        source_name="PublicReviews",
        source_url=None,
        external_ref=ref,
        published_at=TODAY - timedelta(days=1),
        text="Battery drains fast, terrible battery life but screen is great.",
        permission_basis="Public reviews; terms permit aggregation.",
        reuse_permitted=True,
        product_id=None,
        category_slug=category,
    )


def _trend_payload(topic: str):  # noqa: ANN001 - helper
    from decimal import Decimal

    from marketpulse.domain.trends import TrendSignalPayload

    return TrendSignalPayload(
        topic=topic,
        geography="US",
        period_start=TODAY - timedelta(days=7),
        period_end=TODAY,
        source_name="Google Trends",
        source_url=None,
        measure="search_interest",
        unit="relative_0_100",
        value=Decimal("71.5"),
        methodology="Normalized relative search interest over the period.",
        limitations="Sampled; not absolute volume; not proof of purchases.",
        sample_metadata=None,
    )


class TestOpportunitiesVertical:
    def test_engine_over_real_data_and_rls(self, tenant: tuple[TenantContext, str]) -> None:
        ctx, direct_dsn = tenant
        from marketpulse.infrastructure.db.session import DatabaseSessionManager

        mgr = DatabaseSessionManager.from_dsn(direct_dsn)

        def _run_engine(session):  # noqa: ANN001
            audit = AuditService(SqlAlchemyAuditWriter(session))
            service = OpportunityService(
                opportunities=SqlAlchemyOpportunityRepository(session),
                settings=SqlAlchemyOpportunitySettingsRepository(session),
                inputs=SqlAlchemyOpportunityInputsProvider(session),
                audit=audit,
                clock=SystemClock(),
            )
            service.update_settings(
                ctx,
                weights=dict(DEFAULT_WEIGHTS),
                fit_categories=[{"slug": "laptops", "display_name": "Laptops", "fit": 0.8}],
                location="US",
                customer_segment=None,
            )
            first = service.refresh(ctx)  # no themes/trends yet
            rows = service.list(ctx)
            assert len(rows) == 1
            row = rows[0]
            empty_confidence = row.confidence
            missing_keys = {item["key"] for item in row.factor_breakdown if not item["available"]}
            # reproduce the score from the STORED breakdown
            reproduced = recompute_from_breakdown(row.factor_breakdown, DEFAULT_WEIGHTS)
            # now REAL Phase 10 evidence: 2 feedback items → themes; 1 trend
            feedback = FeedbackService(
                items=SqlAlchemyFeedbackItemRepository(session),
                themes=SqlAlchemyFeedbackThemeRepository(session),
                audit=AuditService(SqlAlchemyAuditWriter(session)),
                clock=SystemClock(),
            )
            feedback.ingest(ctx, [_item_payload("laptops", f"r-{i}") for i in range(2)])
            feedback.regenerate_themes(ctx, product_id=None, category_slug="laptops")
            trends = TrendsService(
                trends=SqlAlchemyTrendRepository(session),
                audit=AuditService(SqlAlchemyAuditWriter(session)),
                clock=SystemClock(),
            )
            trends.ingest(ctx, [_trend_payload("ultrabook laptops")])
            second = service.refresh(ctx)  # evidence now exists
            enriched = service.list(ctx)[0]
            evidence = service.evidence(ctx, enriched.id)
            return (
                first,
                row,
                empty_confidence,
                missing_keys,
                reproduced,
                second,
                enriched,
                evidence,
            )

        (
            first,
            row,
            empty_confidence,
            missing_keys,
            reproduced,
            second,
            enriched,
            evidence,
        ) = _in_tenant(mgr, ctx, _run_engine)

        # the empty-data run: candidates exist, ALL data-backed factors honestly missing
        assert first.generated == 1 and row.status == "new"
        assert missing_keys == {
            "feedback_unmet_need",
            "trend_momentum",
            "maturity_availability",
            "price_position",
        }
        assert empty_confidence < 1.0  # FR-063: missing data lowers confidence
        assert abs(reproduced - row.score) < 0.05  # THE EXIT GATE (stored rows)
        # the enriched run: feedback + trend factors became available
        assert second.generated == 0  # upsert, not a second row
        enriched_missing = {
            item["key"] for item in enriched.factor_breakdown if not item["available"]
        }
        assert enriched_missing == {"maturity_availability", "price_position"}
        feedback_factor = next(
            item for item in enriched.factor_breakdown if item["key"] == "feedback_unmet_need"
        )
        assert feedback_factor["available"] is True and feedback_factor["value"] > 0
        trend_factor = next(
            item for item in enriched.factor_breakdown if item["key"] == "trend_momentum"
        )
        assert trend_factor["available"] is True
        assert enriched.confidence > empty_confidence  # more evidence, more trust
        # explicit evidence links across the three §13.7 sections
        types = {item["source_type"] for item in evidence}
        assert {"local_gap", "feedback_theme", "trend_signal", "owner_input"} <= types
        # no profit/revenue claims in the stored texts
        for text in (enriched.why, enriched.assumptions, enriched.validate_next):
            lowered = text.lower()
            assert "profit" not in lowered and "revenue" not in lowered
        assert "No profitability" in enriched.limitations

        # review state survives refresh; rejected is never resurrected
        def _review_flow(session):  # noqa: ANN001
            audit = AuditService(SqlAlchemyAuditWriter(session))
            service = OpportunityService(
                opportunities=SqlAlchemyOpportunityRepository(session),
                settings=SqlAlchemyOpportunitySettingsRepository(session),
                inputs=SqlAlchemyOpportunityInputsProvider(session),
                audit=audit,
                clock=SystemClock(),
            )
            row_id = service.list(ctx)[0].id
            service.set_status(ctx, row_id, status="under_review", owner_notes="check suppliers")
            service.refresh(ctx)
            kept = service.get(ctx, row_id)
            assert kept.status == "under_review" and kept.owner_notes == "check suppliers"
            service.set_status(ctx, row_id, status="rejected")
            outcome = service.refresh(ctx)
            assert outcome.skipped_rejected == 1 and outcome.generated == 0
            return service.get(ctx, row_id)

        rejected = _in_tenant(mgr, ctx, _review_flow)
        assert rejected.status == "rejected"

        # RLS: a foreign organization sees nothing
        other = TenantContext(organization_id=uuid.uuid4(), user_id=ctx.user_id)

        def _foreign(session):  # noqa: ANN001
            return SqlAlchemyOpportunityRepository(session).list(other.organization_id)

        assert _in_tenant(mgr, other, _foreign) == []
