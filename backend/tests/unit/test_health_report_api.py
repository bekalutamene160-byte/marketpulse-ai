"""v7: the plain-language system health report (GET /ops/health-report).

The research pattern this pins (Langfuse/LangSmith-style observability): a
dashboard where every row says STATUS + WHAT IT MEANS + WHAT TO DO — service
composition (statuses from signals) and the HTTP contract (probes merged) are
both covered here, so an owner who sees "something is broken" always gets an
answer instead of a mystery.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from fastapi.testclient import TestClient

from marketpulse.api.deps import get_membership_repository, get_ops_service, get_readiness_service
from marketpulse.application.ports.health import ProbeResult
from marketpulse.application.ports.ops import (
    AgentRunStats,
    HealthSignals,
    LeaseView,
    OpsOverview,
    UsageCounts,
)
from marketpulse.application.services.ops import OpsService
from marketpulse.application.services.readiness import ReadinessService
from marketpulse.config import Settings
from marketpulse.core.tenancy import TenantContext
from tests.fakes import FakeClock, make_membership

T0 = datetime(2026, 11, 28, 9, 0, 0, tzinfo=UTC)
ORG = uuid.uuid4()
OWNER = uuid.uuid4()

_OVERVIEW = OpsOverview(
    generated_at=T0,
    pending_outbox=2,
    failed_outbox=0,
    runs_by_status={"succeeded": 9},
    due_sources=1,
    sources_total=2,
    sources_never_synced=0,
    sources_failing=0,
    sources_stale=0,
    leases=(LeaseView(name="outbox_dispatcher", owner="worker-1", lease_until=T0, fresh=True),),
)


class _FakeOpsReader:
    def overview(self, org_id: uuid.UUID, now: datetime) -> OpsOverview:
        return _OVERVIEW


class _FakeUsageReader:
    def usage(self, org_id: uuid.UUID, since: datetime) -> UsageCounts:
        return UsageCounts(agent_runs=0, workflow_runs=0, web_collections=0, reports=0)


class _FakeHealthReader:
    def __init__(self, signals: HealthSignals) -> None:
        self._signals = signals

    def signals(self, org_id: uuid.UUID, since: datetime) -> HealthSignals:
        return self._signals


def _signals(
    *,
    workflow_total: int = 12,
    workflow_failed: int = 0,
    webhook_rejected: int = 0,
    agent: AgentRunStats | None = None,
) -> HealthSignals:
    return HealthSignals(
        workflow_total_24h=workflow_total,
        workflow_failed_24h=workflow_failed,
        webhook_rejected_24h=webhook_rejected,
        agent=agent
        or AgentRunStats(
            runs=5, succeeded=4, failed=1, abstained=1, avg_latency_ms=2100, tokens=4300
        ),
    )


def _service(signals: HealthSignals) -> OpsService:
    return OpsService(
        ops=_FakeOpsReader(),
        usage=_FakeUsageReader(),
        clock=FakeClock(T0),
        health=_FakeHealthReader(signals),
    )


def _row(checks: list[dict[str, str]], check_id: str) -> dict[str, str]:
    return next(c for c in checks if c["id"] == check_id)


class TestServiceComposition:
    def test_every_healthy_signal_is_ok_with_plain_language(self) -> None:
        data = _service(_signals()).health_report(
            TenantContext(organization_id=ORG, user_id=OWNER), {"database": "ok", "redis": "ok"}
        )
        checks = data["checks"]
        by_id = {c["id"]: c for c in checks}
        assert by_id["database"]["status"] == "ok"
        assert by_id["redis"]["status"] == "ok"
        assert by_id["worker"]["status"] == "ok"
        assert by_id["workflows"]["status"] == "ok"
        assert by_id["sources"]["status"] == "ok"
        assert by_id["webhooks"]["status"] == "ok"
        assert by_id["outbox"]["status"] == "ok"
        assert by_id["agent"]["status"] == "ok"
        for check in checks:
            assert check["what_it_means"].strip()
            assert check["what_to_do"].strip()
            assert check["title"].strip()

    def test_failures_flip_statuses_with_actionable_what_to_do(self) -> None:
        data = _service(_signals(workflow_failed=6, webhook_rejected=2)).health_report(
            TenantContext(organization_id=ORG, user_id=OWNER), {"database": "ok", "redis": "failed"}
        )
        by_id = {c["id"]: c for c in data["checks"]}
        assert by_id["redis"]["status"] == "fail"
        assert "Upstash" in by_id["redis"]["what_to_do"]
        assert by_id["workflows"]["status"] == "fail"
        assert "Open Workflows" in by_id["workflows"]["what_to_do"]
        assert by_id["webhooks"]["status"] == "fail"
        assert "secret" in by_id["webhooks"]["what_to_do"].lower()
        assert by_id["database"]["status"] == "ok"

    def test_missing_probe_reads_as_fail_not_as_ok(self) -> None:
        data = _service(_signals()).health_report(
            TenantContext(organization_id=ORG, user_id=OWNER), {}
        )
        by_id = {c["id"]: c for c in data["checks"]}
        assert by_id["database"]["status"] == "fail"
        assert by_id["redis"]["status"] == "fail"

    def test_agent_section_travels_with_the_report(self) -> None:
        data = _service(_signals()).health_report(
            TenantContext(organization_id=ORG, user_id=OWNER), {}
        )
        assert data["agent"] == {
            "runs": 5,
            "succeeded": 4,
            "failed": 1,
            "abstained": 1,
            "avg_latency_ms": 2100,
            "tokens": 4300,
        }


class _OkProbe:
    def __init__(self, name: str) -> None:
        self.name = name
        self.required = True

    async def check(self) -> ProbeResult:
        return ProbeResult("ok", detail="ping")


class _FixedResolver:
    def __init__(self, ctx: TenantContext) -> None:
        self._ctx = ctx

    def resolve(self, headers: object) -> TenantContext | None:
        return self._ctx


class TestHttpContract:
    def test_health_report_endpoint_returns_rows_and_agent_section(self) -> None:
        from marketpulse.main import create_app

        settings = Settings(_env_file=None, environment="test", log_level="WARNING")
        app = create_app(
            settings,
            tenant_resolver=_FixedResolver(TenantContext(organization_id=ORG, user_id=OWNER)),
        )
        from tests.fakes import FakeMembershipRepositoryWithUsers

        memberships = FakeMembershipRepositoryWithUsers()
        memberships.add(make_membership(organization_id=ORG, user_id=OWNER, role="owner"))
        app.dependency_overrides[get_membership_repository] = lambda: memberships
        app.dependency_overrides[get_ops_service] = lambda: _service(_signals())
        app.dependency_overrides[get_readiness_service] = lambda: ReadinessService(
            probes=[_OkProbe("database"), _OkProbe("redis")], timeout_seconds=1
        )
        response = TestClient(app).get("/api/v1/ops/health-report")
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["agent"]["runs"] == 5
        ids = {check["id"] for check in body["checks"]}
        assert {
            "database",
            "redis",
            "worker",
            "workflows",
            "sources",
            "webhooks",
            "outbox",
            "agent",
        } <= ids
        for check in body["checks"]:
            assert check["status"] in ("ok", "warn", "fail")
            assert check["what_it_means"] and check["what_to_do"]
