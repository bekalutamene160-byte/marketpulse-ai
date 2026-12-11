"""The provider contract suite (Phase 12, §11.6 + the exit gate).

"Support at least two provider adapters before claiming provider portability"
— BOTH real adapters are contract-tested against canned wire payloads (no
network, no keys): the OpenAI-compatible /chat/completions wire and the
Anthropic /v1/messages wire must produce the same LLMResponse shape, classify
transient vs permanent failures identically, and refuse to run without a key.
The capability registry is asserted as data.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from marketpulse.application.ports.analyst import LLMRequest
from marketpulse.domain.analyst import AnalystError
from marketpulse.infrastructure.llm import providers as providers_module
from marketpulse.infrastructure.llm.providers import (
    CAPABILITIES,
    AnthropicCompatibleProvider,
    OpenAICompatibleProvider,
    ProviderInvalidAnswer,
    ProviderRegistry,
    ProviderUnavailable,
    StubProvider,
    _extract_json_object,
    capabilities_for,
)

REQUEST = LLMRequest(
    system_prompt="test system",
    messages=({"role": "user", "content": "hello"},),
    response_schema_name="answer",
    response_schema={},
    max_output_tokens=256,
    timeout_seconds=5.0,
)

OPENAI_BODY = {
    "model": "gpt-test",
    "choices": [
        {
            "message": {"content": '{"answer": "grounded text", "status": "succeeded"}'},
            "finish_reason": "stop",
        }
    ],
    "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
}

ANTHROPIC_BODY = {
    "model": "claude-test",
    "content": [{"type": "text", "text": '{"answer": "grounded text", "status": "succeeded"}'}],
    "stop_reason": "end_turn",
    "usage": {"input_tokens": 12, "output_tokens": 7},
}


def _run(coro):  # noqa: ANN001 - tiny helper
    return asyncio.new_event_loop().run_until_complete(coro)


class TestOpenAICompatibleContract:
    def test_structured_response_shape(self, monkeypatch: pytest.MonkeyPatch) -> None:
        seen: dict = {}

        def _fake_post(url, headers, payload, timeout):  # noqa: ANN001
            seen["url"] = url
            seen["payload"] = payload
            return OPENAI_BODY

        monkeypatch.setattr(providers_module, "_post_json", _fake_post)
        provider = OpenAICompatibleProvider(api_key="k", model="gpt-test")
        response = _run(provider.generate_structured(REQUEST))
        assert response.content == {"answer": "grounded text", "status": "succeeded"}
        assert response.model == "gpt-test"
        assert response.token_usage == {
            "prompt_tokens": 10,
            "completion_tokens": 5,
            "total_tokens": 15,
        }
        assert response.finish_reason == "stop"
        # the wire carries json_object mode + the system prompt first
        assert seen["url"].endswith("/chat/completions")
        assert seen["payload"]["response_format"] == {"type": "json_object"}
        assert seen["payload"]["messages"][0]["role"] == "system"
        assert seen["payload"]["messages"][0]["content"] == "test system"

    def test_transient_http_500_is_unavailable(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def _fail(url, headers, payload, timeout):  # noqa: ANN001
            raise ProviderUnavailable("provider HTTP 500")

        monkeypatch.setattr(providers_module, "_post_json", _fail)
        provider = OpenAICompatibleProvider(api_key="k", model="gpt-test")
        with pytest.raises(ProviderUnavailable):
            _run(provider.generate_structured(REQUEST))

    def test_invalid_json_is_permanent(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def _bad(url, headers, payload, timeout):  # noqa: ANN001
            return {
                "choices": [{"message": {"content": "not json at all"}, "finish_reason": "stop"}]
            }

        monkeypatch.setattr(providers_module, "_post_json", _bad)
        provider = OpenAICompatibleProvider(api_key="k", model="gpt-test")
        with pytest.raises(ProviderInvalidAnswer):
            _run(provider.generate_structured(REQUEST))

    def test_requires_a_key(self) -> None:
        with pytest.raises(AnalystError):
            OpenAICompatibleProvider(api_key="", model="gpt-test")


class TestAnthropicCompatibleContract:
    def test_structured_response_shape(self, monkeypatch: pytest.MonkeyPatch) -> None:
        seen: dict = {}

        def _fake_post(url, headers, payload, timeout):  # noqa: ANN001
            seen["url"] = url
            seen["payload"] = payload
            return ANTHROPIC_BODY

        monkeypatch.setattr(providers_module, "_post_json", _fake_post)
        provider = AnthropicCompatibleProvider(api_key="k", model="claude-test")
        response = _run(provider.generate_structured(REQUEST))
        assert response.content == {"answer": "grounded text", "status": "succeeded"}
        assert response.token_usage == {
            "prompt_tokens": 12,
            "completion_tokens": 7,
            "total_tokens": 19,
        }
        assert seen["url"].endswith("/v1/messages")
        assert seen["payload"]["max_tokens"] == 256
        assert seen["payload"]["system"] == "test system"
        # the analyst role maps to assistant for this wire
        assert seen["payload"]["messages"][0]["role"] == "user"

    def test_transient_http_429_is_unavailable(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def _fail(url, headers, payload, timeout):  # noqa: ANN001
            raise ProviderUnavailable("provider HTTP 429")

        monkeypatch.setattr(providers_module, "_post_json", _fail)
        provider = AnthropicCompatibleProvider(api_key="k", model="claude-test")
        with pytest.raises(ProviderUnavailable):
            _run(provider.generate_structured(REQUEST))

    def test_non_object_answer_is_permanent(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def _bad(url, headers, payload, timeout):  # noqa: ANN001
            return {
                "content": [{"type": "text", "text": json.dumps(["not", "an", "object"])}],
                "stop_reason": "end_turn",
            }

        monkeypatch.setattr(providers_module, "_post_json", _bad)
        provider = AnthropicCompatibleProvider(api_key="k", model="claude-test")
        with pytest.raises(ProviderInvalidAnswer):
            _run(provider.generate_structured(REQUEST))

    def test_requires_a_key(self) -> None:
        with pytest.raises(AnalystError):
            AnthropicCompatibleProvider(api_key="", model="claude-test")


class TestCapabilityRegistry:
    def test_three_providers_registered_with_facts(self) -> None:
        assert set(CAPABILITIES) == {"stub", "openai_compatible", "anthropic_compatible"}
        assert CAPABILITIES["openai_compatible"].structured_output is True
        assert CAPABILITIES["openai_compatible"].tool_calling is True
        assert CAPABILITIES["anthropic_compatible"].context_limit_tokens > 0
        # honest v1: no adapter exposes streaming yet
        assert all(caps.streaming is False for caps in CAPABILITIES.values())

    def test_unknown_provider_refused(self) -> None:
        with pytest.raises(AnalystError):
            capabilities_for("made_up")

    def test_registry_resolves_and_reports(self) -> None:
        registry = ProviderRegistry({"stub": StubProvider()})
        assert registry.get("stub").model == "deterministic-stub"
        assert registry.capabilities("stub")["structured_output"] is True
        with pytest.raises(ProviderUnavailable):
            registry.get("openai_compatible")


class TestStubProvider:
    def test_health_and_failure_toggle(self) -> None:
        assert _run(StubProvider().health_check()).healthy is True
        assert _run(StubProvider(fail=True).health_check()).healthy is False

    def test_generate_reports_ungrounded_stub_content(self) -> None:
        response = _run(StubProvider().generate_structured(REQUEST))
        assert response.content["grounded"] is False  # the stub never pretends


class TestJsonExtraction:
    def test_code_fences_and_whitespace(self) -> None:
        assert _extract_json_object('```json\n{"a": 1}\n```') == {"a": 1}
        assert _extract_json_object('  {"a": 2}  ') == {"a": 2}
        with pytest.raises(ProviderInvalidAnswer):
            _extract_json_object("completely not json")
        with pytest.raises(ProviderInvalidAnswer):
            _extract_json_object("[1, 2, 3]")  # not an object


class TestReasoningModelExtraction:
    """v8: reasoning models (Groq openai/gpt-oss-*) may wrap the JSON object in
    reasoning prose or fences; the extractor must still land the object."""

    def test_reasoning_prose_before_json(self) -> None:
        text = (
            "Let me analyze the question. The user wants a price check. "
            'I will answer with the tool result. {"grounded": true, "answer": "1299.00", '
            '"citations": [{"source": "NexaTech", "url": "http://x"}]} '
            "That is my final answer."
        )
        parsed = _extract_json_object(text)
        assert parsed["grounded"] is True
        assert parsed["answer"] == "1299.00"
        assert parsed["citations"][0]["source"] == "NexaTech"

    def test_braces_inside_strings_do_not_confuse_the_scan(self) -> None:
        text = 'thinking {"looks": "like {json} but is not the answer"} yet {"answer": "ok"}'
        assert _extract_json_object(text) == {"answer": "ok"}

    def test_fenced_json_with_leading_reasoning(self) -> None:
        text = 'Reasoning...\n```json\n{"a": 9}\n```'
        assert _extract_json_object(text) == {"a": 9}

    def test_unterminated_object_is_rejected(self) -> None:
        with pytest.raises(ProviderInvalidAnswer):
            _extract_json_object('reasoning {"a": 1')

    def test_nested_object_scan(self) -> None:
        text = 'prefix {"answer": "x", "meta": {"rows": 3, "nested": {"deep": true}}}'
        assert _extract_json_object(text)["meta"]["nested"]["deep"] is True


class TestGroqModelResolution:
    """v8 (Phase 15): the real-LLM path resolves a Groq-routed model.

    Caught live in the Phase 15 smoke check: the slim pydantic-ai install
    lacks provider extras AND does not bind pydantic_ai.models.openai as an
    attribute, so every real LLM run crashed before these fixes.
    """

    def _agent(self, base_url: str | None) -> object:
        from marketpulse.infrastructure.llm.pydantic_ai_agent import PydanticAIAnalyst

        return PydanticAIAnalyst(
            gateway=object(),  # type: ignore[arg-type] - resolution never touches the gateway
            provider_name="openai_compatible",
            model_name="openai/gpt-oss-120b",
            api_key="gsk_test",
            base_url=base_url,
        )

    def test_groq_base_url_is_used(self) -> None:
        import pydantic_ai

        model = self._agent("https://api.groq.com/openai/v1")._resolve_model(pydantic_ai)
        provider = getattr(model, "provider", None)
        assert provider is not None
        assert str(getattr(provider, "base_url", "")).startswith("https://api.groq.com/openai/v1")

    def test_without_base_url_defaults_to_openai(self) -> None:
        import pydantic_ai

        model = self._agent(None)._resolve_model(pydantic_ai)
        provider = getattr(model, "provider", None)
        assert provider is not None
        assert "api.openai.com" in str(getattr(provider, "base_url", ""))

    def test_unknown_provider_is_rejected(self) -> None:
        import pydantic_ai

        from marketpulse.infrastructure.llm.pydantic_ai_agent import PydanticAIAnalyst

        with pytest.raises(RuntimeError, match="no PydanticAI model"):
            PydanticAIAnalyst(
                gateway=object(),  # type: ignore[arg-type]
                provider_name="bogus",
                model_name="x",
            )._resolve_model(pydantic_ai)

    def test_llm_base_url_setting_is_read_from_env(self) -> None:
        from marketpulse.config import Settings

        settings = Settings(
            _env_file=None,
            environment="test",
            log_level="WARNING",
            llm_provider="openai_compatible",
            llm_model="openai/gpt-oss-120b",
            llm_base_url="https://api.groq.com/openai/v1",
        )
        assert settings.llm_base_url == "https://api.groq.com/openai/v1"
        assert settings.llm_provider == "openai_compatible"


def test_analyst_citations_are_resolved_from_gateway_evidence_only() -> None:
    from marketpulse.infrastructure.llm.pydantic_ai_agent import _canonicalize_citations

    evidence = {
        ("trend", "trend-1"): {
            "entity_type": "trend",
            "entity_id": "trend-1",
            "label": "Laptop search interest",
            "url": "https://publisher.example/article/123",
            "observed_at": "2026-11-25",
        }
    }
    canonical, invalid = _canonicalize_citations(
        [
            {
                "entity_type": "trend",
                "entity_id": "trend-1",
                "label": "model-invented label",
                "url": "https://fake.example/forged",
            }
        ],
        evidence,
    )
    assert invalid is False
    assert canonical == [
        {
            "entity_type": "trend",
            "entity_id": "trend-1",
            "label": "Laptop search interest",
            "url": "https://publisher.example/article/123",
            "observed_at": "2026-11-25",
        }
    ]


def test_analyst_rejects_a_citation_not_returned_by_a_tool() -> None:
    from marketpulse.infrastructure.llm.pydantic_ai_agent import _canonicalize_citations

    canonical, invalid = _canonicalize_citations(
        [{"entity_type": "trend", "entity_id": "made-up-id", "label": "Fake"}],
        {},
    )
    assert canonical == []
    assert invalid is True
