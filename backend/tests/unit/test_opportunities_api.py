"""The opportunities API contracts over HTTP (Phase 11, §13.7 + §14 + FR-061).

Real FastAPI routing, tenant resolution and role enforcement, in-memory doubles
behind the overrides — how the §14 contract drives the system: the ranked list,
the detail with its reproducible breakdown, refresh (owner-only), the review
PATCH (owner-only), and the FR-061 settings (GET for members, PATCH owner-only).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from marketpulse.api.deps import (
    get_audit_service,
    get_membership_repository,
    get_opportunity_service,
)
from marketpulse.application.services.audit import AuditService
from marketpulse.application.services.opportunities import OpportunityService
from marketpulse.config import Settings
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.opportunities import DEFAULT_WEIGHTS, CategoryInputs
from marketpulse.main import create_app
from tests.fakes import (
    FakeAuditForTrends,
    FakeClock,
    FakeMembershipRepositoryWithUsers,
    FakeOpportunityInputsProvider,
    FakeOpportunityRepository,
    FakeOpportunitySettingsRepository,
    make_membership,
)

T0 = datetime(2026, 11, 25, 12, 0, 0, tzinfo=UTC)
OWNER_ID = uuid.uuid4()
ORG = uuid.uuid4()

SETTINGS_BODY = {
    "weights": dict(DEFAULT_WEIGHTS),
    "fit_categories": [{"slug": "laptops", "display_name": "Laptops", "fit": 0.8}],
    "location": "US",
    "customer_segment": "prosumers",
}

INPUTS = CategoryInputs(
    category_slug="laptops",
    display_name="Laptops",
    business_fit=0.8,
    product_count=1,
    negative_themes=(("battery life", 6),),
    positive_themes=(("display", 2),),
    trend_signals=(("ultrabook laptops", 71.5, False),),
    newest_evidence_at=T0 - timedelta(days=2),
)


class _FixedResolver:
    def __init__(self, ctx: TenantContext) -> None:
        self._ctx = ctx

    def resolve(self, headers: object) -> TenantContext | None:
        return self._ctx


class _NullAudit(AuditService):
    def __init__(self) -> None:
        pass

    def record(self, **kwargs) -> None:  # noqa: ANN003 - test double
        return


def _client(*, owner: bool = True) -> TestClient:
    repository = FakeOpportunityRepository()
    provider = FakeOpportunityInputsProvider()
    settings = FakeOpportunitySettingsRepository()
    provider.set(ORG, "laptops", INPUTS)
    service = OpportunityService(
        opportunities=repository,
        settings=settings,
        inputs=provider,
        audit=FakeAuditForTrends(),
        clock=FakeClock(T0),
    )
    memberships = FakeMembershipRepositoryWithUsers()
    memberships.add(
        make_membership(organization_id=ORG, user_id=OWNER_ID, role="owner" if owner else "viewer")
    )
    ctx = TenantContext(organization_id=ORG, user_id=OWNER_ID)
    app_settings = Settings(
        _env_file=None,
        environment="test",
        log_level="WARNING",
        database_url=None,
        redis_url=None,
    )
    app = create_app(app_settings, tenant_resolver=_FixedResolver(ctx))
    app.dependency_overrides[get_membership_repository] = lambda: memberships
    app.dependency_overrides[get_opportunity_service] = lambda: service
    app.dependency_overrides[get_audit_service] = lambda: _NullAudit()
    return TestClient(app)


def _refreshed(client: TestClient) -> dict:
    configured = client.patch("/api/v1/opportunities/settings", json=SETTINGS_BODY)
    assert configured.status_code == 200
    response = client.post("/api/v1/opportunities/refresh")
    assert response.status_code == 200
    assert response.json()["generated"] == 1
    rows = client.get("/api/v1/opportunities").json()
    assert len(rows) == 1
    return rows[0]


class TestOpportunitiesEndpoints:
    def test_refresh_and_ranked_list(self) -> None:
        client = _client()
        row = _refreshed(client)
        assert row["status"] == "new" and row["score_version"] == 1
        # the exit gate on the wire: breakdown with weights, score reproducible
        breakdown = row["factor_breakdown"]
        assert len(breakdown) == 6
        assert all("weight" in item and "available" in item for item in breakdown)
        missing = [item for item in breakdown if not item["available"]]
        assert {item["key"] for item in missing} == {"maturity_availability", "price_position"}
        # reproduce the score from the wire payload
        numerator = sum(item["weight"] * item["value"] for item in breakdown if item["available"])
        denominator = sum(item["weight"] for item in breakdown if item["available"])
        assert abs(100 * numerator / denominator - row["score"]) < 0.05

    def test_detail_and_evidence(self) -> None:
        client = _client()
        row = _refreshed(client)
        detail = client.get(f"/api/v1/opportunities/{row['id']}")
        assert detail.status_code == 200
        assert detail.json()["why"].startswith("Category 'Laptops' flagged")
        evidence = client.get(f"/api/v1/opportunities/{row['id']}/evidence").json()
        kinds = {item["kind"] for item in evidence}
        assert kinds == {"supporting", "contradicting"}

    def test_review_patch_with_notes(self) -> None:
        client = _client()
        row = _refreshed(client)
        patched = client.patch(
            f"/api/v1/opportunities/{row['id']}/status",
            json={"status": "under_review", "owner_notes": "check suppliers"},
        )
        assert patched.status_code == 200
        assert patched.json()["status"] == "under_review"
        assert patched.json()["owner_notes"] == "check suppliers"
        bad = client.patch(f"/api/v1/opportunities/{row['id']}/status", json={"status": "maybe"})
        assert bad.status_code == 422

    def test_viewer_cannot_write(self) -> None:
        client = _client(owner=False)
        assert client.post("/api/v1/opportunities/refresh").status_code == 403
        assert client.patch("/api/v1/opportunities/settings", json=SETTINGS_BODY).status_code == 403
        assert client.get("/api/v1/opportunities").status_code == 200  # reads fine

    def test_unknown_opportunity_404(self) -> None:
        client = _client()
        response = client.get(f"/api/v1/opportunities/{uuid.uuid4()}")
        assert response.status_code == 404


class TestSettingsEndpoints:
    def test_defaults_then_update_then_used_by_refresh(self) -> None:
        client = _client()
        defaults = client.get("/api/v1/opportunities/settings")
        assert defaults.status_code == 200
        assert defaults.json()["weights"] == dict(DEFAULT_WEIGHTS)
        updated = client.patch("/api/v1/opportunities/settings", json=SETTINGS_BODY)
        assert updated.status_code == 200
        assert updated.json()["fit_categories"][0]["slug"] == "laptops"
        # the refreshed candidate uses the configured category
        row = _refreshed(client)
        assert row["category_slug"] == "laptops"

    def test_invalid_weights_rejected(self) -> None:
        client = _client()
        bad = dict(SETTINGS_BODY)
        bad["weights"] = {**DEFAULT_WEIGHTS, "local_gap": -1}
        response = client.patch("/api/v1/opportunities/settings", json=bad)
        assert response.status_code == 422

    def test_factor_vocabulary_and_limitations(self) -> None:
        client = _client()
        factors = client.get("/api/v1/opportunities/factors").json()
        assert len(factors) == 6
        assert all(item["weight"] > 0 for item in factors)
        limits = client.get("/api/v1/opportunities/limitations").json()
        assert "No profitability is claimed" in limits["limitations"]
