"""Contract tests for the real LLM tool wrappers."""

from __future__ import annotations

import asyncio

from marketpulse.domain.analyst import ALLOWED_TOOLS
from marketpulse.infrastructure.db.analyst_tool_catalog import SqlAlchemyAnalystToolCatalog
from marketpulse.infrastructure.llm.pydantic_ai_agent import (
    LLM_TOOL_NAMES,
    _tool_noargs,
    _tool_report_draft,
    _tool_report_id,
)


def test_no_argument_tool_sends_empty_argument_object() -> None:
    captured: list[tuple[str, dict[str, str]]] = []

    async def execute(name: str, arguments: dict[str, str]) -> dict[str, object]:
        captured.append((name, arguments))
        return {"results": [], "limitations": "test"}

    tool = _tool_noargs("list_competitors", "unused", execute)
    result = asyncio.run(tool())

    assert result["limitations"] == "test"
    assert captured == [("list_competitors", {})]


def test_report_draft_tool_passes_both_validated_arguments() -> None:
    captured: list[tuple[str, dict[str, str]]] = []

    async def execute(name: str, arguments: dict[str, str]) -> dict[str, object]:
        captured.append((name, arguments))
        return {"results": [], "limitations": "test"}

    tool = _tool_report_draft("create_report_draft", "report_draft", execute)
    asyncio.run(tool(report_kind="market_snapshot", title="Weekly laptop snapshot"))

    assert captured == [
        (
            "create_report_draft",
            {"report_kind": "market_snapshot", "title": "Weekly laptop snapshot"},
        )
    ]


def test_agent_allowlist_includes_cross_page_intelligence_capabilities() -> None:
    expected = {
        "get_dashboard_overview",
        "list_connected_sources",
        "list_monitoring_runs",
        "list_reports",
        "get_report_details",
        "create_report_draft",
        "analyze_competitor",
        "compare_product_prices",
        "analyze_customer_feedback",
        "search_global_trends",
        "calculate_opportunities",
        "get_recent_alerts",
    }
    assert expected <= ALLOWED_TOOLS
    catalog = SqlAlchemyAnalystToolCatalog.__new__(SqlAlchemyAnalystToolCatalog)
    assert LLM_TOOL_NAMES == ALLOWED_TOOLS == catalog.known_tools()
    assert all(callable(getattr(catalog, f"_tool_{name}", None)) for name in catalog.known_tools())


def test_llm_agent_invokes_no_argument_tool_through_real_gateway(monkeypatch) -> None:
    import json
    import sys
    from types import ModuleType, SimpleNamespace
    from uuid import uuid4

    from marketpulse.application.ports.analyst import AgentTurnRequest
    from marketpulse.application.services.tool_gateway import ToolGateway
    from marketpulse.domain.analyst import DEFAULT_BUDGETS
    from marketpulse.infrastructure.llm.pydantic_ai_agent import PydanticAIAnalyst
    from tests.fakes import FakeAnalystToolCatalog, FakeAuditForTrends

    org_id = uuid4()
    user_id = uuid4()
    catalog = FakeAnalystToolCatalog()
    catalog.set(
        "list_competitors",
        {
            "results": [
                {
                    "id": "competitor-1",
                    "label": "Retailer One",
                    "observed_at": "2026-11-25",
                    "confidence": 0.8,
                }
            ],
            "citations": [
                {
                    "entity_type": "competitor",
                    "entity_id": "competitor-1",
                    "label": "Retailer One",
                    "url": "https://retailer.example",
                    "observed_at": "2026-11-25",
                }
            ],
            "limitations": "Saved competitor register only.",
        },
    )
    gateway = ToolGateway(catalog=catalog, audit=FakeAuditForTrends())
    observed: dict[str, object] = {}

    class FakeAgent:
        def __init__(self, *, model, output_type, system_prompt, tools, **_kwargs):
            observed["tools"] = {tool.__name__: tool for tool in tools}

        async def run(self, prompt: str, *, usage_limits):
            observed["usage_limits"] = usage_limits
            tool = observed["tools"]["list_competitors"]
            await tool()
            return SimpleNamespace(
                output=json.dumps(
                    {
                        "answer": "One registered competitor was found.",
                        "status": "succeeded",
                        "abstention": None,
                        "citations": [
                            {
                                "entity_type": "competitor",
                                "entity_id": "competitor-1",
                                "label": "Retailer One",
                            }
                        ],
                        "confidence": 0.8,
                        "limitations": "Saved register only.",
                    }
                )
            )

    class FakeUsageLimits:
        def __init__(self, **kwargs: object) -> None:
            for key, value in kwargs.items():
                setattr(self, key, value)

    fake_module = ModuleType("pydantic_ai")
    fake_module.Agent = FakeAgent  # type: ignore[attr-defined]
    fake_module.UsageLimits = FakeUsageLimits  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "pydantic_ai", fake_module)

    agent = PydanticAIAnalyst(
        gateway, provider_name="openai_compatible", model_name="test-model", api_key="test-key"
    )
    monkeypatch.setattr(agent, "_resolve_model", lambda _module=None: object())
    request = AgentTurnRequest(
        run_id=uuid4(),
        organization_id=org_id,
        user_id=user_id,
        question="List all registered competitors",
        history=(),
        workspace_memories=(),
        budgets=DEFAULT_BUDGETS,
        allowlisted_tools=frozenset(),
    )

    import asyncio

    result = asyncio.run(agent.answer(request))

    assert result.status == "succeeded"
    assert result.citations[0]["entity_id"] == "competitor-1"
    assert result.confidence == 0.8  # copied from the cited tool row, not invented
    assert catalog.calls[0] == (org_id, "list_competitors", {})
    assert "create_report_draft" in observed["tools"]
    assert observed["usage_limits"].tool_calls_limit == DEFAULT_BUDGETS.max_tool_calls
    assert observed["usage_limits"].request_limit == DEFAULT_BUDGETS.max_tool_calls + 3
    assert observed["usage_limits"].output_tokens_limit == DEFAULT_BUDGETS.max_tokens == 2500


def test_structured_llm_output_rejects_uncited_or_malformed_answers() -> None:
    from marketpulse.infrastructure.llm.providers import ProviderInvalidAnswer
    from marketpulse.infrastructure.llm.pydantic_ai_agent import PydanticAIAnalyst

    try:
        PydanticAIAnalyst._parse_answer({"answer": "missing status and citations"})
    except ProviderInvalidAnswer:
        pass
    else:
        raise AssertionError("malformed structured answer must be rejected")


def test_llm_confidence_must_match_a_cited_tool_row() -> None:
    from marketpulse.infrastructure.llm.pydantic_ai_agent import _verified_confidence

    citation = {"entity_type": "opportunity", "entity_id": "o1"}
    evidence = {("opportunity", "o1"): {"confidence": "0.72"}}
    assert _verified_confidence(0.72, [citation], evidence) == 0.72
    assert _verified_confidence(0.91, [citation], evidence) is None
    assert _verified_confidence(0.72, [citation], {}) is None
    assert _verified_confidence(True, [citation], evidence) is None


def test_report_details_tool_passes_exact_report_id() -> None:
    captured: list[tuple[str, dict[str, str]]] = []

    async def execute(name: str, arguments: dict[str, str]) -> dict[str, object]:
        captured.append((name, arguments))
        return {"results": [], "limitations": "test"}

    tool = _tool_report_id("get_report_details", "report_id", execute)
    report_id = "00000000-0000-0000-0000-000000000001"
    asyncio.run(tool(report_id=report_id))
    assert captured == [("get_report_details", {"report_id": report_id})]


def test_final_answer_model_exposes_strict_pydantic_schema() -> None:
    from marketpulse.infrastructure.llm.pydantic_ai_agent import _StructuredAnalystAnswer

    schema = _StructuredAnalystAnswer.model_json_schema()
    assert schema["type"] == "object"
    assert schema["additionalProperties"] is False
    assert "answer" in schema["properties"]
    assert "citations" in schema["properties"]
    assert schema["properties"]["status"]["enum"] == ["succeeded", "abstained"]
    try:
        _StructuredAnalystAnswer.model_validate(
            {
                "answer": "No evidence found.",
                "status": "abstained",
                "abstention": None,
                "citations": [],
                "confidence": None,
                "limitations": "",
            }
        )
    except Exception:  # noqa: S110 - the expected ValidationError path
        pass  # noqa: S110
    else:
        raise AssertionError("abstained answers must include an abstention reason")


def test_small_talk_is_a_valid_abstention_reason() -> None:
    """v10.2: greetings are honest abstentions (no citations exist to give)."""
    from marketpulse.infrastructure.llm.pydantic_ai_agent import _StructuredAnalystAnswer

    answer = _StructuredAnalystAnswer.model_validate(
        {
            "answer": "Hi! I am the MarketPulse AI analyst.",
            "status": "abstained",
            "abstention": "small_talk",
            "citations": [],
            "confidence": None,
            "limitations": "",
        }
    )
    assert answer.abstention == "small_talk"


def test_system_prompt_routes_greetings_to_the_small_talk_abstention() -> None:
    """v10.2 regression (the live-deploy "hello" bug): the prompt used to order
    the model to answer greetings with 'status succeeded and NO citations' —
    which the grounding validator unconditionally rejects. The model obeyed the
    prompt, the validator killed the turn twice, and the user saw an
    error-looking refusal instead of a hello back. The contract must AGREE."""
    from marketpulse.infrastructure.llm.pydantic_ai_agent import SYSTEM_PROMPT

    assert 'abstention "small_talk"' in SYSTEM_PROMPT
    assert "succeeded and no citations" not in SYSTEM_PROMPT
