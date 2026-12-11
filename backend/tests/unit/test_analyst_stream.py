"""Analyst streaming + quotas (Phase 13, §13.8's streaming + §11.4 check 7).

The SSE endpoint runs the SAME grounded pipeline (validation, persistence,
audit happen exactly once, BEFORE the stream opens) and presents the stored
answer as start/delta/done events. The per-route rate limiter and the optional
daily run quota refuse honestly with 429 RATE_LIMITED.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from marketpulse.api.deps import get_analyst_service, get_membership_repository
from marketpulse.application.services.analyst import AnalystService
from marketpulse.application.services.deterministic_analyst import DeterministicAnalyst
from marketpulse.application.services.tool_gateway import ToolGateway
from marketpulse.config import Settings
from marketpulse.core.errors import AppError
from marketpulse.core.tenancy import TenantContext
from tests.fakes import (
    FakeAgentRunRepository,
    FakeAnalystToolCatalog,
    FakeAuditForTrends,
    FakeClock,
    FakeConversationRepository,
    FakeMembershipRepositoryWithUsers,
    FakeWorkspaceMemoryRepository,
    make_membership,
)

T0 = datetime(2026, 11, 26, 12, 0, 0, tzinfo=UTC)
OWNER_ID = uuid.uuid4()
ORG = uuid.uuid4()

CATALOGUE_OUTPUT = {
    "results": [
        {
            "id": "11111111-1111-1111-1111-111111111111",
            "label": "Zenbook 14",
            "brand": "Asus",
            "price": 999.0,
            "currency": "USD",
            "observed_at": "2026-11-25T10:00:00+00:00",
        },
    ],
    "citations": [
        {
            "entity_type": "product",
            "entity_id": "11111111-1111-1111-1111-111111111111",
            "label": "Zenbook 14",
            "url": None,
            "observed_at": "2026-11-25T10:00:00+00:00",
        },
    ],
    "limitations": "Only the customer's own active catalogue rows.",
}


class _FixedResolver:
    def __init__(self, ctx: TenantContext) -> None:
        self._ctx = ctx

    def resolve(self, headers: object) -> TenantContext | None:
        return self._ctx


def _service(
    *,
    daily_run_quota: int | None = None,
    runs: FakeAgentRunRepository | None = None,
) -> AnalystService:
    catalog = FakeAnalystToolCatalog()
    catalog.set("search_catalogue", CATALOGUE_OUTPUT)
    gateway = ToolGateway(catalog=catalog, audit=FakeAuditForTrends())
    return AnalystService(
        agent=DeterministicAnalyst(gateway),
        conversations=FakeConversationRepository(),
        runs=runs or FakeAgentRunRepository(),
        memories=FakeWorkspaceMemoryRepository(),
        audit=FakeAuditForTrends(),
        clock=FakeClock(T0),
        daily_run_quota=daily_run_quota,
    )


def _client(*, quota: int | None = None, attempts: int = 30) -> TestClient:
    memberships = FakeMembershipRepositoryWithUsers()
    memberships.add(make_membership(organization_id=ORG, user_id=OWNER_ID, role="owner"))
    ctx = TenantContext(organization_id=ORG, user_id=OWNER_ID)
    settings = Settings(
        _env_file=None,
        environment="test",
        log_level="WARNING",
        database_url=None,
        redis_url=None,
        analyst_daily_run_quota=quota,
        analyst_rate_limit_attempts=attempts,
        analyst_rate_limit_window_seconds=60,
    )
    service = _service(daily_run_quota=quota)  # ONE instance across the client's requests
    from marketpulse.main import create_app

    app = create_app(settings, tenant_resolver=_FixedResolver(ctx))
    app.dependency_overrides[get_membership_repository] = lambda: memberships
    app.dependency_overrides[get_analyst_service] = lambda: service
    return TestClient(app)


def _conversation_id(client: TestClient) -> str:
    return client.post("/api/v1/analyst/conversations", json={"title": "t"}).json()["id"]


def _events(response_text: str) -> list[tuple[str, dict]]:
    parsed: list[tuple[str, dict]] = []
    for block in response_text.split("\n\n"):
        if not block.strip():
            continue
        event = None
        data = ""
        for line in block.splitlines():
            if line.startswith("event: "):
                event = line[len("event: ") :]
            elif line.startswith("data: "):
                data = line[len("data: ") :]
        parsed.append((event or "", json.loads(data) if data else {}))
    return parsed


class TestStreamingAnswers:
    def test_stream_carries_start_deltas_and_a_done_payload(self) -> None:
        client = _client()
        conversation_id = _conversation_id(client)
        response = client.post(
            f"/api/v1/analyst/conversations/{conversation_id}/messages/stream",
            json={"question": "what do I sell?"},
        )
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        events = _events(response.text)
        kinds = [name for name, _ in events]
        assert kinds[0] == "start"
        assert kinds[-1] == "done"
        assert "delta" in kinds

        joined = "".join(payload.get("text", "") for name, payload in events if name == "delta")
        done = events[-1][1]
        assert done["message"]["content"] == joined
        assert done["message"]["citations"], "a factual answer must carry citations"
        assert done["run"]["status"] == "succeeded"

    def test_streamed_answer_is_the_persisted_one(self) -> None:
        client = _client()
        conversation_id = _conversation_id(client)
        streamed = client.post(
            f"/api/v1/analyst/conversations/{conversation_id}/messages/stream",
            json={"question": "what do I sell?"},
        )
        done = _events(streamed.text)[-1][1]
        detail = client.get(f"/api/v1/analyst/conversations/{conversation_id}").json()
        assert detail["messages"][-1]["content"] == done["message"]["content"]
        assert detail["messages"][-1]["run_id"] == done["message"]["run_id"]

    def test_stream_errors_surface_before_the_stream_opens(self) -> None:
        client = _client()
        missing = client.post(
            f"/api/v1/analyst/conversations/{uuid.uuid4()}/messages/stream",
            json={"question": "hello?"},
        )
        assert missing.status_code == 404


class TestAskRouteRateLimit:
    def test_bursting_the_ask_route_is_429(self) -> None:
        client = _client(attempts=2)
        conversation_id = _conversation_id(client)
        first = client.post(
            f"/api/v1/analyst/conversations/{conversation_id}/messages",
            json={"question": "what do I sell?"},
        )
        second = client.post(
            f"/api/v1/analyst/conversations/{conversation_id}/messages",
            json={"question": "what do I sell?"},
        )
        third = client.post(
            f"/api/v1/analyst/conversations/{conversation_id}/messages",
            json={"question": "what do I sell?"},
        )
        assert first.status_code == 200
        assert second.status_code == 200
        assert third.status_code == 429
        assert third.json()["error"]["code"] == "RATE_LIMITED"

    def test_the_stream_route_is_limited_too(self) -> None:
        client = _client(attempts=1)
        conversation_id = _conversation_id(client)
        assert (
            client.post(
                f"/api/v1/analyst/conversations/{conversation_id}/messages/stream",
                json={"question": "what do I sell?"},
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/api/v1/analyst/conversations/{conversation_id}/messages",
                json={"question": "what do I sell?"},
            ).status_code
            == 429
        )


class TestDailyRunQuota:
    def test_quota_refuses_honestly_at_the_limit(self) -> None:
        runs = FakeAgentRunRepository()
        service = _service(daily_run_quota=1, runs=runs)
        ctx = TenantContext(organization_id=ORG, user_id=OWNER_ID)
        conversation = service.create_conversation(ctx, title="t")
        _, run = asyncio.run(
            service.ask(ctx, conversation_id=conversation.id, question="what do I sell?")
        )
        assert run.status == "succeeded"
        with pytest.raises(AppError) as err:
            asyncio.run(service.ask(ctx, conversation_id=conversation.id, question="and prices?"))
        assert err.value.status_code == 429
        assert err.value.diagnostic == "ANALYST_DAILY_QUOTA_EXCEEDED"

    def test_no_quota_means_unlimited(self) -> None:
        service = _service(daily_run_quota=None)
        ctx = TenantContext(organization_id=ORG, user_id=OWNER_ID)
        conversation = service.create_conversation(ctx, title="t")
        for _ in range(3):
            _, run = asyncio.run(
                service.ask(ctx, conversation_id=conversation.id, question="what do I sell?")
            )
            assert run.status == "succeeded"
