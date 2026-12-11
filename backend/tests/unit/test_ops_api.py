"""The reports + monitoring-center API contracts over HTTP (Phase 13).

Real FastAPI routing + role enforcement with in-memory doubles behind the
overrides: the §14 Reports routes (create with the Idempotency-Key no-op, list,
detail, the markdown/CSV exports, owner-only delete), the §13.9 ops overview +
usage summary, the workflow REPLAY control (§9.1), and the audit-history
filters. Cross-tenant isolation is proven on real PostgreSQL in the live suite.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi.testclient import TestClient

from marketpulse.api.deps import (
    get_audit_event_repository,
    get_membership_repository,
    get_ops_service,
    get_report_service,
    get_workflow_service,
)
from marketpulse.application.ports.ops import LeaseView, OpsOverview, UsageCounts
from marketpulse.application.services.audit import AuditService
from marketpulse.application.services.ops import OpsService
from marketpulse.application.services.reports import ReportService
from marketpulse.application.services.workflows import WorkflowService
from marketpulse.config import Settings
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.audit import AuditAction
from tests.fakes import (
    FakeAuditEventRepository,
    FakeAuditForTrends,
    FakeClock,
    FakeMembershipRepositoryWithUsers,
    FakeOutboxRepository,
    FakeReportInputsProvider,
    FakeReportRepository,
    FakeWorkflowRunRepository,
    RecordingAuditWriter,
    make_membership,
)

T0 = datetime(2026, 11, 26, 9, 0, 0, tzinfo=UTC)
OWNER_ID = uuid.uuid4()
ORG = uuid.uuid4()


def _audit_event(action: Any) -> Any:
    from marketpulse.domain.entities import AuditEvent

    return AuditEvent(
        id=uuid.uuid4(),
        organization_id=ORG,
        actor_user_id=OWNER_ID,
        action=action.value if hasattr(action, "value") else str(action),
        entity_type="reports",
        entity_id=uuid.uuid4(),
        occurred_at=T0,
        request_id="req-test",
        metadata={},
    )


class _FixedResolver:
    def __init__(self, ctx: TenantContext) -> None:
        self._ctx = ctx

    def resolve(self, headers: object) -> TenantContext | None:
        return self._ctx


class _FakeOpsReader:
    def __init__(self, overview: OpsOverview) -> None:
        self._overview = overview
        self.orgs: list[uuid.UUID] = []

    def overview(self, org_id: uuid.UUID, now: datetime) -> OpsOverview:
        self.orgs.append(org_id)
        return self._overview


class _FakeUsageReader:
    def __init__(self, counts: UsageCounts) -> None:
        self._counts = counts

    def usage(self, org_id: uuid.UUID, since: datetime) -> UsageCounts:
        return self._counts


_OVERVIEW = OpsOverview(
    generated_at=T0,
    pending_outbox=2,
    failed_outbox=1,
    runs_by_status={"queued": 3, "failed": 1, "succeeded": 9},
    due_sources=1,
    sources_total=4,
    sources_never_synced=1,
    sources_failing=1,
    sources_stale=2,
    leases=(LeaseView(name="outbox_dispatcher", owner="worker-1", lease_until=T0, fresh=True),),
)


def _settings() -> Settings:
    return Settings(
        _env_file=None,
        environment="test",
        log_level="WARNING",
        database_url=None,
        redis_url=None,
        analyst_daily_run_quota=2,
    )


def _client(
    *,
    role: str = "owner",
    report_service: ReportService | None = None,
    ops_service: OpsService | None = None,
    workflow_service: WorkflowService | None = None,
    audit_rows: list[Any] | None = None,
) -> TestClient:
    memberships = FakeMembershipRepositoryWithUsers()
    memberships.add(make_membership(organization_id=ORG, user_id=OWNER_ID, role=role))
    app = _build_app()
    app.dependency_overrides[get_membership_repository] = lambda: memberships
    if report_service is not None:
        app.dependency_overrides[get_report_service] = lambda: report_service
    if ops_service is not None:
        app.dependency_overrides[get_ops_service] = lambda: ops_service
    if workflow_service is not None:
        app.dependency_overrides[get_workflow_service] = lambda: workflow_service
    if audit_rows is not None:
        app.dependency_overrides[get_audit_event_repository] = lambda: FakeAuditEventRepository(
            audit_rows
        )
    from fastapi.testclient import TestClient as _TC

    return _TC(app)


def _build_app() -> Any:
    from marketpulse.main import create_app

    return create_app(_settings(), tenant_resolver=_FixedResolver(_ctx()))


def _ctx() -> TenantContext:
    return TenantContext(organization_id=ORG, user_id=OWNER_ID)


def _report_service() -> tuple[ReportService, FakeReportRepository]:
    reports = FakeReportRepository()
    return (
        ReportService(
            reports=reports,
            inputs=FakeReportInputsProvider(),
            audit=FakeAuditForTrends(),
            clock=FakeClock(T0),
        ),
        reports,
    )


def _workflow_service() -> tuple[WorkflowService, FakeWorkflowRunRepository, RecordingAuditWriter]:
    runs = FakeWorkflowRunRepository()
    audit = RecordingAuditWriter()
    service = WorkflowService(
        runs=runs,
        outbox=FakeOutboxRepository(),
        audit=AuditService(audit),
        clock=FakeClock(T0),
        max_attempts=3,
    )
    return service, runs, audit


def _force_failed(runs: FakeWorkflowRunRepository, run_id: str) -> None:
    """Put the run into the terminal failed state (WorkflowRun is frozen)."""
    from dataclasses import replace as _dc_replace

    key = uuid.UUID(run_id)
    runs.runs[key] = _dc_replace(runs.runs[key], status="failed")


class TestReportsApi:
    def test_create_list_get_export_delete(self) -> None:
        service, _ = _report_service()
        client = _client(report_service=service)
        created = client.post("/api/v1/reports", json={"kind": "market_snapshot", "title": "Nov"})
        assert created.status_code == 201
        report_id = created.json()["id"]
        assert created.json()["created"] is True
        assert created.json()["report_version"] >= 1
        assert created.json()["limitations"]

        listed = client.get("/api/v1/reports")
        assert listed.status_code == 200 and len(listed.json()) == 1

        detail = client.get(f"/api/v1/reports/{report_id}")
        assert detail.status_code == 200
        assert detail.json()["kind"] == "market_snapshot"

        markdown = client.get(f"/api/v1/reports/{report_id}/export?format=markdown")
        assert markdown.status_code == 200
        assert "Nov" in markdown.text
        assert "attachment" in markdown.headers["content-disposition"]
        csv_export = client.get(f"/api/v1/reports/{report_id}/export?format=csv")
        assert csv_export.text.startswith("section,item_id")

        deleted = client.delete(f"/api/v1/reports/{report_id}")
        assert deleted.status_code == 204
        assert client.get(f"/api/v1/reports/{report_id}").status_code == 404

    def test_idempotency_key_returns_the_same_report_with_200(self) -> None:
        service, _ = _report_service()
        client = _client(report_service=service)
        first = client.post(
            "/api/v1/reports",
            json={"kind": "market_snapshot", "title": "A"},
            headers={"Idempotency-Key": "same-1"},
        )
        second = client.post(
            "/api/v1/reports",
            json={"kind": "market_snapshot", "title": "A"},
            headers={"Idempotency-Key": "same-1"},
        )
        assert first.status_code == 201
        assert second.status_code == 200
        assert first.json()["id"] == second.json()["id"]
        assert second.json()["created"] is False

    def test_unknown_kind_is_422_and_viewer_cannot_create(self) -> None:
        service, _ = _report_service()
        owner_client = _client(report_service=service)
        assert (
            owner_client.post(
                "/api/v1/reports", json={"kind": "profit_forecast", "title": "X"}
            ).status_code
            == 422
        )
        viewer_client = _client(role="viewer", report_service=service)
        assert (
            viewer_client.post(
                "/api/v1/reports", json={"kind": "market_snapshot", "title": "X"}
            ).status_code
            == 403
        )

    def test_viewer_cannot_delete_but_can_read(self) -> None:
        service, _ = _report_service()
        owner_client = _client(report_service=service)
        report_id = owner_client.post(
            "/api/v1/reports", json={"kind": "market_snapshot", "title": "A"}
        ).json()["id"]
        viewer_client = _client(role="viewer", report_service=service)
        assert viewer_client.get(f"/api/v1/reports/{report_id}").status_code == 200
        assert viewer_client.delete(f"/api/v1/reports/{report_id}").status_code == 403

    def test_unknown_export_format_is_422(self) -> None:
        service, _ = _report_service()
        client = _client(report_service=service)
        report_id = client.post(
            "/api/v1/reports", json={"kind": "market_snapshot", "title": "A"}
        ).json()["id"]
        assert client.get(f"/api/v1/reports/{report_id}/export?format=pdf").status_code == 422


class TestOpsOverviewApi:
    def test_owner_sees_the_monitoring_snapshot(self) -> None:
        reader = _FakeOpsReader(_OVERVIEW)
        service = OpsService(
            ops=reader, usage=_FakeUsageReader(UsageCounts(0, 0, 0, 0)), clock=FakeClock(T0)
        )
        response = _client(ops_service=service).get("/api/v1/ops/overview")
        assert response.status_code == 200
        body = response.json()
        assert body["pending_outbox"] == 2
        assert body["failed_outbox"] == 1
        assert body["runs_by_status"]["queued"] == 3
        assert body["sources_total"] == 4
        assert body["sources_stale"] == 2
        assert body["leases"][0]["fresh"] is True
        assert reader.orgs == [ORG]  # the org id came from the server-side context

    def test_viewer_is_403(self) -> None:
        service = OpsService(
            ops=_FakeOpsReader(_OVERVIEW),
            usage=_FakeUsageReader(UsageCounts(0, 0, 0, 0)),
            clock=FakeClock(T0),
        )
        viewer = _client(role="viewer", ops_service=service)
        assert viewer.get("/api/v1/ops/overview").status_code == 403


class TestUsageSummaryApi:
    def test_quota_math_is_honest(self) -> None:
        service = OpsService(
            ops=_FakeOpsReader(_OVERVIEW),
            usage=_FakeUsageReader(
                UsageCounts(agent_runs=1, workflow_runs=5, web_collections=2, reports=1)
            ),
            clock=FakeClock(T0),
        )
        response = _client(ops_service=service).get("/api/v1/usage/summary")
        assert response.status_code == 200
        body = response.json()
        assert body["agent_runs_today"] == 1
        assert body["analyst_daily_quota"] == 2
        assert body["analyst_quota_remaining"] == 1

    def test_no_quota_means_unlimited(self) -> None:
        service = OpsService(
            ops=_FakeOpsReader(_OVERVIEW),
            usage=_FakeUsageReader(
                UsageCounts(agent_runs=7, workflow_runs=0, web_collections=0, reports=0)
            ),
            clock=FakeClock(T0),
        )
        memberships = FakeMembershipRepositoryWithUsers()
        memberships.add(make_membership(organization_id=ORG, user_id=OWNER_ID, role="owner"))
        app = _build_app()
        app.dependency_overrides[get_membership_repository] = lambda: memberships
        app.dependency_overrides[get_ops_service] = lambda: service
        # a settings double without a quota
        from marketpulse.api.deps import get_app_settings

        unlimited = _settings().model_copy(update={"analyst_daily_run_quota": None})
        app.dependency_overrides[get_app_settings] = lambda: unlimited
        body = TestClient(app).get("/api/v1/usage/summary").json()
        assert body["analyst_daily_quota"] is None
        assert body["analyst_quota_remaining"] is None


class TestWorkflowReplayApi:
    def test_failed_run_is_replayed_as_a_new_run(self) -> None:
        service, runs, audit = _workflow_service()
        client = _client(workflow_service=service)
        enqueued = client.post(
            "/api/v1/workflows",
            json={"run_kind": "system.fail_transient", "payload": {"why": "demo"}},
            headers={"Idempotency-Key": "orig-1"},
        )
        run_id = enqueued.json()["workflow_run_id"]
        _force_failed(runs, run_id)
        replayed = client.post(f"/api/v1/workflows/{run_id}/replay")
        assert replayed.status_code == 200
        assert replayed.json()["duplicate"] is False
        new_id = replayed.json()["workflow_run_id"]
        assert new_id != run_id
        assert runs.runs[uuid.UUID(new_id)].run_kind == "system.fail_transient"
        assert runs.runs[uuid.UUID(new_id)].payload == {"why": "demo"}
        assert any(e["action"] == AuditAction.WORKFLOW_REPLAYED for e in audit.events)

    def test_second_replay_returns_the_same_new_run(self) -> None:
        service, runs, _ = _workflow_service()
        client = _client(workflow_service=service)
        run_id = client.post(
            "/api/v1/workflows",
            json={"run_kind": "system.fail_transient", "payload": {}},
            headers={"Idempotency-Key": "orig-2"},
        ).json()["workflow_run_id"]
        _force_failed(runs, run_id)
        first = client.post(f"/api/v1/workflows/{run_id}/replay").json()
        second = client.post(f"/api/v1/workflows/{run_id}/replay").json()
        assert second["duplicate"] is True
        assert second["workflow_run_id"] == first["workflow_run_id"]

    def test_non_failed_run_is_409_and_unknown_is_404(self) -> None:
        service, runs, _ = _workflow_service()
        client = _client(workflow_service=service)
        run_id = client.post(
            "/api/v1/workflows",
            json={"run_kind": "system.ping", "payload": {}},
            headers={"Idempotency-Key": "orig-3"},
        ).json()["workflow_run_id"]
        assert client.post(f"/api/v1/workflows/{run_id}/replay").status_code == 409
        assert client.post(f"/api/v1/workflows/{uuid.uuid4()}/replay").status_code == 404

    def test_viewer_is_403(self) -> None:
        service, runs, _ = _workflow_service()
        client = _client(workflow_service=service)
        run_id = client.post(
            "/api/v1/workflows",
            json={"run_kind": "system.fail_transient", "payload": {}},
            headers={"Idempotency-Key": "orig-4"},
        ).json()["workflow_run_id"]
        _force_failed(runs, run_id)
        viewer_client = _client(role="viewer", workflow_service=service)
        assert viewer_client.post(f"/api/v1/workflows/{run_id}/replay").status_code == 403


class TestAuditHistoryApi:
    def test_action_prefix_filter_and_offset(self) -> None:
        rows = [
            _audit_event(AuditAction.REPORT_GENERATED),
            _audit_event(AuditAction.WORKFLOW_ENQUEUED),
            _audit_event(AuditAction.WORKFLOW_REPLAYED),
        ]
        client = _client(audit_rows=rows)
        all_events = client.get("/api/v1/audit-events").json()
        assert len(all_events) == 3
        workflow_only = client.get(
            "/api/v1/audit-events", params={"action_prefix": "workflow."}
        ).json()
        assert len(workflow_only) == 2
        assert all(e["action"].startswith("workflow.") for e in workflow_only)
        paged = client.get("/api/v1/audit-events", params={"limit": 2, "offset": 1}).json()
        assert len(paged) == 2
