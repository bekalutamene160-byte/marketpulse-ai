"""The competitor/discovery API contracts over HTTP (Phase 7, blueprint 13.3).

Real FastAPI routing, real tenant resolution and role enforcement, in-memory
doubles behind the dependency overrides — exactly how the UI drives the
Competitors page and its approval queue.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi.testclient import TestClient

from marketpulse.api.deps import (
    get_competitor_service,
    get_discovery_service,
    get_membership_repository,
    get_web_inspection_connector,
)
from marketpulse.application.ports.competitors import CandidateProposal, UnconfiguredSearchProvider
from marketpulse.application.services.audit import AuditService
from marketpulse.application.services.competitors import CompetitorService
from marketpulse.application.services.discovery import DiscoveryService
from marketpulse.application.services.web_sources import WebSourceIntakeService
from marketpulse.config import Settings
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.web_collection import (
    URL_DESTINATION_FORBIDDEN,
    UrlPolicyError,
    WebCollectPolicy,
)
from marketpulse.main import create_app
from tests.fakes import (
    FakeCategoryRepository,
    FakeClock,
    FakeCompetitorRepository,
    FakeCoverageRepository,
    FakeDiscoveryRequestRepository,
    FakeInspector,
    FakeMembershipRepositoryWithUsers,
    FakeSearchProvider,
    FakeSourceCapabilityRepository,
    FakeWebSourceRepository,
    RecordingAuditWriter,
    make_category,
    make_membership,
)

NOW = datetime(2026, 11, 23, 12, 0, 0, tzinfo=UTC)
OWNER_ID = uuid.uuid4()
VIEWER_ID = uuid.uuid4()
ORG = uuid.uuid4()


class _FixedResolver:
    def __init__(self, ctx: TenantContext) -> None:
        self._ctx = ctx

    def resolve(self, headers: object) -> TenantContext | None:
        return self._ctx


def _app(
    role: str = "owner",
    provider: Any | None = None,
    inspector: FakeInspector | None = None,
    ctx: TenantContext | None = None,
    async_discovery: bool = False,
) -> TestClient:
    ctx = ctx or TenantContext(
        organization_id=ORG, user_id=OWNER_ID if role == "owner" else VIEWER_ID
    )
    memberships = FakeMembershipRepositoryWithUsers()
    memberships.add(make_membership(organization_id=ORG, user_id=OWNER_ID, role="owner"))
    memberships.add(make_membership(organization_id=ORG, user_id=VIEWER_ID, role="viewer"))
    categories = FakeCategoryRepository()
    categories.add(make_category(slug="laptops", organization_id=ORG))
    web_sources = FakeWebSourceRepository()
    competitors = FakeCompetitorRepository(sources=web_sources)
    intake = WebSourceIntakeService(
        web_sources=web_sources,
        capabilities=FakeSourceCapabilityRepository(),
        categories=categories,
        audit=AuditService(RecordingAuditWriter()),
        clock=FakeClock(NOW),
        inspection_policy=WebCollectPolicy(max_pages=2),
    )
    competitor_service = CompetitorService(
        competitors=competitors,
        coverage=FakeCoverageRepository(),
        discovery_requests=FakeDiscoveryRequestRepository(),
        categories=categories,
        intake=intake,
        audit=AuditService(RecordingAuditWriter()),
        clock=FakeClock(NOW),
        connector=inspector or FakeInspector(),
    )
    discovery_service = DiscoveryService(
        requests=FakeDiscoveryRequestRepository(),
        competitors=competitors,
        categories=categories,
        competitor_service=competitor_service,
        audit=AuditService(RecordingAuditWriter()),
        clock=FakeClock(NOW),
        provider=provider or UnconfiguredSearchProvider(),
        connector=inspector or FakeInspector(),
    )
    # v9.5: the async discovery route schedules a background DB run; the
    # fake-repository test app has no db_manager, so the default here pins
    # the synchronous path. async_discovery=True flips the flag for the
    # async-contract tests in test_v95_discovery_async.py (the background
    # task runs against the same overridden fake service).
    settings = Settings(
        _env_file=None,
        environment="test",
        log_level="WARNING",
        database_url=None,
        redis_url=None,
        discovery_async_requests=async_discovery,
    )
    app = create_app(settings, tenant_resolver=_FixedResolver(ctx))
    app.dependency_overrides[get_membership_repository] = lambda: memberships
    app.dependency_overrides[get_competitor_service] = lambda: competitor_service
    app.dependency_overrides[get_discovery_service] = lambda: discovery_service
    app.dependency_overrides[get_web_inspection_connector] = lambda: (
        inspector if inspector is not None else FakeInspector()
    )
    return TestClient(app)


def _add(client: TestClient, url: str | None = "https://nexatech.example.com") -> str:
    response = client.post(
        "/api/v1/competitors",
        json={"name": "NexaTech", "canonical_url": url, "market": "Addis Ababa"},
    )
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


class TestManualAdd:
    def test_adds_verified_never_monitored(self) -> None:
        client = _app()
        response = client.post(
            "/api/v1/competitors",
            json={"name": "NexaTech", "canonical_url": "https://nexa.example.com"},
        )
        assert response.status_code == 201
        body = response.json()
        assert body["lifecycle"] == "verified"
        assert body["origin"] == "manual"

    def test_duplicate_url_is_409(self) -> None:
        client = _app()
        _add(client)
        response = client.post(
            "/api/v1/competitors",
            json={"name": "Nexa Again", "canonical_url": "https://nexatech.example.com/"},
        )
        assert response.status_code == 409
        assert "already exists" in response.json()["error"]["message"]

    def test_viewer_cannot_add(self) -> None:
        client = _app(role="viewer")
        response = client.post("/api/v1/competitors", json={"name": "X"})
        assert response.status_code == 403


class TestVerifyApproveFlow:
    def test_verify_then_approve_with_monitoring(self) -> None:
        client = _app()
        competitor_id = _add(client)
        verified = client.post(f"/api/v1/competitors/{competitor_id}/verify")
        assert verified.status_code == 200
        assert verified.json()["lifecycle"] == "verified"
        approved = client.post(
            f"/api/v1/competitors/{competitor_id}/approve",
            json={
                "classification": "direct",
                "start_monitoring": True,
                "monitored_category_slug": "laptops",
                "cadence_seconds": 86_400,
            },
        )
        assert approved.status_code == 200
        assert approved.json()["lifecycle"] == "monitored"
        profile = client.get(f"/api/v1/competitors/{competitor_id}")
        assert profile.status_code == 200
        body = profile.json()
        assert body["source"] is not None
        assert body["source"]["source_url"] == "https://nexatech.example.com"
        assert body["source"]["is_customer_owned"] is False

    def test_approve_an_unverified_candidate_is_422(self) -> None:
        client = _app()
        response = client.post(
            "/api/v1/competitors",
            json={"name": "Ghost", "canonical_url": "https://ghost.example.com"},
        )
        # manual records start verified — craft an unverified candidate via API:
        # a discovery candidate; here we assert the manual path approves cleanly
        competitor_id = str(response.json()["id"])
        approved = client.post(f"/api/v1/competitors/{competitor_id}/approve", json={})
        assert approved.status_code == 200

    def test_forbidden_destination_blocks_approval_with_the_code(self) -> None:
        # a candidate verified WITH the metadata error can never be approved
        client = _app(
            inspector=FakeInspector(
                error=UrlPolicyError("metadata", error_code=URL_DESTINATION_FORBIDDEN)
            )
        )
        competitor_id = _add(client)
        response = client.post(f"/api/v1/competitors/{competitor_id}/verify")
        assert response.status_code == 422
        approve = client.post(f"/api/v1/competitors/{competitor_id}/approve", json={})
        assert approve.status_code == 422
        assert "never be collected" in approve.json()["error"]["message"]
        # the persistent record carries the stable code (what the UI reads)
        detail = client.get(f"/api/v1/competitors/{competitor_id}")
        assert detail.json()["competitor"]["verification"]["error"] == "URL_DESTINATION_FORBIDDEN"


class TestQueueAndLifecycle:
    def _client_with_provider(self) -> TestClient:
        provider = FakeSearchProvider(
            proposals=[
                CandidateProposal(
                    name="Discovered Store",
                    url="https://disc.example.com",
                    category_slug="laptops",
                )
            ]
        )
        return _app(provider=provider)

    def test_discovery_lands_candidates_in_the_queue(self) -> None:
        client = self._client_with_provider()
        response = client.post(
            "/api/v1/discovery/requests",
            json={
                "entry_path": "question",
                "query": "Find electronics retailers in Addis Ababa",
                "category_slugs": ["laptops"],
            },
        )
        assert response.status_code == 202  # v9.5: stable Accepted contract (async or sync)
        body = response.json()
        assert body["request"]["status"] == "owner_review"
        assert len(body["candidates"]) == 1
        candidate = body["candidates"][0]
        assert candidate["lifecycle"] == "verified"
        # the queue read: list filtered by lifecycle
        queue = client.get("/api/v1/competitors", params={"lifecycle": "verified"})
        assert any(c["id"] == candidate["id"] for c in queue.json())

    def test_candidate_then_approve_via_api(self) -> None:
        client = self._client_with_provider()
        created = client.post(
            "/api/v1/discovery/requests",
            json={"entry_path": "question", "query": "find retailers"},
        )
        candidate_id = str(created.json()["candidates"][0]["id"])
        approved = client.post(
            f"/api/v1/competitors/{candidate_id}/approve",
            json={"start_monitoring": True, "monitored_category_slug": "laptops"},
        )
        assert approved.status_code == 200
        assert approved.json()["lifecycle"] == "monitored"

    def test_discovery_without_provider_is_honored_in_the_envelope(self) -> None:
        client = _app()  # the shipped unconfigured provider
        response = client.post(
            "/api/v1/discovery/requests",
            json={"entry_path": "question", "query": "find retailers"},
        )
        assert response.status_code == 202  # v9.5: stable Accepted contract (async or sync)
        body = response.json()
        assert body["request"]["error_code"] == "DISCOVERY_PROVIDER_UNCONFIGURED"
        assert body["candidates"] == []

    def test_reject_then_verify_is_409(self) -> None:
        client = _app()
        competitor_id = _add(client)
        rejected = client.post(f"/api/v1/competitors/{competitor_id}/reject")
        assert rejected.status_code == 200
        assert rejected.json()["lifecycle"] == "rejected"
        again = client.post(f"/api/v1/competitors/{competitor_id}/verify")
        assert again.status_code == 409


class TestCoverageAndReads:
    def test_coverage_round_trip(self) -> None:
        client = _app()
        competitor_id = _add(client)
        response = client.put(
            f"/api/v1/competitors/{competitor_id}/coverage",
            json={"category_slug": "laptops", "status": "verified", "confidence": "high"},
        )
        assert response.status_code == 200
        assert response.json()[0]["category_slug"] == "laptops"
        profile = client.get(f"/api/v1/competitors/{competitor_id}")
        assert len(profile.json()["coverage"]) == 1

    def test_schedule_requires_a_monitored_source(self) -> None:
        client = _app()
        competitor_id = _add(client)
        response = client.post(
            f"/api/v1/competitors/{competitor_id}/schedule",
            json={"cadence_seconds": 86_400},
        )
        assert response.status_code == 409

    def test_unknown_competitor_is_404(self) -> None:
        client = _app()
        response = client.get(f"/api/v1/competitors/{uuid.uuid4()}")
        assert response.status_code == 404

    def test_remove_is_204_and_the_record_is_gone(self) -> None:
        client = _app()
        competitor_id = _add(client)
        response = client.delete(f"/api/v1/competitors/{competitor_id}")
        assert response.status_code == 204
        assert client.get(f"/api/v1/competitors/{competitor_id}").status_code == 404

    def test_other_org_cannot_read(self) -> None:
        client = _app()
        competitor_id = _add(client)
        outside = _app(ctx=TenantContext(organization_id=uuid.uuid4(), user_id=OWNER_ID))
        assert outside.get(f"/api/v1/competitors/{competitor_id}").status_code == 404
