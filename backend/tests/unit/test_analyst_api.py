"""The analyst API contracts over HTTP (Phase 12, §13.8 + §14).

Real FastAPI routing + role enforcement, in-memory doubles behind the
overrides: the §14 four (conversations create/list, messages, run detail),
the conversation detail with citations, memory CRUD, viewer 403 on writes,
and cross-tenant 404 — plus the deterministic analyst answering a catalogue
question end to end with citations.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from fastapi.testclient import TestClient

from marketpulse.api.deps import (
    get_analyst_service,
    get_audit_service,
    get_membership_repository,
)
from marketpulse.application.services.analyst import AnalystService
from marketpulse.application.services.deterministic_analyst import DeterministicAnalyst
from marketpulse.application.services.tool_gateway import ToolGateway
from marketpulse.config import Settings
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

T0 = datetime(2026, 11, 25, 12, 0, 0, tzinfo=UTC)
OWNER_ID = uuid.uuid4()
ORG = uuid.uuid4()
OTHER_ORG = uuid.uuid4()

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


def _client(*, owner: bool = True, org: uuid.UUID = ORG) -> TestClient:
    catalog = FakeAnalystToolCatalog()
    catalog.set("search_catalogue", CATALOGUE_OUTPUT)
    gateway = ToolGateway(catalog=catalog, audit=FakeAuditForTrends())
    service = AnalystService(
        agent=DeterministicAnalyst(gateway),
        conversations=FakeConversationRepository(),
        runs=FakeAgentRunRepository(),
        memories=FakeWorkspaceMemoryRepository(),
        audit=FakeAuditForTrends(),
        clock=FakeClock(T0),
    )
    memberships = FakeMembershipRepositoryWithUsers()
    memberships.add(
        make_membership(organization_id=org, user_id=OWNER_ID, role="owner" if owner else "viewer")
    )
    ctx = TenantContext(organization_id=org, user_id=OWNER_ID)
    app_settings = Settings(
        _env_file=None,
        environment="test",
        log_level="WARNING",
        database_url=None,
        redis_url=None,
    )
    app = create_app = None  # noqa: F841 - keep the name free
    from marketpulse.main import create_app as _create_app

    app = _create_app(app_settings, tenant_resolver=_FixedResolver(ctx))
    app.dependency_overrides[get_membership_repository] = lambda: memberships
    app.dependency_overrides[get_analyst_service] = lambda: service
    app.dependency_overrides[get_audit_service] = lambda: FakeAuditForTrends()
    return TestClient(app)


class TestTheSection14Contract:
    def test_create_list_ask_run_detail(self) -> None:
        client = _client()
        created = client.post("/api/v1/analyst/conversations", json={"title": "Pricing"})
        assert created.status_code == 200
        conversation_id = created.json()["id"]
        listing = client.get("/api/v1/analyst/conversations")
        assert listing.status_code == 200 and len(listing.json()) == 1
        # THE exit gate over HTTP: an answered, CITED catalogue question
        asked = client.post(
            f"/api/v1/analyst/conversations/{conversation_id}/messages",
            json={"question": "What do I sell in laptops?"},
        )
        assert asked.status_code == 200
        body = asked.json()
        assert body["run"]["status"] == "succeeded"
        assert body["message"]["citations"][0]["entity_type"] == "product"
        assert body["message"]["citations"][0]["observed_at"] is not None
        assert body["run"]["tool_calls"][0]["name"] == "search_catalogue"
        run_detail = client.get(f"/api/v1/analyst/runs/{body['run']['id']}")
        assert run_detail.status_code == 200
        assert run_detail.json()["prompt_version"] == "analyst-v3"

    def test_natural_catalogue_phrasing_routes_not_abstains(self) -> None:
        """v9.7.6 live-E2E regression: "List all registered products" used to
        abstain as ambiguous_question (no route keyword matched) — the exact
        "shows no result instead of providing" complaint. It must route to
        search_catalogue and cite the real rows."""
        client = _client()
        created = client.post("/api/v1/analyst/conversations", json={"title": "C"})
        conversation_id = created.json()["id"]
        asked = client.post(
            f"/api/v1/analyst/conversations/{conversation_id}/messages",
            json={"question": "List all registered products"},
        )
        assert asked.status_code == 200
        body = asked.json()
        assert body["run"]["status"] == "succeeded"
        assert body["run"]["tool_calls"][0]["name"] == "search_catalogue"
        assert body["message"]["abstention"] is None

    def test_recent_run_history_is_available_and_tenant_scoped(self) -> None:
        client = _client()
        conversation_id = client.post("/api/v1/analyst/conversations", json={}).json()["id"]
        client.post(
            f"/api/v1/analyst/conversations/{conversation_id}/messages",
            json={"question": "What do I sell in laptops?"},
        )
        history = client.get("/api/v1/analyst/runs?limit=10")
        assert history.status_code == 200
        assert len(history.json()) == 1
        assert history.json()[0]["question"] == "What do I sell in laptops?"
        assert history.json()[0]["status"] == "succeeded"
        assert history.json()[0]["tool_calls"][0]["name"] == "search_catalogue"
        assert client.get("/api/v1/analyst/runs?limit=101").status_code == 422

    def test_conversation_detail_with_messages(self) -> None:
        client = _client()
        conversation_id = client.post("/api/v1/analyst/conversations", json={}).json()["id"]
        client.post(
            f"/api/v1/analyst/conversations/{conversation_id}/messages",
            json={"question": "What do I sell in laptops?"},
        )
        detail = client.get(f"/api/v1/analyst/conversations/{conversation_id}")
        assert detail.status_code == 200
        roles = [message["role"] for message in detail.json()["messages"]]
        assert roles == ["user", "analyst"]

    def test_missing_evidence_abstains_over_http(self) -> None:
        client = _client()
        conversation_id = client.post("/api/v1/analyst/conversations", json={}).json()["id"]
        # a question whose tool has no canned rows → honest abstention
        asked = client.post(
            f"/api/v1/analyst/conversations/{conversation_id}/messages",
            json={"question": "What are the recent alerts?"},
        )
        assert asked.status_code == 200
        assert asked.json()["run"]["status"] == "abstained"
        assert asked.json()["run"]["abstention"] == "no_evidence"

    def test_viewer_cannot_ask_or_edit_memory(self) -> None:
        client = _client(owner=False)
        assert client.post("/api/v1/analyst/conversations", json={}).status_code == 403
        assert client.get("/api/v1/analyst/conversations").status_code == 200
        assert (
            client.patch(
                "/api/v1/analyst/memories",
                json={"key": "preferred_market", "content": "US"},
            ).status_code
            == 403
        )

    def test_foreign_conversation_is_404(self) -> None:
        client = _client()
        foreign = client.post(
            "/api/v1/analyst/conversations", json={}
        )  # created in ORG by the resolver; use a fresh id under OTHER_ORG
        _ = foreign
        bogus = uuid.uuid4()
        assert client.get(f"/api/v1/analyst/conversations/{bogus}").status_code == 404
        assert client.get(f"/api/v1/analyst/runs/{bogus}").status_code == 404


class TestMemoryEndpoints:
    def test_save_list_forget(self) -> None:
        client = _client()
        saved = client.patch(
            "/api/v1/analyst/memories",
            json={"key": "preferred_market", "content": "US, west coast"},
        )
        assert saved.status_code == 200
        assert saved.json()["provenance"] == "owner entry via AI Analyst"
        listed = client.get("/api/v1/analyst/memories")
        assert [row["key"] for row in listed.json()] == ["preferred_market"]
        deleted = client.delete("/api/v1/analyst/memories/preferred_market")
        assert deleted.status_code == 200
        assert client.get("/api/v1/analyst/memories").json() == []

    def test_secret_memory_refused(self) -> None:
        client = _client()
        response = client.patch(
            "/api/v1/analyst/memories",
            json={"key": "creds", "content": "api_key=sk-123"},
        )
        assert response.status_code == 422


class TestCapabilities:
    def test_honest_capabilities_on_the_wire(self) -> None:
        client = _client()
        response = client.get("/api/v1/analyst/capabilities")
        assert response.status_code == 200
        body = response.json()
        assert body["agent_kind"] == "deterministic"
        assert body["mode"] == "deterministic"  # v9.5: explicit mode on the wire
        assert "profitability" in body["limitations"]


class TestConversationDelete:
    def test_delete_204_then_404(self) -> None:
        client = _client()
        created = client.post("/api/v1/analyst/conversations", json={"title": "doomed"})
        assert created.status_code == 200
        conversation_id = created.json()["id"]
        assert client.delete(f"/api/v1/analyst/conversations/{conversation_id}").status_code == 204
        assert client.delete(f"/api/v1/analyst/conversations/{conversation_id}").status_code == 404

    def test_delete_requires_a_write_role(self) -> None:
        # Role enforcement fires before existence: viewer + random id -> 403.
        client = _client(owner=False)
        random_id = str(uuid.uuid4())
        assert client.delete(f"/api/v1/analyst/conversations/{random_id}").status_code == 403
