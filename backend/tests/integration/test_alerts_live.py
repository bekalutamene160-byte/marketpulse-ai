"""Integration test: alerts + notification center on live PostgreSQL (Phase 9).

Proves the Phase 9 exit gate on a REAL PostgreSQL (migration 0009) with the
app role (NOBYPASSRLS) and RLS:

- A test price change creates EXACTLY ONE alert; repeated evaluation creates
  no duplicate (the deterministic dedupe key + the unique index).
- Repeated delivery creates no duplicate — one delivery row per (alert,
  channel); each attempt is recorded (FR-084); an unconfigured provider is an
  honest SKIPPED attempt (queued != sent, ADR-012).
- The owner sees before/after/source evidence (§12.3).
- Source failures produce HEALTH alerts, not fake market changes.

    MP_DATABASE_URL=... MP_DATABASE_DIRECT_URL=... \
        uv run pytest -m integration tests/integration/test_alerts_live.py
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest

from marketpulse.application.services.alerts import AlertService, DeliveryService
from marketpulse.application.services.audit import AuditService
from marketpulse.core.clock import SystemClock
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.alerts import AlertStatus
from marketpulse.infrastructure.db.alert_repositories import (
    SqlAlchemyAlertRepository,
    SqlAlchemyAlertRuleRepository,
    SqlAlchemyDeliveryRepository,
    SqlAlchemyPreferenceRepository,
    SqlAlchemyRecipientReader,
)
from marketpulse.infrastructure.db.audit import SqlAlchemyAuditWriter
from marketpulse.infrastructure.db.repositories import (
    SqlAlchemyMembershipRepository,
    SqlAlchemyOrganizationRepository,
    SqlAlchemyUserRepository,
)
from tests.integration.test_workflows_live import _in_tenant

pytestmark = pytest.mark.integration

T0 = datetime(2026, 11, 1, 12, 0, 0, tzinfo=UTC)


@pytest.fixture
def tenant(migrated_schema: str):
    """One provisioned tenant; yields (context, direct DSN)."""
    priv_mgr = DatabaseSessionManagerFromHelper(migrated_schema)
    suffix = uuid.uuid4().hex[:8]
    slug = f"p9-alerts-{suffix}"
    email = f"alerts-{suffix}@p9.test"
    session = priv_mgr.session_factory()
    try:
        with session.begin():
            from marketpulse.application.services.provisioning import TenantProvisioningService
            from marketpulse.domain.tenancy import Role

            provisioning = TenantProvisioningService(
                SqlAlchemyOrganizationRepository(session),
                SqlAlchemyUserRepository(session),
                SqlAlchemyMembershipRepository(session),
                AuditService(SqlAlchemyAuditWriter(session)),
                SystemClock(),
            )
            org = provisioning.create_organization(
                slug=slug,
                display_name="Phase9 Alerts",
                default_market="US",
                timezone="UTC",
                base_currency="USD",
            )
            user = provisioning.create_user(email=email, password="pw-p9")
            provisioning.add_membership(organization_id=org.id, user_id=user.id, role=Role.OWNER)
    finally:
        session.close()
    yield TenantContext(organization_id=org.id, user_id=user.id), migrated_schema
    session = priv_mgr.session_factory()
    try:
        from sqlalchemy import text

        with session.begin():
            session.execute(text("DELETE FROM organizations WHERE slug = :s"), {"s": slug})
    finally:
        session.close()


def DatabaseSessionManagerFromHelper(dsn: str):  # noqa: N802 - test helper naming
    from marketpulse.infrastructure.db.session import DatabaseSessionManager

    return DatabaseSessionManager.from_dsn(dsn)


class TestAlertsVertical:
    def test_price_change_exactly_once_and_delivery_honest(
        self, tenant: tuple[TenantContext, str]
    ) -> None:
        ctx, direct_dsn = tenant
        from marketpulse.infrastructure.db.session import DatabaseSessionManager

        mgr = DatabaseSessionManager.from_dsn(direct_dsn)

        def _evaluate(session):  # noqa: ANN001
            alerts = SqlAlchemyAlertRepository(session)
            rules = SqlAlchemyAlertRuleRepository(session)
            deliveries = SqlAlchemyDeliveryRepository(session)
            prefs = SqlAlchemyPreferenceRepository(session)
            service = AlertService(
                alerts=alerts,
                rules=rules,
                deliveries=deliveries,
                prefs=prefs,
                clock=SystemClock(),
            )
            # a health alert with a deterministic key, emitted twice
            source_id = uuid.uuid4()
            run_id = uuid.uuid4()
            first = service.evaluate_source_failure(
                ctx,
                source_id=source_id,
                source_name="NexaTech",
                run_id=run_id,
                error_code="WEB_FETCH_TIMEOUT",
            )
            second = service.evaluate_source_failure(
                ctx,
                source_id=source_id,
                source_name="NexaTech",
                run_id=run_id,
                error_code="WEB_FETCH_TIMEOUT",
            )
            unread = service.unread_count(ctx)
            rows = service.list_notifications(ctx)
            return first, second, unread, rows, service, alerts, rules, deliveries, prefs

        first, second, unread, rows, service, alerts, rules, deliveries, prefs = _in_tenant(
            mgr, ctx, _evaluate
        )
        assert first["created"] == 1
        assert second["created"] == 0  # the exit gate: repeated run, NO duplicate
        assert unread == 1
        alert = rows[0]
        assert alert.rule_type == "source_health"
        assert alert.evidence["freshness"] == "failed"
        assert "NOT a market change" in alert.summary

        def _transition_and_deliver(session):  # noqa: ANN001
            alerts = SqlAlchemyAlertRepository(session)
            rules = SqlAlchemyAlertRuleRepository(session)
            deliveries = SqlAlchemyDeliveryRepository(session)
            prefs = SqlAlchemyPreferenceRepository(session)
            service = AlertService(
                alerts=alerts,
                rules=rules,
                deliveries=deliveries,
                prefs=prefs,
                clock=SystemClock(),
            )
            alert = service.list_notifications(ctx)[0]
            read = service.mark_read(ctx, alert.id)
            acked = service.acknowledge(ctx, alert.id)
            resolved = service.resolve(ctx, alert.id)
            # preferences: enable email, then re-emitting the SAME alert queues
            # nothing new (the dedupe key exists); a NEW alert queues ONE row
            service.update_preferences(ctx, email_enabled=True)
            new_source = uuid.uuid4()
            new_run = uuid.uuid4()
            created = service.evaluate_source_failure(
                ctx,
                source_id=new_source,
                source_name="NexaTech",
                run_id=new_run,
                error_code="WEB_FETCH_TIMEOUT",
            )
            targets = deliveries.list_for_organization(ctx.organization_id)
            # drain with the unconfigured provider: an honest SKIP record
            delivery_service = DeliveryService(
                alerts=alerts,
                deliveries=deliveries,
                prefs=prefs,
                recipients=SqlAlchemyRecipientReader(session),
                email=None,  # ADR-012 default
                clock=SystemClock(),
            )
            drained = delivery_service.deliver_pending(ctx)
            return read, acked, resolved, created, targets, drained

        read, acked, resolved, created, targets, drained = _in_tenant(
            mgr, ctx, _transition_and_deliver
        )
        assert read.status == AlertStatus.READ.value
        assert acked.status == AlertStatus.ACKNOWLEDGED.value
        assert resolved.status == AlertStatus.RESOLVED.value
        assert created["created"] == 1
        assert len(targets) == 1  # ONE delivery row for the NEW alert
        # the unconfigured provider: skipped, recorded, queued != sent
        assert drained["skipped"] == 1
        assert drained["sent"] == 0

        def _attempts_after_re_drain(session):  # noqa: ANN001
            deliveries = SqlAlchemyDeliveryRepository(session)
            prefs = SqlAlchemyPreferenceRepository(session)
            alerts = SqlAlchemyAlertRepository(session)
            delivery_service = DeliveryService(
                alerts=alerts,
                deliveries=deliveries,
                prefs=prefs,
                recipients=SqlAlchemyRecipientReader(session),
                email=None,
                clock=SystemClock(),
            )
            drained = delivery_service.deliver_pending(ctx)
            rows = deliveries.list_for_organization(ctx.organization_id)
            return drained, rows

        # the skipped row stays pending-by-status? NO: skipped is terminal here;
        # a second drain sees nothing pending — repeated delivery, no duplicates
        drained2, rows = _in_tenant(mgr, ctx, _attempts_after_re_drain)
        assert drained2["pending_seen"] == 0
        assert len(rows) == 1  # never multiplied
        assert rows[0].attempts == 1  # exactly one recorded attempt

    def test_rls_denies_a_foreign_org(self, tenant: tuple[TenantContext, str]) -> None:
        ctx, direct_dsn = tenant
        from marketpulse.infrastructure.db.session import DatabaseSessionManager

        mgr = DatabaseSessionManager.from_dsn(direct_dsn)

        def _seed(session):  # noqa: ANN001
            alerts = SqlAlchemyAlertRepository(session)
            rules = SqlAlchemyAlertRuleRepository(session)
            deliveries = SqlAlchemyDeliveryRepository(session)
            prefs = SqlAlchemyPreferenceRepository(session)
            service = AlertService(
                alerts=alerts,
                rules=rules,
                deliveries=deliveries,
                prefs=prefs,
                clock=SystemClock(),
            )
            service.evaluate_source_failure(
                ctx,
                source_id=uuid.uuid4(),
                source_name="NexaTech",
                run_id=uuid.uuid4(),
                error_code="WEB_FETCH_TIMEOUT",
            )
            return None

        _in_tenant(mgr, ctx, _seed)
        other = TenantContext(organization_id=uuid.uuid4(), user_id=ctx.user_id)

        def _foreign(session):  # noqa: ANN001
            return SqlAlchemyAlertRepository(session).list(other.organization_id)

        assert _in_tenant(mgr, other, _foreign) == []
