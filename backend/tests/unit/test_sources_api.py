"""The web-source API contracts over HTTP (Phase 6, 8.2).

Real FastAPI routing, real tenant resolution and role enforcement, in-memory
doubles behind the dependency overrides — exactly how the UI will drive the
lifecycle: register → inspect → approve → pause/resume → sync.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi.testclient import TestClient

from marketpulse.api.deps import (
    get_catalogue_service,
    get_membership_repository,
    get_web_inspection_connector,
    get_web_intake_service,
    get_workflow_service,
)
from marketpulse.application.services.audit import AuditService
from marketpulse.application.services.catalogue import CatalogueService
from marketpulse.application.services.web_sources import WebSourceIntakeService
from marketpulse.application.services.workflows import WorkflowService
from marketpulse.config import Settings
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.web_collection import (
    URL_DESTINATION_FORBIDDEN,
    TransientFetchError,
    UrlPolicyError,
    WebCollectPolicy,
)
from marketpulse.main import create_app
from tests.fakes import (
    FakeCategoryRepository,
    FakeClock,
    FakeLeaseStore,
    FakeMembershipRepositoryWithUsers,
    FakeOutboxRepository,
    FakeProductRepository,
    FakeSourceCapabilityRepository,
    FakeSourceRepository,
    FakeWebSourceRepository,
    FakeWorkflowRunRepository,
    RecordingAuditWriter,
    make_category,
    make_membership,
    make_source,
)

NOW = datetime(2026, 11, 22, 12, 0, 0, tzinfo=UTC)
OWNER_ID = uuid.uuid4()
VIEWER_ID = uuid.uuid4()
ORG = uuid.uuid4()


class _FixedResolver:
    def __init__(self, ctx: TenantContext) -> None:
        self._ctx = ctx

    def resolve(self, headers: object) -> TenantContext | None:
        return self._ctx


class FakeInspector:
    """Canned inspection outcome for the API seam."""

    def __init__(self, report: dict[str, Any] | None = None, error: Exception | None = None):
        self.report = report or {
            "extractor_version": "web-jsonld-v1",
            "pages_fetched": 1,
            "capabilities": {"list_products": ["verified", "2 products"]},
            "samples": [{"title": "A"}],
        }
        self.error = error

    def inspect_detailed(self, request: Any) -> dict[str, Any]:
        if self.error is not None:
            raise self.error
        return self.report


def _app(
    role: str = "owner", inspector: FakeInspector | None = None, ctx: TenantContext | None = None
) -> TestClient:
    ctx = ctx or TenantContext(
        organization_id=ORG, user_id=OWNER_ID if role == "owner" else VIEWER_ID
    )
    memberships = FakeMembershipRepositoryWithUsers()
    memberships.add(make_membership(organization_id=ORG, user_id=OWNER_ID, role="owner"))
    memberships.add(make_membership(organization_id=ORG, user_id=VIEWER_ID, role="viewer"))
    categories = FakeCategoryRepository()
    categories.add(make_category(slug="laptops", organization_id=ORG))
    intake = WebSourceIntakeService(
        web_sources=FakeWebSourceRepository(),
        capabilities=FakeSourceCapabilityRepository(),
        categories=categories,
        audit=AuditService(RecordingAuditWriter()),
        clock=FakeClock(NOW),
        inspection_policy=WebCollectPolicy(max_pages=2),
    )
    workflows = WorkflowService(
        runs=FakeWorkflowRunRepository(),
        outbox=FakeOutboxRepository(),
        audit=AuditService(RecordingAuditWriter()),
        clock=FakeClock(NOW),
        max_attempts=4,
        leases=FakeLeaseStore(),
    )
    settings = Settings(
        _env_file=None, environment="test", log_level="WARNING", database_url=None, redis_url=None
    )
    app = create_app(settings, tenant_resolver=_FixedResolver(ctx))
    catalogue = CatalogueService(
        categories=categories,
        sources=FakeSourceRepository(),
        products=FakeProductRepository(),
        audit=AuditService(RecordingAuditWriter()),
        clock=FakeClock(NOW),
    )
    app.dependency_overrides[get_catalogue_service] = lambda: catalogue
    app.dependency_overrides[get_membership_repository] = lambda: memberships
    app.dependency_overrides[get_web_intake_service] = lambda: intake
    app.dependency_overrides[get_web_inspection_connector] = lambda: (
        inspector if inspector is not None else FakeInspector()
    )
    app.dependency_overrides[get_workflow_service] = lambda: workflows
    return TestClient(app)


def _register(client: TestClient, url: str = "https://shop.example.com/catalog") -> str:
    response = client.post(
        "/api/v1/sources/web",
        json={"name": "Example Store", "source_url": url},
    )
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


class TestRegister:
    def test_registers_pending_and_returns_the_detail(self) -> None:
        client = _app()
        response = client.post(
            "/api/v1/sources/web",
            json={"name": "Example Store", "source_url": "https://shop.example.com"},
        )
        assert response.status_code == 201
        body = response.json()
        assert body["status"] == "pending"
        assert body["source_type"] == "web"

    def test_invalid_url_is_422_with_the_stable_code(self) -> None:
        client = _app()
        response = client.post(
            "/api/v1/sources/web",
            json={"name": "X", "source_url": "gopher://shop.example.com"},
        )
        assert response.status_code == 422
        # The envelope carries the human-readable cause (diagnostics are logs);
        # the stable code lives in the source row for persistent states.
        assert "http and https" in response.json()["error"]["message"]

    def test_viewer_cannot_register(self) -> None:
        client = _app(role="viewer")
        response = client.post(
            "/api/v1/sources/web",
            json={"name": "X", "source_url": "https://shop.example.com"},
        )
        assert response.status_code == 403


class TestInspect:
    def test_inspect_returns_the_report(self) -> None:
        client = _app()
        source_id = _register(client)
        response = client.post(f"/api/v1/sources/{source_id}/inspect")
        assert response.status_code == 200
        assert response.json()["capabilities"]["list_products"][0] == "verified"

    def test_forbidden_destination_is_422_with_the_code(self) -> None:
        client = _app(
            inspector=FakeInspector(
                error=UrlPolicyError("metadata", error_code=URL_DESTINATION_FORBIDDEN)
            )
        )
        source_id = _register(client)
        response = client.post(f"/api/v1/sources/{source_id}/inspect")
        assert response.status_code == 422
        # the source is BLOCKED now, with the stable code in its report:
        # that row is how the UI distinguishes persistent denials.
        detail = client.get(f"/api/v1/sources/{source_id}")
        assert detail.json()["status"] == "blocked"
        assert detail.json()["capability_report"]["error"] == "URL_DESTINATION_FORBIDDEN"

    def test_transient_failure_is_503(self) -> None:
        client = _app(inspector=FakeInspector(error=TransientFetchError("down")))
        source_id = _register(client)
        response = client.post(f"/api/v1/sources/{source_id}/inspect")
        assert response.status_code == 503

    def test_viewer_cannot_inspect(self) -> None:
        client = _app(role="viewer")
        source_id = _register(_app())
        response = client.post(f"/api/v1/sources/{source_id}/inspect")
        assert response.status_code == 403


class TestApprove:
    def _inspected(self, client: TestClient) -> str:
        source_id = _register(client)
        assert client.post(f"/api/v1/sources/{source_id}/inspect").status_code == 200
        return source_id

    def test_approve_binds_category_and_cadence(self) -> None:
        client = _app()
        source_id = self._inspected(client)
        response = client.post(
            f"/api/v1/sources/{source_id}/approve",
            json={"category_slug": "laptops", "cadence_seconds": 86_400},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "approved"
        assert body["sync_category_slug"] == "laptops"

    def test_unknown_category_is_404(self) -> None:
        client = _app()
        source_id = self._inspected(client)
        response = client.post(
            f"/api/v1/sources/{source_id}/approve",
            json={"category_slug": "nope", "cadence_seconds": None},
        )
        assert response.status_code == 404

    def test_approve_without_inspection_is_422(self) -> None:
        client = _app()
        source_id = _register(client)
        response = client.post(
            f"/api/v1/sources/{source_id}/approve",
            json={"category_slug": "laptops", "cadence_seconds": None},
        )
        assert response.status_code == 422


class TestPauseResumeSync:
    def _approved(self, client: TestClient) -> str:
        source_id = _register(client)
        assert client.post(f"/api/v1/sources/{source_id}/inspect").status_code == 200
        response = client.post(
            f"/api/v1/sources/{source_id}/approve",
            json={"category_slug": "laptops", "cadence_seconds": 86_400},
        )
        assert response.status_code == 200
        return source_id

    def test_pause_then_resume(self) -> None:
        client = _app()
        source_id = self._approved(client)
        assert client.post(f"/api/v1/sources/{source_id}/pause").json()["status"] == "paused"
        resumed = client.post(f"/api/v1/sources/{source_id}/resume").json()
        assert resumed["status"] == "approved"

    def test_pause_is_409_for_a_pending_source(self) -> None:
        client = _app()
        source_id = _register(client)
        response = client.post(f"/api/v1/sources/{source_id}/pause")
        assert response.status_code == 409

    def test_sync_answers_202_with_a_run(self) -> None:
        client = _app()
        source_id = self._approved(client)
        response = client.post(
            f"/api/v1/sources/{source_id}/sync",
            headers={"Idempotency-Key": "sync-key-1"},
        )
        assert response.status_code == 202
        body = response.json()
        assert body["duplicate"] is False
        assert uuid.UUID(body["workflow_run_id"])

    def test_sync_without_idempotency_key_is_422(self) -> None:
        client = _app()
        source_id = self._approved(client)
        response = client.post(f"/api/v1/sources/{source_id}/sync")
        assert response.status_code == 422

    def test_sync_is_409_for_a_pending_source(self) -> None:
        client = _app()
        source_id = _register(client)
        response = client.post(
            f"/api/v1/sources/{source_id}/sync",
            headers={"Idempotency-Key": "sync-key-2"},
        )
        assert response.status_code == 409


class TestReads:
    def test_detail_and_list(self) -> None:
        client = _app()
        source_id = _register(client)
        detail = client.get(f"/api/v1/sources/{source_id}")
        assert detail.status_code == 200
        assert detail.json()["id"] == source_id
        listed = client.get("/api/v1/sources")
        assert listed.status_code == 200
        # The catalogue LIST reads the sources table; in production register_web
        # inserts the SAME row (one row, two views). Mirror that here.
        row = make_source(name="Example Store", organization_id=ORG, source_type="web")
        from dataclasses import replace as _replace

        catalogue_repo = client.app.dependency_overrides[get_catalogue_service]().__dict__.get(
            "_sources"
        )
        assert catalogue_repo is not None
        catalogue_repo.add(_replace(row, id=uuid.UUID(source_id)))
        relisted = client.get("/api/v1/sources")
        assert any(s["id"] == source_id for s in relisted.json())

    def test_unknown_detail_is_404(self) -> None:
        client = _app()
        response = client.get(f"/api/v1/sources/{uuid.uuid4()}")
        assert response.status_code == 404

    def test_other_org_cannot_read(self) -> None:
        client = _app()
        source_id = _register(client)
        # a fully-wired app that resolves a DIFFERENT organization's context
        outside = _app(ctx=TenantContext(organization_id=uuid.uuid4(), user_id=OWNER_ID))
        response = outside.get(f"/api/v1/sources/{source_id}")
        assert response.status_code == 404


class TestSourceSchedule:
    """Phase 13 (§13.9): the monitoring-frequency editor's API contract."""

    def test_owner_sets_and_clears_the_cadence(self) -> None:
        client = _app()
        source_id = _register(client)
        assert client.post(f"/api/v1/sources/{source_id}/inspect").status_code == 200
        approved = client.post(
            f"/api/v1/sources/{source_id}/approve",
            json={"category_slug": "laptops", "cadence_seconds": None},
        )
        assert approved.status_code == 200

        updated = client.put(
            f"/api/v1/sources/{source_id}/schedule", json={"cadence_seconds": 86400}
        )
        assert updated.status_code == 200, updated.text
        assert updated.json()["sync_cadence_seconds"] == 86400
        assert updated.json()["next_sync_at"] is not None

        cleared = client.put(
            f"/api/v1/sources/{source_id}/schedule", json={"cadence_seconds": None}
        )
        assert cleared.status_code == 200
        assert cleared.json()["sync_cadence_seconds"] is None
        assert cleared.json()["next_sync_at"] is None

    def test_out_of_bounds_cadence_is_422(self) -> None:
        client = _app()
        source_id = _register(client)
        client.post(f"/api/v1/sources/{source_id}/inspect")
        client.post(
            f"/api/v1/sources/{source_id}/approve",
            json={"category_slug": "laptops", "cadence_seconds": None},
        )
        too_fast = client.put(f"/api/v1/sources/{source_id}/schedule", json={"cadence_seconds": 60})
        assert too_fast.status_code == 422

    def test_viewer_is_403(self) -> None:
        owner_client = _app(role="owner")
        source_id = _register(owner_client)
        owner_client.post(f"/api/v1/sources/{source_id}/inspect")
        owner_client.post(
            f"/api/v1/sources/{source_id}/approve",
            json={"category_slug": "laptops", "cadence_seconds": None},
        )
        viewer_client = _app(role="viewer")
        response = viewer_client.put(
            f"/api/v1/sources/{source_id}/schedule", json={"cadence_seconds": 86400}
        )
        assert response.status_code == 403
