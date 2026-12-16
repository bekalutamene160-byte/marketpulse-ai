"""v9.7.6 gates: the hybrid analyst's per-task dual capability.

The owner's directive: the agent must "strictly have both capabilities based
on the task — not only deterministic". Pinned here:

- lookup-shaped questions are served by the deterministic capability (fast
  path, zero tokens, LLM never called);
- reasoning/analysis questions go to the LLM capability even when a
  deterministic route technically matches;
- an LLM hard failure (Groq 413 token limit, rate limit, outage) falls back
  to the deterministic answer with an honest handoff note instead of ending
  the turn with nothing;
- when the deterministic router cannot answer either, the turn STILL answers:
  v10.3 replaced the old re-raise (which surfaced as the error-shaped
  "temporarily unavailable" wall) with an honest, user-friendly degraded
  abstention carrying concrete next steps.
"""

from __future__ import annotations

import asyncio

import pytest

from marketpulse.application.ports.analyst import AgentTurnRequest, AgentTurnResult
from marketpulse.infrastructure.llm.hybrid_agent import HybridAnalyst, _is_lookup_shaped


def _request(question: str) -> AgentTurnRequest:
    from uuid import uuid4

    return AgentTurnRequest(
        run_id=uuid4(),
        organization_id=uuid4(),
        user_id=uuid4(),
        question=question,
        history=(),
        workspace_memories=(),
        budgets=None,
        allowlisted_tools=frozenset(),
    )


def _result(text: str, status: str = "succeeded") -> AgentTurnResult:
    citation = {"entity_type": "competitor", "entity_id": "row-1", "label": "Row 1"}
    return AgentTurnResult(
        text=text,
        status=status,
        abstention=None if status == "succeeded" else "out_of_scope",
        citations=(citation,) if status == "succeeded" else (),
        confidence=0.9 if status == "succeeded" else None,
        tool_calls=(),
        limitations="",
    )


class _StubAgent:
    def __init__(
        self,
        kind: str,
        result: AgentTurnResult | None = None,
        error: Exception | None = None,
    ) -> None:
        self.agent_kind = kind
        self._result = result
        self._error = error
        self.calls = 0

    async def answer(self, request: AgentTurnRequest) -> AgentTurnResult:
        self.calls += 1
        if self._error is not None:
            raise self._error
        assert self._result is not None
        return self._result


# --- the lookup-shape classifier ------------------------------------------------


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("List all registered competitors", True),
        ("How many products are in the catalogue?", True),
        ("Read the report above", True),
        ("Show the dashboard totals", True),
        ("What is the price of咖啡豆?", True),
        ("Why are my competitors cheaper?", False),
        ("Compare my competitors' prices and explain the gap", False),
        ("Give me insights about the market trend", False),
        ("Should I lower my prices?", False),
        ("Summarize the last 30 days of feedback and tell me what to improve", False),
    ],
)
def test_lookup_shape_classification(question: str, expected: bool) -> None:
    assert _is_lookup_shaped(question) is expected


# --- per-task routing ------------------------------------------------------------


def test_lookup_questions_take_the_deterministic_fast_path() -> None:
    deterministic = _StubAgent("deterministic", _result("3 competitors are registered."))
    llm = _StubAgent("pydantic_ai", _result("LLM answer that must NOT be used"))
    hybrid = HybridAnalyst(deterministic, llm)

    result = asyncio.run(hybrid.answer(_request("List all registered competitors")))

    assert result.text == "3 competitors are registered."
    assert deterministic.calls == 1 and llm.calls == 0  # zero tokens spent
    assert "deterministic capability" in result.limitations


def test_analysis_questions_go_to_the_llm_capability() -> None:
    deterministic = _StubAgent(
        "deterministic", _result("A bare competitor list that is NOT the asked comparison.")
    )
    llm = _StubAgent("pydantic_ai", _result("Reasoned comparison with citations."))
    hybrid = HybridAnalyst(deterministic, llm)

    result = asyncio.run(
        hybrid.answer(_request("Compare my competitors' prices and explain the gap"))
    )

    assert result.text == "Reasoned comparison with citations."
    assert llm.calls == 1


def test_llm_failure_falls_back_to_the_deterministic_answer() -> None:
    from marketpulse.infrastructure.llm.providers import ProviderRejectedRequest

    # An ANALYSIS-shaped question (no fast path) that the deterministic router
    # can still answer from its competitor route: when the LLM provider fails,
    # that answer is the safety net instead of a bare "could not answer".
    deterministic = _StubAgent(
        "deterministic", _result("Current competitor prices from the register.")
    )
    llm = _StubAgent(
        "pydantic_ai",
        error=ProviderRejectedRequest(
            "provider token limit exceeded (HTTP 413): Limit 8000, Requested 14458"
        ),
    )
    hybrid = HybridAnalyst(deterministic, llm)

    result = asyncio.run(
        hybrid.answer(_request("Compare my competitors' prices and tell me why they differ"))
    )

    assert result.text == "Current competitor prices from the register."
    assert llm.calls == 1  # the LLM really was tried first
    assert "LLM provider could not complete this turn" in result.limitations
    assert "deterministic capability" in result.limitations


def test_when_neither_capability_answers_the_turn_still_answers_usefully() -> None:
    """v10.3 (the owner's 'no more guessing' directive): neither capability
    answering used to re-raise and surface as the error-shaped 'temporarily
    unavailable' wall. Now the turn returns an honest, user-friendly degraded
    abstention — never an exception, never an error wall."""
    from marketpulse.infrastructure.llm.providers import ProviderRateLimited

    deterministic = _StubAgent("deterministic", _result("cannot route", status="abstained"))
    llm = _StubAgent("pydantic_ai", error=ProviderRateLimited("rate limited (HTTP 429)"))
    hybrid = HybridAnalyst(deterministic, llm)

    result = asyncio.run(hybrid.answer(_request("What does this chart mean for my strategy?")))

    assert result.status == "abstained"
    assert result.abstention == "provider_unavailable"
    assert "reasoning engine" in result.text
    assert "Try the same question again" in result.text
    assert result.citations == () and result.confidence is None
    assert result.tool_calls == ()
    assert "LLM capability failed" in result.limitations


# --- v10.2: the greeting fast path -------------------------------------------------


def test_greetings_are_answered_without_touching_either_capability() -> None:
    """A plain greeting must get a friendly, honest abstention — never the
    grounding-failure wall of text the live deployment showed. Zero provider
    calls, zero tokens, zero tool calls, no fabricated citations."""
    deterministic = _StubAgent("deterministic", _result("must not be consulted"))
    llm = _StubAgent("pydantic_ai", _result("must not be consulted"))
    hybrid = HybridAnalyst(deterministic, llm)

    for question in ("hello", "Hello!", "hey there", "thanks", "Who are you?"):
        result = asyncio.run(hybrid.answer(_request(question)))
        assert result.status == "abstained", question
        assert result.abstention == "small_talk", question
        assert "MarketPulse AI analyst" in result.text, question
        assert result.citations == () and result.confidence is None, question
        assert result.tool_calls == (), question
    assert deterministic.calls == 0 and llm.calls == 0


def test_greeting_shaped_but_task_bearing_questions_still_reach_the_llm() -> None:
    """'hello, compare my competitors' is a comparison task with a polite
    opening — the FULL-match greeting regex must not swallow it."""
    deterministic = _StubAgent(
        "deterministic", _result("A bare competitor list that is NOT the asked comparison.")
    )
    llm = _StubAgent("pydantic_ai", _result("Reasoned comparison with citations."))
    hybrid = HybridAnalyst(deterministic, llm)

    result = asyncio.run(
        hybrid.answer(_request("hello, compare my competitors' prices and explain the gap"))
    )

    assert result.text == "Reasoned comparison with citations."
    assert llm.calls == 1
