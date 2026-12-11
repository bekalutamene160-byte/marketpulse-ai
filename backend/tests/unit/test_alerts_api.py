"""The notifications API contracts over HTTP (Phase 9, blueprint §12.5).

Real FastAPI routing, real tenant resolution and role enforcement, in-memory
doubles behind the dependency overrides — how the Notifications page drives
the system: the list, the unread badge, the transitions, the FR-082
preferences/rules, and the honest FR-084 drain.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal

from fastapi.testclient import TestClient

from marketpulse.api.deps import (
    get_alert_service,
    get_delivery_service,
    get_membership_repository,
)
from marketpulse.application.ports.alerts import AlertSnapshot
from marketpulse.application.services.alerts import AlertService, DeliveryService
from marketpulse.config import Settings
from marketpulse.core.tenancy import TenantContext
from marketpulse.main import create_app
from tests.fakes import (
    FakeAlertRepository,
    FakeAlertRuleRepository,
    FakeClock,
    FakeDeliveryRepository,
    FakeEmailSender,
    FakeMembershipRepositoryWithUsers,
    FakePreferenceRepository,
    FakeRecipientReader,
    make_membership,
)

T0 = datetime(2026, 11, 25, 12, 0, 0, tzinfo=UTC)
OWNER_ID = uuid.uuid4()
ORG = uuid.uuid4()
ALERT_ID = uuid.uuid4()


class _FixedResolver:
    def __init__(self, ctx: TenantContext) -> None:
        self._ctx = ctx

    def resolve(self, headers: object) -> TenantContext | None:
        return self._ctx


def _world() -> tuple[
    AlertService,
    DeliveryService,
    FakeAlertRepository,
    FakeAlertRuleRepository,
    FakeDeliveryRepository,
    FakeEmailSender,
]:
    alerts = FakeAlertRepository()
    rules = FakeAlertRuleRepository()
    deliveries = FakeDeliveryRepository()
    prefs = FakePreferenceRepository()
    alert_service = AlertService(
        alerts=alerts, rules=rules, deliveries=deliveries, prefs=prefs, clock=FakeClock(T0)
    )
    recipients = FakeRecipientReader()
    recipients.emails[OWNER_ID] = "owner@example.com"
    sender = FakeEmailSender()
    delivery_service = DeliveryService(
        alerts=alerts,
        deliveries=deliveries,
        prefs=prefs,
        recipients=recipients,
        email=sender,
        clock=FakeClock(T0),
    )
    return alert_service, delivery_service, alerts, rules, deliveries, sender


def _seed_alert(alerts: FakeAlertRepository) -> None:
    alerts.create(
        AlertSnapshot(
            id=ALERT_ID,
            organization_id=ORG,
            rule_id=None,
            rule_type="source_health",
            severity="high",
            entity_type="source",
            entity_id=uuid.uuid4(),
            title="Collection failed for NexaTech",
            summary="The website collection for NexaTech failed (WEB_FETCH_TIMEOUT). "
            "This is a source problem, NOT a market change.",
            evidence={
                "source_name": "NexaTech",
                "error_code": "WEB_FETCH_TIMEOUT",
                "freshness": "failed",
                "why_fired": "the website collection failed",
                "suggestion": "Suggestion: check the source's site.",
            },
            dedupe_key=f"source_health:{uuid.uuid4()}:{uuid.uuid4()}",
            status="unread",
            created_at=T0,
            read_at=None,
            acknowledged_at=None,
            resolved_at=None,
        )
    )


def _client() -> TestClient:
    alert_service, delivery_service, alerts, _, _, _ = _world()
    _seed_alert(alerts)
    memberships = FakeMembershipRepositoryWithUsers()
    memberships.add(make_membership(organization_id=ORG, user_id=OWNER_ID, role="owner"))
    ctx = TenantContext(organization_id=ORG, user_id=OWNER_ID)
    settings = Settings(
        _env_file=None, environment="test", log_level="WARNING", database_url=None, redis_url=None
    )
    app = create_app(settings, tenant_resolver=_FixedResolver(ctx))
    app.dependency_overrides[get_membership_repository] = lambda: memberships
    app.dependency_overrides[get_alert_service] = lambda: alert_service
    app.dependency_overrides[get_delivery_service] = lambda: delivery_service
    return TestClient(app)


class TestNotificationCenter:
    def test_list_and_unread_count(self) -> None:
        client = _client()
        rows = client.get("/api/v1/notifications")
        assert rows.status_code == 200
        body = rows.json()
        assert len(body) == 1
        assert body[0]["rule_type"] == "source_health"
        assert body[0]["evidence"]["freshness"] == "failed"
        badge = client.get("/api/v1/notifications/unread-count")
        assert badge.status_code == 200
        assert badge.json() == {"unread": 1}

    def test_read_then_acknowledge_then_resolve(self) -> None:
        client = _client()
        read = client.post(f"/api/v1/notifications/{ALERT_ID}/read")
        assert read.status_code == 200
        assert read.json()["status"] == "read"
        assert read.json()["read_at"] is not None
        ack = client.post(f"/api/v1/notifications/{ALERT_ID}/acknowledge")
        assert ack.status_code == 200
        assert ack.json()["status"] == "acknowledged"
        resolve = client.post(f"/api/v1/notifications/{ALERT_ID}/resolve")
        assert resolve.status_code == 200
        assert resolve.json()["status"] == "resolved"
        again = client.post(f"/api/v1/notifications/{ALERT_ID}/resolve")
        assert again.status_code == 409  # resolved is terminal

    def test_unknown_alert_is_404(self) -> None:
        client = _client()
        response = client.post(f"/api/v1/notifications/{uuid.uuid4()}/read")
        assert response.status_code == 404

    def test_viewer_cannot_resolve(self) -> None:
        alert_service, delivery_service, alerts, _, _, _ = _world()
        _seed_alert(alerts)
        memberships = FakeMembershipRepositoryWithUsers()
        viewer = uuid.uuid4()
        memberships.add(make_membership(organization_id=ORG, user_id=viewer, role="viewer"))
        ctx = TenantContext(organization_id=ORG, user_id=viewer)
        settings = Settings(
            _env_file=None,
            environment="test",
            log_level="WARNING",
            database_url=None,
            redis_url=None,
        )
        app = create_app(settings, tenant_resolver=_FixedResolver(ctx))
        app.dependency_overrides[get_membership_repository] = lambda: memberships
        app.dependency_overrides[get_alert_service] = lambda: alert_service
        app.dependency_overrides[get_delivery_service] = lambda: delivery_service
        client = TestClient(app)
        response = client.post(f"/api/v1/notifications/{ALERT_ID}/resolve")
        assert response.status_code == 403


class TestRulesAndPrefs:
    def test_rules_default_then_tune(self) -> None:
        client = _client()
        rules = client.get("/api/v1/alert-rules")
        assert rules.status_code == 200
        body = rules.json()
        assert len(body) == 5  # the §12.2 producer-backed kinds (Phase 14 adds one)
        rule_id = body[0]["id"]
        tuned = client.patch(
            f"/api/v1/alert-rules/{rule_id}", json={"threshold_pct": "10", "cooldown_minutes": 30}
        )
        assert tuned.status_code == 200
        assert Decimal(tuned.json()["threshold_pct"]) == Decimal("10")
        bad = client.patch(f"/api/v1/alert-rules/{rule_id}", json={"severity": "banana"})
        assert bad.status_code == 422

    def test_preferences_roundtrip(self) -> None:
        client = _client()
        first = client.get("/api/v1/notification-preferences")
        assert first.status_code == 200
        assert first.json()["email_enabled"] is False
        update = client.put(
            "/api/v1/notification-preferences",
            json={
                "email_enabled": True,
                "quiet_start": "22:00",
                "quiet_end": "07:00",
                "minimum_severity": "high",
            },
        )
        assert update.status_code == 200
        body = update.json()
        assert body["email_enabled"] is True
        assert body["quiet_start"] == "22:00"
        bad = client.put("/api/v1/notification-preferences", json={"quiet_start": "25:99"})
        assert bad.status_code == 422

    def test_drain_records_the_honest_outcome(self) -> None:
        # email disabled by default: a drain with nothing pending is honest
        client = _client()
        response = client.post("/api/v1/alerts/deliver-pending")
        assert response.status_code == 200
        body = response.json()
        assert body["pending_seen"] == 0 and body["sent"] == 0
