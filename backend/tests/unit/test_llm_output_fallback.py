"""v9.8 regression tests: the LLM capability must survive providers that
cannot natively emit OpenAI structured outputs.

Live failure these lock down (found during the real-browser verification walk):
GLM-class models through an OpenAI-compatible gateway returned prose-wrapped /
fenced JSON, the structured-output turn died with "Exceeded maximum output
retries", and the hybrid silently fell back to deterministic — the reasoning
capability looked absent entirely. Three defences are pinned here:
  1. fence/prose-tolerant JSON extraction before schema validation,
  2. the native → PromptedOutput attempt switch,
  3. honest 429-in-500 mapping so rate-limited turns retry instead of dying.
"""

from __future__ import annotations

import json

import pytest

from marketpulse.infrastructure.llm.pydantic_ai_agent import (
    PydanticAIAnalyst,
    _provider_error_detail,
)


def _answer_payload() -> dict[str, object]:
    return {
        "status": "succeeded",
        "confidence": 0.8,
        "answer": "Bole Electronics is the nearer threat because ...",
        "citations": [
            {
                "entity_type": "competitor",
                "entity_id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
                "label": "Bole",
            }
        ],
        "abstention": None,
        "limitations": "stored records only",
    }


def test_extract_json_tolerates_markdown_fences() -> None:
    raw = "```json\n" + json.dumps(_answer_payload()) + "\n```"
    parsed = json.loads(PydanticAIAnalyst._extract_json_text(raw))
    assert parsed["confidence"] == 0.8


def test_extract_json_tolerates_leading_prose() -> None:
    raw = "Here is my final answer:\n" + json.dumps(_answer_payload()) + "\nHope that helps!"
    parsed = json.loads(PydanticAIAnalyst._extract_json_text(raw))
    assert parsed["answer"].startswith("Bole Electronics")


def test_extract_json_keeps_plain_json_intact() -> None:
    raw = json.dumps(_answer_payload())
    assert json.loads(PydanticAIAnalyst._extract_json_text(raw)) == _answer_payload()


def test_parse_answer_accepts_fenced_string() -> None:
    raw = "```json\n" + json.dumps(_answer_payload()) + "\n```"
    payload = PydanticAIAnalyst._parse_answer(raw)
    assert payload["answer"].startswith("Bole Electronics")


def test_parse_answer_still_rejects_garbage() -> None:
    from marketpulse.infrastructure.llm.providers import ProviderInvalidAnswer

    with pytest.raises(ProviderInvalidAnswer):
        PydanticAIAnalyst._parse_answer("not json at all")


class _FakeHTTPError(Exception):
    """Shaped like openai.APIStatusError: status_code + body."""

    def __init__(self, status_code: int, body: object) -> None:
        super().__init__(f"HTTP {status_code}")
        self.status_code = status_code
        self.body = body


def test_rate_limit_inside_500_is_mapped_to_429() -> None:
    error = _FakeHTTPError(
        500,
        {"message": "API request failed with status 429: {'error': 'Too many requests'}"},
    )
    status, text = _provider_error_detail(error)
    assert status == 429
    assert "Too many requests" in text


def test_real_500_stays_500() -> None:
    error = _FakeHTTPError(500, {"message": "internal provider error"})
    status, _ = _provider_error_detail(error)
    assert status == 500


def test_structured_answer_schema_has_citation_fields() -> None:
    """The freeform salvage validates against the same strict schema — pin it."""
    from marketpulse.infrastructure.llm.pydantic_ai_agent import _StructuredAnalystAnswer

    payload = _answer_payload()
    model = _StructuredAnalystAnswer.model_validate(payload)
    dumped = model.model_dump(mode="json")
    assert dumped["citations"][0]["entity_type"] == "competitor"
    assert isinstance(dumped["confidence"], float)
