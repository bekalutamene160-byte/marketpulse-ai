"""The trends + customer voice API contracts over HTTP (Phase 10, §13.6 + §14).

Real FastAPI routing, tenant resolution and role enforcement, in-memory doubles
behind the overrides — how the two pages drive the system: the §14 GET
contracts (/trends, /trends/{id}, /feedback/themes, /feedback/items), the
owner-only ingestion (a viewer gets 403), the honest outcome counts, the
privacy controls, and the §13.6 label endpoint.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta

from fastapi.testclient import TestClient

from marketpulse.api.deps import (
    get_audit_service,
    get_feedback_service,
    get_membership_repository,
    get_trends_service,
)
from marketpulse.application.services.audit import AuditService
from marketpulse.application.services.trends import FeedbackService, TrendsService
from marketpulse.config import Settings
from marketpulse.core.tenancy import TenantContext
from marketpulse.main import create_app
from tests.fakes import (
    FakeAuditForTrends,
    FakeClock,
    FakeFeedbackItemRepository,
    FakeFeedbackThemeRepository,
    FakeMembershipRepositoryWithUsers,
    FakeTrendRepository,
    make_membership,
)

T0 = datetime(2026, 11, 25, 12, 0, 0, tzinfo=UTC)
TODAY = date(2026, 11, 25)
OWNER_ID = uuid.uuid4()
ORG = uuid.uuid4()

TREND_BODY = {
    "topic": "ultrabook laptops",
    "geography": "US",
    "period_start": str(TODAY - timedelta(days=7)),
    "period_end": str(TODAY),
    "source_name": "Google Trends",
    "source_url": None,
    "measure": "search_interest",
    "unit": "relative_0_100",
    "value": "62.5",
    "methodology": "Normalized relative interest.",
    "limitations": "Sampled; not purchases.",
    "sample_metadata": {"sample_size": 3},
}

ITEM_BODY = {
    "source_name": "PublicReviews",
    "source_url": None,
    "external_ref": "r-1",
    "published_at": str(TODAY - timedelta(days=1)),
    "text": "Contact me at a@b.com. The hinge broke, terrible.",
    "permission_basis": "Public reviews; terms permit aggregation.",
    "reuse_permitted": True,
    "product_id": None,
    "category_slug": "laptops",
}


class _FixedResolver:
    def __init__(self, ctx: TenantContext) -> None:
        self._ctx = ctx

    def resolve(self, headers: object) -> TenantContext | None:
        return self._ctx


class _NullAudit(AuditService):
    """AuditService shaped override that records nothing (the fakes hold state)."""

    def __init__(self) -> None:
        pass  # no writer: record() is overridden

    def record(self, **kwargs) -> None:  # noqa: ANN003 - test double
        return


def _world() -> tuple[
    TrendsService,
    FeedbackService,
    FakeTrendRepository,
    FakeFeedbackItemRepository,
    FakeFeedbackThemeRepository,
]:
    trends = FakeTrendRepository()
    items = FakeFeedbackItemRepository()
    themes = FakeFeedbackThemeRepository()
    audit = FakeAuditForTrends()
    trends_service = TrendsService(trends=trends, audit=audit, clock=FakeClock(T0))
    feedback_service = FeedbackService(items=items, themes=themes, audit=audit, clock=FakeClock(T0))
    return trends_service, feedback_service, trends, items, themes


def _client(*, owner: bool = True) -> TestClient:
    """v9.2: a variant that also returns the repos, for the delete tests."""
    return _client_with_world(owner=owner)[0]


def _client_with_world(
    *, owner: bool = True
) -> tuple[TestClient, FakeTrendRepository, FakeFeedbackItemRepository]:
    trends_service, feedback_service, trends, items, _ = _world()
    memberships = FakeMembershipRepositoryWithUsers()
    user_id = OWNER_ID
    role = "owner" if owner else "viewer"
    memberships.add(make_membership(organization_id=ORG, user_id=user_id, role=role))
    ctx = TenantContext(organization_id=ORG, user_id=user_id)
    settings = Settings(
        _env_file=None,
        environment="test",
        log_level="WARNING",
        database_url=None,
        redis_url=None,
    )
    app = create_app(settings, tenant_resolver=_FixedResolver(ctx))
    app.dependency_overrides[get_membership_repository] = lambda: memberships
    app.dependency_overrides[get_trends_service] = lambda: trends_service
    app.dependency_overrides[get_feedback_service] = lambda: feedback_service
    app.dependency_overrides[get_audit_service] = lambda: _NullAudit()
    return TestClient(app), trends, items


class TestTrendsEndpoints:
    def test_ingest_lists_and_detail(self) -> None:
        client = _client()
        ingested = client.post("/api/v1/trends/ingest", json={"signals": [TREND_BODY]})
        assert ingested.status_code == 200
        assert ingested.json() == {"created": 1, "duplicates": 0, "rejected": 0}
        rows = client.get("/api/v1/trends")
        assert rows.status_code == 200
        body = rows.json()
        assert len(body) == 1
        row = body[0]
        # the exit gate: every provenance field is on the wire
        for field in (
            "source_name",
            "geography",
            "period_start",
            "methodology",
            "limitations",
            "is_small_sample",
            "unit",
        ):
            assert field in row
        assert row["is_small_sample"] is True  # sample_metadata size 3 < 5
        detail = client.get(f"/api/v1/trends/{row['id']}")
        assert detail.status_code == 200
        assert detail.json()["topic"] == "ultrabook laptops"

    def test_reingestion_counts_duplicates(self) -> None:
        client = _client()
        client.post("/api/v1/trends/ingest", json={"signals": [TREND_BODY]})
        again = client.post("/api/v1/trends/ingest", json={"signals": [TREND_BODY]})
        assert again.json() == {"created": 0, "duplicates": 1, "rejected": 0}

    def test_invalid_payload_rejected_count(self) -> None:
        client = _client()
        bad = dict(TREND_BODY, unit="units_sold")  # the anti-masquerade guard
        response = client.post("/api/v1/trends/ingest", json={"signals": [bad]})
        assert response.json()["rejected"] == 1

    def test_viewer_cannot_ingest(self) -> None:
        client = _client(owner=False)
        response = client.post("/api/v1/trends/ingest", json={"signals": [TREND_BODY]})
        assert response.status_code == 403

    def test_label_endpoint(self) -> None:
        client = _client()
        response = client.get("/api/v1/trends/label")
        assert response.json()["label"] == "External technology signals — not sales data"

    def test_unknown_trend_is_404(self) -> None:
        client = _client()
        response = client.get(f"/api/v1/trends/{uuid.uuid4()}")
        assert response.status_code == 404


class TestFeedbackEndpoints:
    def _ingest(self, client: TestClient) -> None:
        response = client.post("/api/v1/feedback/ingest", json={"items": [ITEM_BODY]})
        assert response.status_code == 200
        assert response.json()["created"] == 1
        regen = client.post(
            "/api/v1/feedback/themes/regenerate",
            json={"category_slug": "laptops", "product_id": None},
        )
        assert regen.status_code == 200
        assert regen.json()["themes"] >= 1

    def test_ingest_sanitizes_and_themes_link(self) -> None:
        client = _client()
        self._ingest(client)
        items = client.get("/api/v1/feedback/items").json()
        assert items[0]["text_included"] is True
        assert "@" not in items[0]["text"]  # the sanitizer ran
        assert "hinge broke" in items[0]["text"]
        themes = client.get("/api/v1/feedback/themes").json()
        build = next(t for t in themes if t["theme"] == "build quality")
        assert build["stance"] == "negative"
        assert len(build["evidence_item_ids"]) >= 1  # FR-052's links
        assert build["is_small_sample"] is True

    def test_privacy_control_on_read(self) -> None:
        client = _client()
        hidden = dict(ITEM_BODY, external_ref="r-2", reuse_permitted=False)
        client.post("/api/v1/feedback/ingest", json={"items": [hidden]})
        rows = client.get("/api/v1/feedback/items").json()
        target = next(r for r in rows if r["external_ref"] == "r-2")
        assert target["text_included"] is False and target["text"] is None
        assert target["permission_basis"]  # provenance still visible

    def test_viewer_cannot_ingest_or_regen(self) -> None:
        client = _client(owner=False)
        assert (
            client.post("/api/v1/feedback/ingest", json={"items": [ITEM_BODY]}).status_code == 403
        )
        assert (
            client.post(
                "/api/v1/feedback/themes/regenerate", json={"category_slug": "laptops"}
            ).status_code
            == 403
        )

    def test_regen_requires_scope(self) -> None:
        client = _client()
        response = client.post("/api/v1/feedback/themes/regenerate", json={})
        assert response.status_code == 422


class TestDeleteEndpoints:
    def test_trend_delete_204_then_404(self) -> None:
        client, trends, _ = _client_with_world()
        created = client.post("/api/v1/trends/ingest", json={"signals": [TREND_BODY]})
        assert created.status_code == 200
        signal_id = client.get("/api/v1/trends").json()[0]["id"]
        assert client.delete(f"/api/v1/trends/{signal_id}").status_code == 204
        assert client.get("/api/v1/trends").json() == []
        assert client.delete(f"/api/v1/trends/{signal_id}").status_code == 404

    def test_feedback_item_delete_204_then_404(self) -> None:
        client, _, items = _client_with_world()
        created = client.post("/api/v1/feedback/ingest", json={"items": [ITEM_BODY]})
        assert created.status_code == 200
        item_id = client.get("/api/v1/feedback/items").json()[0]["id"]
        assert client.delete(f"/api/v1/feedback/items/{item_id}").status_code == 204
        assert client.get("/api/v1/feedback/items").json() == []
        assert client.delete(f"/api/v1/feedback/items/{item_id}").status_code == 404

    def test_deletes_require_a_write_role(self) -> None:
        # Role checks fire before existence checks: a viewer gets 403 even for
        # a random id, never a leaky 404-vs-403 distinction.
        client, _, _ = _client_with_world(owner=False)
        random_id = str(uuid.uuid4())
        assert client.delete(f"/api/v1/trends/{random_id}").status_code == 403
        assert client.delete(f"/api/v1/feedback/items/{random_id}").status_code == 403
