"""Unit tests for the workflow + admin API contracts (Phase 5, blueprint 14.2).

Real FastAPI routing, real tenant resolution and role enforcement, in-memory
doubles behind the dependency overrides — same shape as the import API tests.
The blueprint contracts under test: 202 Accepted with a workflow_run_id, a
REQUIRED Idempotency-Key header, duplicate detection, the 409 on terminal
cancellation, and the owner/admin gate on the admin views.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from fastapi.testclient import TestClient

from marketpulse.api.deps import get_membership_repository, get_workflow_service
from marketpulse.application.services.audit import AuditService
from marketpulse.application.services.workflows import WorkflowService
from marketpulse.config import Settings
from marketpulse.core.tenancy import TenantContext
from marketpulse.main import create_app
from tests.fakes import (
    FakeClock,
    FakeLeaseStore,
    FakeMembershipRepositoryWithUsers,
    FakeOutboxRepository,
    FakeWorkflowRunRepository,
    RecordingAuditWriter,
    make_membership,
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


def _app(role: str) -> tuple[TestClient, FakeWorkflowRunRepository, FakeOutboxRepository]:
    ctx = TenantContext(organization_id=ORG, user_id=OWNER_ID if role == "owner" else VIEWER_ID)
    memberships = FakeMembershipRepositoryWithUsers()
    memberships.add(make_membership(organization_id=ORG, user_id=OWNER_ID, role="owner"))
    memberships.add(make_membership(organization_id=ORG, user_id=VIEWER_ID, role="viewer"))
    runs = FakeWorkflowRunRepository()
    outbox = FakeOutboxRepository()
    settings = Settings(
        _env_file=None, environment="test", log_level="WARNING", database_url=None, redis_url=None
    )
    app = create_app(settings, tenant_resolver=_FixedResolver(ctx))
    service = WorkflowService(
        runs=runs,
        outbox=outbox,
        audit=AuditService(RecordingAuditWriter()),
        clock=FakeClock(NOW),
        max_attempts=4,
        leases=FakeLeaseStore(),
    )
    app.dependency_overrides[get_workflow_service] = lambda: service
    app.dependency_overrides[get_membership_repository] = lambda: memberships
    return TestClient(app, raise_server_exceptions=False), runs, outbox


def _enqueue(client: TestClient, **overrides: object) -> object:
    body = {"run_kind": "system.ping", **overrides}  # type: ignore[arg-type]
    return client.post(
        "/api/v1/workflows",
        json=body,
        headers={"Idempotency-Key": "test-key-1"},
    )


def test_enqueue_answers_202_with_workflow_run_id() -> None:
    client, runs, outbox = _app("owner")
    response = _enqueue(client, payload={"hello": "world"})
    assert response.status_code == 202
    body = response.json()
    assert body["status"] == "queued" and body["duplicate"] is False
    assert uuid.UUID(body["workflow_run_id"]) in runs.runs
    assert len(outbox.events) == 1  # the publication was created in the same tx


def test_idempotency_key_header_is_required() -> None:
    client, runs, _ = _app("owner")
    response = client.post("/api/v1/workflows", json={"run_kind": "system.ping"})
    assert response.status_code == 422  # FastAPI: required header missing
    assert runs.runs == {}


def test_repeated_key_is_reported_as_duplicate() -> None:
    client, runs, outbox = _app("owner")
    first = _enqueue(client)
    second = _enqueue(client)
    assert first.json()["duplicate"] is False
    assert second.json()["duplicate"] is True
    assert second.json()["workflow_run_id"] == first.json()["workflow_run_id"]
    assert len(runs.runs) == 1 and len(outbox.events) == 1


def test_enqueue_rejects_unknown_kind_and_viewer_role() -> None:
    client, runs, _ = _app("owner")
    bad_kind = _enqueue(client, run_kind="phase9.alerts")
    assert bad_kind.status_code == 422
    viewer, viewer_runs, _ = _app("viewer")
    forbidden = _enqueue(viewer)
    assert forbidden.status_code == 403
    assert viewer_runs.runs == {}


def test_get_run_returns_steps_and_404_for_unknown() -> None:
    client, runs, _ = _app("owner")
    enqueued = _enqueue(client)
    run_id = enqueued.json()["workflow_run_id"]
    detail = client.get(f"/api/v1/workflows/{run_id}")
    assert detail.status_code == 200
    assert [s["step_name"] for s in detail.json()["steps"]] == ["echo", "echo"]
    missing = client.get(f"/api/v1/workflows/{uuid.uuid4()}")
    assert missing.status_code == 404


def test_cancel_conflicts_once_terminal() -> None:
    client, _, _ = _app("owner")
    run_id = _enqueue(client).json()["workflow_run_id"]
    cancelled = client.post(f"/api/v1/workflows/{run_id}/cancel")
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"
    again = client.post(f"/api/v1/workflows/{run_id}/cancel")
    assert again.status_code == 409
    assert client.post(f"/api/v1/workflows/{uuid.uuid4()}/cancel").status_code == 404


def test_admin_views_are_owner_admin_only() -> None:
    owner_client, runs, outbox = _app("owner")
    ok = owner_client.get("/api/v1/admin/worker-health")
    assert ok.status_code == 200 and ok.json()["runs_by_status"] == {}
    failed = owner_client.get("/api/v1/admin/failed-jobs")
    assert failed.status_code == 200 and failed.json()["runs"] == []

    viewer_client, _, _ = _app("viewer")
    assert viewer_client.get("/api/v1/admin/worker-health").status_code == 403
    assert viewer_client.get("/api/v1/admin/failed-jobs").status_code == 403


def test_failed_jobs_lists_failed_runs_with_error_context() -> None:
    client, runs, outbox = _app("owner")
    enqueued = _enqueue(client)
    run = runs.runs[uuid.UUID(enqueued.json()["workflow_run_id"])]
    from dataclasses import replace

    runs.runs[run.id] = replace(
        run,
        status="failed",
        attempts=4,
        error_code="WORKFLOW_RETRY_EXHAUSTED",
        error_message="simulated exhaustion",
    )
    body = client.get("/api/v1/admin/failed-jobs").json()
    assert body["runs"][0]["error_code"] == "WORKFLOW_RETRY_EXHAUSTED"
    assert body["outbox_events"] == []
