"""v8.3 regression tests: tool schemas the gateways accept + provider errors.

The owner's outage log showed Groq 400s with NO body logged, and the agent's
tools were ``**kwargs: Any`` closures — pydantic-ai turns that shape into
``{additionalProperties: true, properties: {}}`` which OpenAI-compatible
gateways reject. These tests pin the FIX: every tool the LLM path registers
must emit a flat, typed schema (no empty properties, no loose
additionalProperties), and provider HTTP errors must carry their wire detail
instead of vanishing into a generic RuntimeError.
"""

from __future__ import annotations

from typing import Any

import pytest
from pydantic_ai.tools import Tool

from marketpulse.infrastructure.llm.pydantic_ai_agent import (
    _provider_error_detail,
    pydantic_ai_available,
)

pytestmark = pytest.mark.skipif(
    not pydantic_ai_available(), reason="pydantic-ai optional extra not installed"
)

#: The actual registered LLM tool set is the domain allowlist's single source of truth.
from marketpulse.infrastructure.llm.pydantic_ai_agent import (  # noqa: E402
    _TOOL_FACTORIES,
    LLM_TOOL_SPECS,
)

TOOLSET = LLM_TOOL_SPECS


async def _noop_exec(name: str, arguments: dict[str, str]) -> dict[str, Any]:
    return {"results": [], "limitations": "test"}


def _tool_schema(name: str, arg_key: str) -> dict[str, Any]:
    """Derive the same function schema the LLM adapter registers in production."""
    function = _TOOL_FACTORIES[arg_key](name, arg_key, _noop_exec)
    return Tool(function, name=name).function_schema.json_schema


@pytest.mark.parametrize(("name", "arg_key"), TOOLSET)
def test_tool_schema_is_flat_and_typed(name: str, arg_key: str) -> None:
    """No empty-properties object and no loose additionalProperties=True."""
    schema = _tool_schema(name, arg_key)
    assert schema["type"] == "object"
    assert schema["additionalProperties"] is False
    assert "$defs" not in schema
    if arg_key == "unused":
        assert schema["properties"] == {}
    elif arg_key == "report_draft":
        assert set(schema["properties"]) == {"report_kind", "title"}
        assert schema["properties"]["report_kind"]["type"] == "string"
        assert schema["properties"]["title"]["type"] == "string"
    else:
        parameter = "topic_query" if arg_key == "topic_query" else arg_key
        assert parameter in schema["properties"]
        assert schema["properties"][parameter]["type"] == "string"


class _FakeStatusError(Exception):
    """The shape openai.APIStatusError presents to callers."""

    def __init__(self, status_code: int, body: Any) -> None:
        super().__init__(f"HTTP {status_code}")
        self.status_code = status_code
        self.body = body


def test_provider_error_detail_extracts_groq_style_body() -> None:
    error = _FakeStatusError(400, {"error": {"message": "Invalid tool schema"}})
    assert _provider_error_detail(error) == (
        400,
        '{"message": "Invalid tool schema"}',
    )


def test_provider_error_detail_429() -> None:
    error = _FakeStatusError(429, {"error": {"message": "Rate limit reached"}})
    detail = _provider_error_detail(error)
    assert detail is not None
    assert detail[0] == 429
    assert "Rate limit" in detail[1]


def test_provider_error_detail_ignores_non_http_errors() -> None:
    assert _provider_error_detail(ValueError("boom")) is None
    assert _provider_error_detail(_FakeStatusError(None, None)) is None


def test_new_provider_classes_extend_unavailable() -> None:
    """Fallback semantics hold: both v8.3 classes ARE ProviderUnavailable."""
    from marketpulse.infrastructure.llm.providers import (
        ProviderRateLimited,
        ProviderRejectedRequest,
        ProviderUnavailable,
    )

    assert issubclass(ProviderRateLimited, ProviderUnavailable)
    assert issubclass(ProviderRejectedRequest, ProviderUnavailable)


def test_service_surfaces_provider_reason() -> None:
    """The unavailable path tells the user WHY (rate limit vs rejected)."""
    from marketpulse.application.services.analyst import _PROVIDER_REASONS

    assert set(_PROVIDER_REASONS) == {
        "ProviderRateLimited",
        "ProviderRejectedRequest",
        "ProviderInvalidAnswer",
    }
    assert "rate limited" in _PROVIDER_REASONS["ProviderRateLimited"]
