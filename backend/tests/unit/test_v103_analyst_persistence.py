"""v10.3 gates: the analyst NEVER ends a turn in an error-shaped wall.

The owner's directive ("no more guessing"), pinned with the live failure
taxonomy captured on the production deployment (Groq free tier):
HTTP 400 ``tool_use_failed``, structured-output rejections, reasoning-channel
token overflows, and 429 storms — every one of which surfaced to the user as
"The AI Analyst is temporarily unavailable (the configured LLM provider did
not answer)". Pinned here:

- the PydanticAI agent runs a same-provider MODEL FALLBACK CHAIN: a model
  that fails a turn routes to the next model instead of killing it; a
  schema-invalid answer stays PERMANENT (§11.6) — never retried anywhere;
- the hybrid NEVER re-raises when neither capability answers: the turn ends
  in an honest, user-friendly provider-unavailable abstention with concrete
  next steps;
- the service's deterministic rescue serves a REAL cited answer when the
  reasoning engine cannot produce one that passes the grounding check, and
  the last-resort failure text stays user-friendly.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest

from marketpulse.application.ports.analyst import AgentTurnRequest, AgentTurnResult
from marketpulse.application.services.analyst import AnalystService
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.analyst import RunStatus
from marketpulse.infrastructure.llm.hybrid_agent import HybridAnalyst
from marketpulse.infrastructure.llm.providers import (
    ProviderInvalidAnswer,
    ProviderRateLimited,
    ProviderUnavailable,
)
from marketpulse.infrastructure.llm.pydantic_ai_agent import PydanticAIAnalyst
from tests.fakes import (
    FakeAgentRunRepository,
    FakeAuditForTrends,
    FakeClock,
    FakeConversationRepository,
    FakeWorkspaceMemoryRepository,
)

T0 = datetime(2026, 11, 25, 12, 0, 0, tzinfo=UTC)
ORG = uuid.uuid4()
USER = uuid.uuid4()
CTX = TenantContext(organization_id=ORG, user_id=USER)


def _turn_request(
    question: str = "Compare my competitors and recommend actions",
) -> AgentTurnRequest:
    return AgentTurnRequest(
        run_id=uuid.uuid4(),
        organization_id=ORG,
        user_id=USER,
        question=question,
        history=(),
        workspace_memories=(),
        budgets=None,
        allowlisted_tools=frozenset(),
    )


def _grounded_result(text: str) -> AgentTurnResult:
    citation = {"entity_type": "competitor", "entity_id": "row-1", "label": "Row 1"}
    return AgentTurnResult(
        text=text,
        status="succeeded",
        abstention=None,
        citations=(citation,),
        confidence=None,
        tool_calls=(),
        limitations="",
    )


# --- the v10.3 model fallback chain ---------------------------------------------------


class TestModelFallbackChain:
    async def test_failed_primary_model_routes_to_the_fallback_model(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The live failure: the configured reasoning model dies mid-turn
        (rejected request / output rejection) while other models on the SAME
        key succeed. The chain must route, not kill the turn."""
        calls: list[str] = []

        async def fake_run_turn(
            self: PydanticAIAnalyst,
            model_name: str,
            prompt: str,
            tools: list[object],
            request: AgentTurnRequest,
        ) -> tuple[dict[str, object], dict[str, int] | None]:
            calls.append(model_name)
            if model_name == "primary-model":
                raise ProviderUnavailable("provider unreachable: connection reset")
            return (
                {
                    "answer": "The fallback model answered from the workspace tools.",
                    "status": "succeeded",
                    "abstention": None,
                    "citations": [],
                    "confidence": None,
                    "limitations": "",
                },
                {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
            )

        monkeypatch.setattr(PydanticAIAnalyst, "_run_turn", fake_run_turn)
        analyst = PydanticAIAnalyst(
            object(),  # type: ignore[arg-type] - the gateway is never reached here
            provider_name="openai_compatible",
            model_name="primary-model",
            api_key="key",
            fallback_models=("fallback-a", "fallback-b"),
        )
        result = await analyst.answer(_turn_request())

        assert calls == ["primary-model", "fallback-a"]  # routed, not dead
        assert result.text == "The fallback model answered from the workspace tools."
        assert result.status == "succeeded"
        assert result.token_usage == {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15}

    async def test_invalid_answer_is_still_permanent_and_never_falls_back(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """§11.6 holds: a schema-invalid answer is PERMANENT — the contract is
        broken, not the wire — so the chain must NOT retry it anywhere."""
        calls: list[str] = []

        async def fake_run_turn(
            self: PydanticAIAnalyst,
            model_name: str,
            prompt: str,
            tools: list[object],
            request: AgentTurnRequest,
        ) -> tuple[dict[str, object], dict[str, int] | None]:
            calls.append(model_name)
            raise ProviderInvalidAnswer("the answer failed the structured response schema")

        monkeypatch.setattr(PydanticAIAnalyst, "_run_turn", fake_run_turn)
        analyst = PydanticAIAnalyst(
            object(),  # type: ignore[arg-type]
            provider_name="openai_compatible",
            model_name="primary-model",
            api_key="key",
            fallback_models=("fallback-a", "fallback-b"),
        )
        with pytest.raises(ProviderInvalidAnswer):
            await analyst.answer(_turn_request())
        assert calls == ["primary-model"]

    async def test_exhausted_chain_reraises_the_last_model_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Every model failing still raises the LAST model's own error class,
        so the run record keeps its honest per-failure wording (rate limit vs
        rejected vs outage) — the hybrid turns that into the friendly answer."""
        calls: list[str] = []

        async def fake_run_turn(
            self: PydanticAIAnalyst,
            model_name: str,
            prompt: str,
            tools: list[object],
            request: AgentTurnRequest,
        ) -> tuple[dict[str, object], dict[str, int] | None]:
            calls.append(model_name)
            raise ProviderRateLimited("rate limited (HTTP 429)")

        monkeypatch.setattr(PydanticAIAnalyst, "_run_turn", fake_run_turn)
        analyst = PydanticAIAnalyst(
            object(),  # type: ignore[arg-type]
            provider_name="openai_compatible",
            model_name="primary-model",
            api_key="key",
            fallback_models=("fallback-a", "fallback-b"),
        )
        with pytest.raises(ProviderRateLimited):
            await analyst.answer(_turn_request())
        assert calls == ["primary-model", "fallback-a", "fallback-b"]


# --- the hybrid's never-raise guarantee ------------------------------------------------


class _ScriptedAgent:
    def __init__(self, kind: str, results: list[AgentTurnResult], error: Exception | None = None):
        self.agent_kind = kind
        self._results = list(results)
        self._error = error
        self.calls = 0

    async def answer(self, request: AgentTurnRequest) -> AgentTurnResult:
        self.calls += 1
        if self._error is not None:
            raise self._error
        return self._results.pop(0) if len(self._results) > 1 else self._results[0]


class TestHybridNeverRaises:
    async def test_neither_capability_answers_still_gives_a_friendly_answer(self) -> None:
        deterministic = _ScriptedAgent(
            "deterministic",
            [
                AgentTurnResult(
                    text="no deterministic route for that question",
                    status="abstained",
                    abstention="out_of_scope",
                    citations=(),
                    confidence=None,
                    tool_calls=(),
                    limitations="",
                )
            ],
        )
        llm = _ScriptedAgent("pydantic_ai", [], error=ProviderRateLimited("rate limited"))
        hybrid = HybridAnalyst(deterministic, llm)  # type: ignore[arg-type]

        result = await hybrid.answer(_turn_request("Why is my pricing underperforming?"))

        assert result.status == "abstained"
        assert result.abstention == "provider_unavailable"
        assert "reasoning engine" in result.text
        assert "Try the same question again" in result.text
        assert result.citations == () and result.confidence is None
        # the run record keeps the honest cause for the owner's log
        assert result.limitations is not None and "ProviderRateLimited" in result.limitations

    async def test_degraded_answer_carries_the_deterministic_context(self) -> None:
        """The deterministic standby's own unblock hint (e.g. 'Your catalogue
        is empty for that filter') is real workspace truth — carried into the
        degraded answer so half the question is answered even in the outage."""
        deterministic = _ScriptedAgent(
            "deterministic",
            [
                AgentTurnResult(
                    text="Your catalogue is empty for that filter — add or import products first.",
                    status="abstained",
                    abstention="no_evidence",
                    citations=(),
                    confidence=None,
                    tool_calls=(),
                    limitations="",
                )
            ],
        )
        llm = _ScriptedAgent("pydantic_ai", [], error=ProviderUnavailable("provider unreachable"))
        hybrid = HybridAnalyst(deterministic, llm)  # type: ignore[arg-type]

        result = await hybrid.answer(_turn_request("Which products should I reprice?"))

        assert result.status == "abstained"
        assert result.abstention == "provider_unavailable"
        assert "Your catalogue is empty for that filter" in result.text
        assert "What I checked directly in your data first" in result.text


# --- the service's deterministic rescue -------------------------------------------------


class TestServiceDeterministicRescue:
    def _service(
        self, agent: object, rescue_agent: object | None
    ) -> tuple[AnalystService, FakeConversationRepository, FakeAgentRunRepository]:
        audit = FakeAuditForTrends()
        conversations = FakeConversationRepository()
        runs = FakeAgentRunRepository()
        service = AnalystService(
            agent=agent,  # type: ignore[arg-type]
            conversations=conversations,
            runs=runs,
            memories=FakeWorkspaceMemoryRepository(),
            audit=audit,
            clock=FakeClock(T0),
            rescue_agent=rescue_agent,  # type: ignore[arg-type]
        )
        return service, conversations, runs

    async def test_uncited_llm_answer_is_rescued_by_the_deterministic_capability(self) -> None:
        """The live ANALYST_NOT_GROUNDED failure: the model answered twice
        without citations. With the rescue capability wired, the deterministic
        router's cited answer is served instead of the failure wall."""

        class _UncitedLLM:
            agent_kind = "pydantic_ai"

            async def answer(self, request: AgentTurnRequest) -> AgentTurnResult:
                return AgentTurnResult(
                    text="An opinionated but uncited answer that must not be served.",
                    status="succeeded",
                    abstention=None,
                    citations=(),
                    confidence=None,
                    tool_calls=(),
                    limitations="",
                )

        rescue = _ScriptedAgent(
            "deterministic", [_grounded_result("Competitor register: 3 approved competitors.")]
        )
        service, _, runs = self._service(_UncitedLLM(), rescue)
        conversation = service.create_conversation(CTX, title="rescue")
        message, run = await service.ask(
            CTX, conversation_id=conversation.id, question="Compare my competitors"
        )

        assert rescue.calls == 1  # the rescue really was consulted
        assert message.content == "Competitor register: 3 approved competitors."
        assert message.citations[0]["entity_type"] == "competitor"
        assert run.status == RunStatus.SUCCEEDED.value
        assert run.error_code is None

    async def test_rescue_abstaining_still_ends_the_turn_userfriendly(self) -> None:
        """When even the rescue cannot answer with evidence, its honest
        abstention is SERVED (with its unblock hint) instead of the old
        error-shaped ANALYST_NOT_GROUNDED wall — an abstention with a reason
        passes the grounding gate by design."""

        class _UncitedLLM:
            agent_kind = "pydantic_ai"

            async def answer(self, request: AgentTurnRequest) -> AgentTurnResult:
                return AgentTurnResult(
                    text="An opinionated but uncited answer that must not be served.",
                    status="succeeded",
                    abstention=None,
                    citations=(),
                    confidence=None,
                    tool_calls=(),
                    limitations="",
                )

        rescue = _ScriptedAgent(
            "deterministic",
            [
                AgentTurnResult(
                    text="Your catalogue is empty for that filter — add or import products first.",
                    status="abstained",
                    abstention="no_evidence",
                    citations=(),
                    confidence=None,
                    tool_calls=(),
                    limitations="",
                )
            ],
        )
        service, _, _ = self._service(_UncitedLLM(), rescue)
        conversation = service.create_conversation(CTX, title="rescue-abstain")
        message, run = await service.ask(
            CTX, conversation_id=conversation.id, question="Why is the market moving?"
        )

        assert run.status == RunStatus.ABSTAINED.value
        assert run.error_code is None
        assert message.abstention == "no_evidence"
        assert "Your catalogue is empty for that filter" in message.content
        assert "An opinionated but uncited answer" not in message.content

    async def test_rescue_exploding_keeps_the_friendly_honest_failure(self) -> None:
        """When the rescue itself fails, the stored failure text is the
        friendly next-steps copy — never the old error-shaped wall."""

        class _UncitedLLM:
            agent_kind = "pydantic_ai"

            async def answer(self, request: AgentTurnRequest) -> AgentTurnResult:
                return AgentTurnResult(
                    text="An opinionated but uncited answer that must not be served.",
                    status="succeeded",
                    abstention=None,
                    citations=(),
                    confidence=None,
                    tool_calls=(),
                    limitations="",
                )

        class _ExplodingRescue:
            agent_kind = "deterministic"

            async def answer(self, request: AgentTurnRequest) -> AgentTurnResult:
                raise RuntimeError("rescue path died")

        service, _, _ = self._service(_UncitedLLM(), _ExplodingRescue())
        conversation = service.create_conversation(CTX, title="rescue-explode")
        message, run = await service.ask(
            CTX, conversation_id=conversation.id, question="Why is the market moving?"
        )

        assert run.status == RunStatus.FAILED.value
        assert run.error_code == "ANALYST_NOT_GROUNDED"
        assert "I could not verify a cited answer" in message.content
        assert "Your data is unaffected" in message.content
        assert "An opinionated but uncited answer" not in message.content


# --- the whole turn, end to end through the hybrid --------------------------------------


class TestEndToEndNeverUnavailableWall:
    async def test_provider_outage_on_a_reasoning_question_still_answers(self) -> None:
        """THE user-reported scenario, reproduced exactly: reasoning question,
        the LLM capability explodes, the deterministic router has no route.
        The turn must still return a 200-shaped, user-friendly ANSWER — the
        old pipeline surfaced 'temporarily unavailable (the configured LLM
        provider did not answer)' here."""
        deterministic = _ScriptedAgent(
            "deterministic",
            [
                AgentTurnResult(
                    text="no deterministic route for that question",
                    status="abstained",
                    abstention="out_of_scope",
                    citations=(),
                    confidence=None,
                    tool_calls=(),
                    limitations="",
                )
            ],
        )
        llm = _ScriptedAgent(
            "pydantic_ai",
            [],
            error=ProviderUnavailable("provider unreachable: gateway timeout"),
        )
        hybrid = HybridAnalyst(deterministic, llm)  # type: ignore[arg-type]
        audit = FakeAuditForTrends()
        service = AnalystService(
            agent=hybrid,  # type: ignore[arg-type]
            conversations=FakeConversationRepository(),
            runs=FakeAgentRunRepository(),
            memories=FakeWorkspaceMemoryRepository(),
            audit=audit,
            clock=FakeClock(T0),
        )
        conversation = service.create_conversation(CTX, title="e2e")
        message, run = await service.ask(
            CTX,
            conversation_id=conversation.id,
            question="Compare my competitors and recommend actions.",
        )

        assert run.status == RunStatus.ABSTAINED.value
        assert run.error_code is None  # not an error run — an honest abstention
        assert message.abstention == "provider_unavailable"
        assert "reasoning engine" in message.content
        assert "temporarily unavailable" not in message.content
