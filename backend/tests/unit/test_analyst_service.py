"""The analyst service use cases (Phase 12, §11.2 + ADR-018 + §11.7).

The exit gate at the service layer: catalogue/price/competitor questions are
answered WITH citations (via the gateway-guarded tools); missing evidence
abstains with a reason; a failing agent yields the UNAVAILABLE path while the
record shows exactly what failed; memories obey the §11.7 rules; the grounding
check refuses uncited factual answers.
"""

from __future__ import annotations

import dataclasses
import uuid
from datetime import UTC, datetime

import pytest

from marketpulse.application.ports.analyst import AgentTurnRequest, AgentTurnResult
from marketpulse.application.services.analyst import UNAVAILABLE_TEXT, AnalystService
from marketpulse.application.services.deterministic_analyst import DeterministicAnalyst
from marketpulse.application.services.tool_gateway import ToolGateway
from marketpulse.core.errors import AppError
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.analyst import DEFAULT_BUDGETS, RunStatus
from tests.fakes import (
    FakeAgentRunRepository,
    FakeAnalystToolCatalog,
    FakeAuditForTrends,
    FakeClock,
    FakeConversationRepository,
    FakeWorkspaceMemoryRepository,
)

T0 = datetime(2026, 11, 25, 12, 0, 0, tzinfo=UTC)
ORG = uuid.uuid4()
USER = uuid.uuid4()
CTX = TenantContext(organization_id=ORG, user_id=USER)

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


def _service(
    catalog: FakeAnalystToolCatalog | None = None,
    agent: object | None = None,
) -> tuple[AnalystService, FakeConversationRepository, FakeAgentRunRepository]:
    catalog = catalog or FakeAnalystToolCatalog()
    audit = FakeAuditForTrends()
    gateway = ToolGateway(catalog=catalog, audit=audit)
    resolved_agent: object = agent or DeterministicAnalyst(gateway)
    conversations = FakeConversationRepository()
    runs = FakeAgentRunRepository()
    service = AnalystService(
        agent=resolved_agent,  # type: ignore[arg-type]
        conversations=conversations,
        runs=runs,
        memories=FakeWorkspaceMemoryRepository(),
        audit=audit,
        clock=FakeClock(T0),
    )
    return service, conversations, runs


class TestCrossPageDeterministicRouting:
    async def test_reports_question_lists_reports_without_creating_one(self) -> None:
        catalog = FakeAnalystToolCatalog()
        catalog.set(
            "list_reports",
            {
                "results": [
                    {
                        "id": "r1",
                        "label": "Weekly snapshot",
                        "kind": "market_snapshot",
                        "status": "draft",
                        "observed_at": "2026-11-25",
                    }
                ],
                "citations": [
                    {"entity_type": "report", "entity_id": "r1", "label": "Weekly snapshot"}
                ],
                "limitations": "Stored report snapshots reflect generation-time evidence.",
            },
        )
        gateway = ToolGateway(catalog=catalog, audit=FakeAuditForTrends())
        agent = DeterministicAnalyst(gateway)
        request = AgentTurnRequest(
            run_id=uuid.uuid4(),
            organization_id=ORG,
            user_id=USER,
            question="Show my recent reports",
            history=(),
            workspace_memories=(),
            budgets=DEFAULT_BUDGETS,
            allowlisted_tools=frozenset(),
        )

        result = await agent.answer(request)

        assert result.status == RunStatus.SUCCEEDED.value
        assert catalog.calls[0][1] == "list_reports"
        assert all(call[1] != "create_report_draft" for call in catalog.calls)
        assert result.citations[0]["entity_id"] == "r1"

    async def test_report_details_question_uses_exact_report_id(self) -> None:
        catalog = FakeAnalystToolCatalog()
        report_id = uuid.uuid4()
        catalog.set(
            "get_report_details",
            {
                "results": [
                    {
                        "id": str(report_id),
                        "label": "Weekly snapshot",
                        "kind": "market_snapshot",
                        "sections": [{"title": "Executive summary", "rows": [{"count": 3}]}],
                    }
                ],
                "citations": [
                    {
                        "entity_type": "report",
                        "entity_id": str(report_id),
                        "label": "Weekly snapshot",
                    }
                ],
                "limitations": "Stored snapshot only.",
            },
        )
        gateway = ToolGateway(catalog=catalog, audit=FakeAuditForTrends())
        agent = DeterministicAnalyst(gateway)
        request = AgentTurnRequest(
            run_id=uuid.uuid4(),
            organization_id=ORG,
            user_id=USER,
            question=f"Open report details {report_id}",
            history=(),
            workspace_memories=(),
            budgets=DEFAULT_BUDGETS,
            allowlisted_tools=frozenset(),
        )

        result = await agent.answer(request)

        assert result.status == RunStatus.SUCCEEDED.value
        assert catalog.calls[0] == (ORG, "get_report_details", {"report_id": str(report_id)})
        assert "Executive summary" in result.text
        assert result.citations[0]["entity_id"] == str(report_id)

    async def test_dashboard_question_uses_workspace_snapshot_tool(self) -> None:
        catalog = FakeAnalystToolCatalog()
        catalog.set(
            "get_dashboard_overview",
            {
                "results": [
                    {
                        "id": str(ORG),
                        "label": "NexaTech",
                        "active_products": 12,
                        "competitors": 3,
                        "connected_sources": 4,
                        "observed_at": "2026-11-25",
                    }
                ],
                "citations": [
                    {"entity_type": "workspace", "entity_id": str(ORG), "label": "NexaTech"}
                ],
                "limitations": "Counts are not sales or market share.",
            },
        )
        gateway = ToolGateway(catalog=catalog, audit=FakeAuditForTrends())
        agent = DeterministicAnalyst(gateway)
        request = AgentTurnRequest(
            run_id=uuid.uuid4(),
            organization_id=ORG,
            user_id=USER,
            question="Give me an overview of my dashboard",
            history=(),
            workspace_memories=(),
            budgets=DEFAULT_BUDGETS,
            allowlisted_tools=frozenset(),
        )

        result = await agent.answer(request)

        assert result.status == RunStatus.SUCCEEDED.value
        assert catalog.calls[0][1] == "get_dashboard_overview"
        assert "active products: 12" in result.text


class TestGroundedAnswers:
    async def test_catalogue_question_answered_with_citations(self) -> None:
        # THE exit gate: the agent answers catalogue questions with evidence.
        catalog = FakeAnalystToolCatalog()
        catalog.set("search_catalogue", CATALOGUE_OUTPUT)
        service, _, runs = _service(catalog)
        conversation = service.create_conversation(CTX, title="t")
        message, run = await service.ask(
            CTX, conversation_id=conversation.id, question="What do I sell in laptops?"
        )
        assert message.role == "analyst"
        assert "stored evidence shows" in message.content
        assert message.citations[0]["entity_type"] == "product"
        assert message.citations[0]["observed_at"] is not None  # FR-073's timestamp
        assert run.status == RunStatus.SUCCEEDED.value
        assert run.provider == "stub" and run.prompt_version == "analyst-v3"
        assert run.tool_calls and run.tool_calls[0]["name"] == "search_catalogue"
        # the run's answer is reproducible from its stored record
        stored = runs.get(run.id, ORG)
        assert stored is not None and stored.answer_text == message.content

    async def test_run_history_is_newest_first_and_tenant_scoped(self) -> None:
        catalog = FakeAnalystToolCatalog()
        catalog.set("search_catalogue", CATALOGUE_OUTPUT)
        service, _, _ = _service(catalog)
        conversation = service.create_conversation(CTX, title="history")
        _, first = await service.ask(
            CTX, conversation_id=conversation.id, question="What do I sell in laptops?"
        )
        history = service.list_runs(CTX, limit=10)
        assert len(history) == 1
        assert history[0].id == first.id
        assert history[0].question == "What do I sell in laptops?"
        assert service.list_runs(TenantContext(organization_id=uuid.uuid4(), user_id=USER)) == []

    async def test_price_question_routes_to_price_tool(self) -> None:
        catalog = FakeAnalystToolCatalog()
        catalog.set(
            "compare_product_prices",
            {
                "results": [
                    {
                        "id": "s1",
                        "label": "source s1",
                        "price": 999.0,
                        "currency": "USD",
                        "observed_at": "2026-11-25T09:00:00+00:00",
                    },
                ],
                "citations": [
                    {
                        "entity_type": "observation",
                        "entity_id": "s1",
                        "label": "source s1",
                        "observed_at": "2026-11-25",
                    }
                ],
                "limitations": "no margin/cost data exists",
            },
        )
        service, _, _ = _service(catalog)
        conversation = service.create_conversation(CTX)
        _, run = await service.ask(
            CTX,
            conversation_id=conversation.id,
            question="Compare prices for 11111111-1111-1111-1111-111111111111",
        )
        assert run.status == RunStatus.SUCCEEDED.value
        assert run.tool_calls[0]["name"] == "compare_product_prices"

    async def test_product_name_resolves_from_catalogue_before_price_lookup(self) -> None:
        catalog = FakeAnalystToolCatalog()
        catalog.set("search_catalogue", CATALOGUE_OUTPUT)
        catalog.set(
            "compare_product_prices",
            {
                "results": [
                    {
                        "id": "source-1",
                        "label": "competitor source",
                        "price": 925.0,
                        "currency": "USD",
                        "observed_at": "2026-11-25T09:00:00+00:00",
                    }
                ],
                "citations": [
                    {
                        "entity_type": "observation",
                        "entity_id": "source-1",
                        "label": "competitor source",
                        "observed_at": "2026-11-25T09:00:00+00:00",
                    }
                ],
                "limitations": "Only comparable observations returned by the matching service.",
            },
        )
        service, _, _ = _service(catalog)
        conversation = service.create_conversation(CTX)
        message, run = await service.ask(
            CTX,
            conversation_id=conversation.id,
            question="Compare competitor prices for Zenbook 14",
        )
        assert run.status == RunStatus.SUCCEEDED.value
        assert [call[1] for call in catalog.calls] == ["search_catalogue", "compare_product_prices"]
        assert "competitor source" in message.content

    async def test_competitor_overview_lists_saved_competitors(self) -> None:
        catalog = FakeAnalystToolCatalog()
        catalog.set(
            "list_competitors",
            {
                "results": [
                    {
                        "id": "comp-1",
                        "label": "Lenovo Store",
                        "lifecycle": "monitored",
                        "market": "Addis Ababa",
                        "category_coverage": [{"category_slug": "laptops", "status": "verified"}],
                    }
                ],
                "citations": [
                    {"entity_type": "competitor", "entity_id": "comp-1", "label": "Lenovo Store"}
                ],
                "limitations": "Registered competitors only; no product-level assortment or prices implied.",
            },
        )
        service, _, _ = _service(catalog)
        conversation = service.create_conversation(CTX)
        message, run = await service.ask(
            CTX,
            conversation_id=conversation.id,
            question="Give me a competitor overview.",
        )
        assert run.status == RunStatus.SUCCEEDED.value
        assert run.tool_calls[0]["name"] == "list_competitors"
        assert "Lenovo Store" in message.content
        assert "lifecycle monitored" in message.content
        assert "market Addis Ababa" in message.content

    async def test_competitor_monitoring_suggestion_uses_competitor_register(self) -> None:
        catalog = FakeAnalystToolCatalog()
        catalog.set(
            "list_competitors",
            {"results": [], "citations": [], "limitations": "Registered competitor records only."},
        )
        service, _, _ = _service(catalog)
        conversation = service.create_conversation(CTX)
        _, run = await service.ask(
            CTX,
            conversation_id=conversation.id,
            question="Summarize my registered competitors and their monitoring status.",
        )
        assert run.tool_calls[0]["name"] == "list_competitors"
        assert run.status == RunStatus.ABSTAINED.value

    async def test_news_coverage_trend_is_not_mislabeled_as_search_interest(self) -> None:
        catalog = FakeAnalystToolCatalog()
        catalog.set(
            "search_global_trends",
            {
                "results": [
                    {
                        "id": "trend-1",
                        "label": "AI laptops",
                        "topic": "AI laptops",
                        "geography": "Global",
                        "value": 14.0,
                        "measure": "news_coverage",
                        "unit": "indexed_articles_per_week",
                        "source_name": "Google News",
                        "observed_at": "2026-11-25",
                    }
                ],
                "citations": [
                    {
                        "entity_type": "trend",
                        "entity_id": "trend-1",
                        "label": "AI laptops",
                        "observed_at": "2026-11-25",
                    }
                ],
                "limitations": "News coverage is not sales or proof of local demand.",
            },
        )
        service, _, _ = _service(catalog)
        conversation = service.create_conversation(CTX)
        message, run = await service.ask(
            CTX,
            conversation_id=conversation.id,
            question="What global trend signals are saved?",
        )
        assert run.status == RunStatus.SUCCEEDED.value
        assert "news_coverage: 14.0 indexed_articles_per_week" in message.content
        assert "interest 14.0/100" not in message.content

    async def test_competitor_question_without_identity_asks_focused_clarification(self) -> None:
        service, _, _ = _service()
        conversation = service.create_conversation(CTX)
        message, run = await service.ask(
            CTX,
            conversation_id=conversation.id,
            question="How is my competitor positioned?",
        )
        assert run.status == RunStatus.ABSTAINED.value
        assert run.abstention == "ambiguous_question"
        assert "Which registered competitor" in message.content

    async def test_broad_price_question_asks_for_a_specific_product(self) -> None:
        catalog = FakeAnalystToolCatalog()
        catalog.set("search_catalogue", CATALOGUE_OUTPUT)
        service, _, _ = _service(catalog)
        conversation = service.create_conversation(CTX)
        message, run = await service.ask(
            CTX, conversation_id=conversation.id, question="How are my prices doing?"
        )
        assert run.status == RunStatus.ABSTAINED.value
        assert run.abstention == "ambiguous_question"
        assert "Zenbook 14" in message.content
        assert run.tool_calls[0]["name"] == "search_catalogue"
        assert message.citations[0]["entity_type"] == "product"

    async def test_missing_evidence_abstains_with_reason(self) -> None:
        service, _, runs = _service()  # no canned outputs → empty results
        conversation = service.create_conversation(CTX)
        message, run = await service.ask(
            CTX, conversation_id=conversation.id, question="What do I sell in laptops?"
        )
        assert run.status == RunStatus.ABSTAINED.value
        assert run.abstention == "no_evidence"
        assert message.abstention == "no_evidence"
        assert "cannot answer that from the stored evidence" in message.content

    async def test_off_topic_question_asks_for_clarification(self) -> None:
        service, _, _ = _service()
        conversation = service.create_conversation(CTX)
        _, run = await service.ask(
            CTX, conversation_id=conversation.id, question="What is the meaning of life?"
        )
        assert run.status == RunStatus.ABSTAINED.value
        assert run.abstention == "ambiguous_question"


class TestTheOutagePath:
    async def test_failing_agent_yields_unavailable_and_records_it(self) -> None:
        # ADR-018: the outage path — an honest run record + user message. ANY
        # failure mode (timeout, bug) lands here; core stays operational.
        class _ExplodingAgent:
            agent_kind = "llm"

            async def answer(self, request: object) -> AgentTurnResult:
                raise RuntimeError("provider timeout")

        service, _, runs = _service(agent=_ExplodingAgent())
        conversation = service.create_conversation(CTX)
        message, run = await service.ask(
            CTX, conversation_id=conversation.id, question="What do I sell?"
        )
        assert run.status == RunStatus.UNAVAILABLE.value
        assert run.error_code == "RuntimeError"
        assert message.content == UNAVAILABLE_TEXT
        stored = runs.get(run.id, ORG)
        assert stored is not None and stored.status == "unavailable"


class TestGroundingCheck:
    """v9 semantics: an ungrounded answer gets ONE corrective retry; if the
    model still cannot comply the turn lands as an HONEST FAILED run (never a
    500 — the owner saw an API error banner on every non-compliant answer)."""

    @staticmethod
    def _uncited(text: str = "The Zenbook costs 999.") -> AgentTurnResult:
        return AgentTurnResult(
            text=text,
            status="succeeded",
            abstention=None,
            citations=(),
            confidence=None,
            tool_calls=(),
            limitations="",
        )

    @staticmethod
    def _grounded(text: str = "The stored evidence shows 999.") -> AgentTurnResult:
        from marketpulse.application.ports.analyst import ToolCallRecord

        return AgentTurnResult(
            text=text,
            status="succeeded",
            abstention=None,
            citations=(
                {
                    "entity_type": "observation",
                    "entity_id": "s1",
                    "label": "source s1",
                    "observed_at": "2026-11-25",
                },
            ),
            confidence=0.9,
            tool_calls=(
                ToolCallRecord(name="search_catalogue", latency_ms=5, ok=True, rows=1, error=None),
            ),
            limitations="",
        )

    async def test_uncited_then_corrected_recovers(self) -> None:
        from tests.fakes import ScriptedAnalystAgent

        agent = ScriptedAnalystAgent([self._uncited(), self._grounded()])
        service, _, runs = _service(agent=agent)
        conversation = service.create_conversation(CTX)
        message, run = await service.ask(CTX, conversation_id=conversation.id, question="anything")
        assert run.status == RunStatus.SUCCEEDED.value
        assert "stored evidence shows" in message.content
        # the corrective retry SAW the problem text
        assert "[SYSTEM CORRECTION]" in agent.requests[1].question
        assert "must cite evidence" in agent.requests[1].question
        # the audit trail keeps BOTH attempts' tool calls
        assert len(run.tool_calls) == 1

    async def test_uncited_twice_is_an_honest_failed_run(self) -> None:
        from tests.fakes import ScriptedAnalystAgent

        agent = ScriptedAnalystAgent([self._uncited(), self._uncited()])
        service, _, runs = _service(agent=agent)
        conversation = service.create_conversation(CTX)
        message, run = await service.ask(CTX, conversation_id=conversation.id, question="anything")
        assert run.status == RunStatus.FAILED.value
        assert run.error_code == "ANALYST_NOT_GROUNDED"
        assert "could not produce a properly cited answer" in message.content
        stored = runs.get(run.id, ORG)
        assert stored is not None and stored.status == "failed"

    async def test_abstention_without_reason_twice_is_honest_failure(self) -> None:
        from tests.fakes import ScriptedAnalystAgent

        bad = AgentTurnResult(
            text="I cannot say.",
            status="abstained",
            abstention=None,
            citations=(),
            confidence=None,
            tool_calls=(),
            limitations="",
        )
        agent = ScriptedAnalystAgent([bad, bad])
        service, _, _ = _service(agent=agent)
        conversation = service.create_conversation(CTX)
        message, run = await service.ask(CTX, conversation_id=conversation.id, question="anything")
        assert run.status == RunStatus.FAILED.value
        assert "could not produce a properly cited answer" in message.content

    async def test_retry_provider_error_is_honest_failure(self) -> None:
        class _RetryExplodes:
            agent_kind = "scripted"
            calls = 0

            async def answer(self, request: object) -> AgentTurnResult:
                self.calls += 1
                if self.calls == 1:
                    return self._uncited()  # type: ignore[attr-defined]
                raise RuntimeError("provider died mid-retry")

        agent = _RetryExplodes()
        agent._uncited = self._uncited  # type: ignore[attr-defined]
        service, _, _ = _service(agent=agent)
        conversation = service.create_conversation(CTX)
        message, run = await service.ask(CTX, conversation_id=conversation.id, question="anything")
        assert run.status == RunStatus.FAILED.value
        assert agent.calls == 2
        assert "could not produce a properly cited answer" in message.content

    async def test_token_usage_from_agent_is_persisted_on_the_run(self) -> None:
        """FR-075: provider token usage lands in the run record, not a hardcoded None.

        v9.7.2 regression: the success path stamped ``token_usage = None`` even
        when the LLM agent reported real usage, so cost accounting was blind on
        the exact path that spends tokens. The service must persist whatever
        the agent reports (and leave None when the deterministic stub spends
        nothing)."""
        from tests.fakes import ScriptedAnalystAgent

        grounded = dataclasses.replace(
            self._grounded(), token_usage={"input_tokens": 1200, "output_tokens": 350}
        )
        agent = ScriptedAnalystAgent([grounded])
        service, _, runs = _service(agent=agent)
        conversation = service.create_conversation(CTX)
        _, run = await service.ask(CTX, conversation_id=conversation.id, question="anything")
        assert run.token_usage == {"input_tokens": 1200, "output_tokens": 350}
        stored = runs.get(run.id, ORG)
        assert stored is not None
        assert stored.token_usage == {"input_tokens": 1200, "output_tokens": 350}

    async def test_deterministic_turn_keeps_token_usage_none(self) -> None:
        service, _, _ = _service()  # the deterministic agent spends no tokens
        conversation = service.create_conversation(CTX)
        _, run = await service.ask(CTX, conversation_id=conversation.id, question="hello")
        assert run.token_usage is None

    async def test_abstention_must_not_claim_confidence(self) -> None:
        from tests.fakes import ScriptedAnalystAgent

        bad = AgentTurnResult(
            text="I cannot say.",
            status="abstained",
            abstention="no_evidence",
            citations=(),
            confidence=0.8,
            tool_calls=(),
            limitations="",
        )
        good = AgentTurnResult(
            text="I cannot say.",
            status="abstained",
            abstention="no_evidence",
            citations=(),
            confidence=None,
            tool_calls=(),
            limitations="",
        )
        agent = ScriptedAnalystAgent([bad, good])
        service, _, _ = _service(agent=agent)
        conversation = service.create_conversation(CTX)
        _, run = await service.ask(CTX, conversation_id=conversation.id, question="anything")
        assert run.status == RunStatus.ABSTAINED.value


class TestMemories:
    async def test_memory_save_validate_forget(self) -> None:
        service, _, _ = _service()
        saved = service.set_memory(CTX, key="preferred_market", content="US, west coast")
        assert saved.key == "preferred_market"
        assert [m.key for m in service.list_memories(CTX)] == ["preferred_market"]
        service.forget_memory(CTX, key="preferred_market")
        assert service.list_memories(CTX) == []

    def test_secret_memory_refused(self) -> None:
        service, _, _ = _service()
        with pytest.raises(AppError):
            service.set_memory(CTX, key="creds", content="api_key=sk-123")
        with pytest.raises(AppError):
            service.set_memory(CTX, key="Bad Key", content="x")

    def test_unknown_memory_404(self) -> None:
        service, _, _ = _service()
        with pytest.raises(AppError):
            service.forget_memory(CTX, key="nope")
