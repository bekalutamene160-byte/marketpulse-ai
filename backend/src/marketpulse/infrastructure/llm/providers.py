"""LLM provider adapters (Phase 12, blueprint §11.6 + FR-076).

The provider independence story, honestly told:

- **Provider/model/keys come from configuration only** — never hardcoded in
  domain logic. The adapters own the provider-specific wire details.
- **Two real adapters** ship: ``OpenAICompatibleProvider`` (the /chat/completions
  wire, usable for OpenAI and any compatible gateway) and
  ``AnthropicCompatibleProvider`` (the /v1/messages wire). Both are
  contract-tested against canned request/response payloads — no network, no keys
  in tests — satisfying the exit gate "at least two provider adapters pass
  contract tests".
- **Capability registry**: per-provider facts (structured output, tool calling,
  streaming, context limit, constraints) instead of scattered ifs.
- **Fallback discipline**: only transient classes (timeout / rate-limit /
  provider outage) may fall back; an invalid answer is a PERMANENT failure and
  is never retried on another provider (§11.6).
- **The deterministic path stays** (ADR-018): every business-critical operation
  works with zero providers configured; a dead provider means the AI Analyst
  page says "temporarily unavailable" while dashboards and collection continue.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
from typing import Any
from urllib import error as urlerror
from urllib import request as urlrequest

from marketpulse.application.ports.analyst import (
    LLMChunk,
    LLMRequest,
    LLMResponse,
    ProviderHealth,
)
from marketpulse.domain.analyst import AnalystError


class ProviderUnavailable(AnalystError):
    """A TRANSIENT provider failure (timeout / rate limit / outage).

    The only class allowed to trigger fallback (§11.6). Carries the wire
    detail for the run record; the user sees "AI Analyst temporarily
    unavailable".
    """


class ProviderRateLimited(ProviderUnavailable):
    """HTTP 429 from the provider (v8.3): the message carries the wire body."""


class ProviderRejectedRequest(ProviderUnavailable):
    """HTTP 4xx from the provider (v8.3): schema/params the gateway refused.

    Not retried across providers (§11.6's permanent-failure rule) but still
    recorded honestly: the message carries the provider's own error body, so
    the owner's log finally shows WHY a request was rejected.
    """


class ProviderInvalidAnswer(AnalystError):
    """The provider returned something that fails schema validation.

    PERMANENT — never retried, never sent to a fallback provider (§11.6's
    "do not retry an invalid answer on another provider indefinitely").
    """


# --- the capability registry ---------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ProviderCapabilities:
    """§11.6's capability registry entry (facts, not guesses)."""

    name: str
    structured_output: bool
    tool_calling: bool
    streaming: bool
    context_limit_tokens: int
    constraints: str


CAPABILITIES: dict[str, ProviderCapabilities] = {
    "stub": ProviderCapabilities(
        name="stub",
        structured_output=True,
        tool_calling=False,
        streaming=False,
        context_limit_tokens=8000,
        constraints=(
            "Deterministic offline provider; answers are composed from tool "
            "outputs only. Used as the default and for tests."
        ),
    ),
    "openai_compatible": ProviderCapabilities(
        name="openai_compatible",
        structured_output=True,
        tool_calling=True,
        # the wire supports it; THIS build does not implement it — the registry
        # states facts, not aspirations (the adapters refuse stream()).
        streaming=False,
        context_limit_tokens=128000,
        constraints=(
            "JSON mode via response_format; tool support varies by model — check "
            "the provider's model docs before enabling tool calling."
        ),
    ),
    "anthropic_compatible": ProviderCapabilities(
        name="anthropic_compatible",
        structured_output=True,
        tool_calling=True,
        streaming=False,  # not implemented in this build (see above)
        context_limit_tokens=200000,
        constraints=(
            "Structured output via tool-use single-call pattern; max_tokens is "
            "required on every request."
        ),
    ),
}


def capabilities_for(name: str) -> ProviderCapabilities:
    try:
        return CAPABILITIES[name]
    except KeyError as error:
        raise AnalystError(f"unknown provider {name!r}") from error


# --- the deterministic stub provider ---------------------------------------------------


class StubProvider:
    """A deterministic, offline provider (the §11.6 "deterministic path").

    It does not pretend to be smart: it echoes a schema-valid JSON object that
    the caller's validation must reject as NON-GROUNDED unless the caller is
    the deterministic analyst (which does not use a provider at all). Its real
    job is to keep the provider plumbing exercised in tests and to give
    ``health_check`` something honest to report.
    """

    name = "stub"
    model = "deterministic-stub"

    def __init__(self, *, fail: bool = False) -> None:
        self._fail = fail

    async def generate_structured(self, request: LLMRequest) -> LLMResponse:
        if self._fail:
            raise ProviderUnavailable("stub provider configured to fail")
        return LLMResponse(
            content={"answer": "stub", "grounded": False},
            model=self.model,
            token_usage=None,
            finish_reason="stop",
        )

    def stream(self, request: LLMRequest) -> AsyncIterator[LLMChunk]:
        async def _gen() -> AsyncIterator[LLMChunk]:
            yield LLMChunk(delta="", finish_reason="stop")

        return _gen()

    async def health_check(self) -> ProviderHealth:
        if self._fail:
            return ProviderHealth(healthy=False, detail="stub configured to fail")
        return ProviderHealth(healthy=True, detail="deterministic stub ready")


# --- the HTTP wire helpers ------------------------------------------------------------


def _post_json(
    url: str,
    headers: Mapping[str, str],
    payload: Mapping[str, Any],
    timeout_seconds: float,
) -> dict[str, Any]:
    """One synchronous POST (the adapters run it in a thread by the caller).

    Raises ProviderUnavailable for every transient wire problem and
    ProviderInvalidAnswer for non-JSON bodies (permanent).
    """
    body = json.dumps(payload).encode("utf-8")
    req = urlrequest.Request(url, data=body, headers=dict(headers), method="POST")  # noqa: S310
    try:
        # S310 acknowledged: the URL is the configured https base_url from
        # Settings, never user input.
        with urlrequest.urlopen(req, timeout=timeout_seconds) as response:  # noqa: S310
            raw = response.read()
    except urlerror.HTTPError as exc:
        if exc.code in (408, 429) or exc.code >= 500:
            raise ProviderUnavailable(f"provider HTTP {exc.code}") from exc
        raise ProviderInvalidAnswer(f"provider rejected the request (HTTP {exc.code})") from exc
    except (urlerror.URLError, TimeoutError, OSError) as exc:
        raise ProviderUnavailable(f"provider unreachable: {exc}") from exc
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProviderInvalidAnswer("provider returned a non-JSON body") from exc
    return parsed if isinstance(parsed, dict) else {}


def _extract_json_object(text: str) -> dict[str, Any]:
    """Parse the JSON object out of a provider's text answer (strict)."""
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = stripped.strip("`")
        if stripped.startswith("json"):
            stripped = stripped[4:]
        stripped = stripped.strip()
    try:
        parsed = json.loads(stripped)
    except json.JSONDecodeError:
        # v8: reasoning models (Groq's openai/gpt-oss-*) may prepend reasoning
        # prose or fences before the JSON object. Scan for balanced {...}
        # blocks: prefer the first one shaped like an analyst answer (it
        # carries a known payload key), else the first that parses. Downstream
        # schema validation still rejects any mismatched object (§11.6).
        parsed = _scan_json_object(stripped)
    if not isinstance(parsed, dict):
        raise ProviderInvalidAnswer("the answer is not a JSON object")
    return parsed


#: Keys the analyst's output schema guarantees on a real answer object. Used only
#: to disambiguate reasoning prose that happens to contain balanced JSON.
_ANSWER_KEYS = frozenset(
    {"grounded", "answer", "citations", "confidence", "tool_calls", "limitations"}
)


def _scan_json_object(text: str) -> dict[str, Any]:
    """Extract the likeliest JSON answer object from free text, or raise."""
    candidates: list[dict[str, Any]] = []
    start = text.find("{")
    if start < 0:
        raise ProviderInvalidAnswer("the answer is not a JSON object") from None
    index = start
    while 0 <= index < len(text):
        opening = text.find("{", index)
        if opening < 0:
            break
        end = _balanced_end(text, opening)
        if end is None:  # unterminated tail object: nothing further to scan
            break
        try:
            candidate = json.loads(text[opening : end + 1])
        except json.JSONDecodeError:
            candidate = None
        if isinstance(candidate, dict):
            candidates.append(candidate)
            if _ANSWER_KEYS.intersection(candidate):
                return candidate
        index = end + 1
    if candidates:
        return candidates[0]
    raise ProviderInvalidAnswer("the answer is not a JSON object") from None


def _balanced_end(text: str, opening: int) -> int | None:
    """The index of the '}' closing the '{' at ``opening``, inside strings aware."""
    depth = 0
    in_string = False
    escaped = False
    for index in range(opening, len(text)):
        char = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return index
    return None


class OpenAICompatibleProvider:
    """The /chat/completions wire (OpenAI and compatible gateways)."""

    name = "openai_compatible"

    def __init__(
        self, *, api_key: str, model: str, base_url: str = "https://api.openai.com/v1"
    ) -> None:
        if not api_key:
            raise AnalystError("an API key is required for the openai_compatible provider")
        self._api_key = api_key
        self.model = model
        self._base_url = base_url.rstrip("/")

    async def generate_structured(self, request: LLMRequest) -> LLMResponse:
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": request.system_prompt},
                *[{"role": m["role"], "content": m["content"]} for m in request.messages],
            ],
            "response_format": {"type": "json_object"},
            **({"max_tokens": request.max_output_tokens} if request.max_output_tokens else {}),
        }
        data = await _post_json_async(
            f"{self._base_url}/chat/completions",
            {"Authorization": f"Bearer {self._api_key}", "Content-Type": "application/json"},
            payload,
            request.timeout_seconds,
        )
        try:
            choice = data["choices"][0]
            content_text = choice["message"]["content"]
            usage = data.get("usage")
        except (KeyError, IndexError, TypeError) as error:
            raise ProviderInvalidAnswer("unexpected chat/completions shape") from error
        return LLMResponse(
            content=_extract_json_object(content_text),
            model=str(data.get("model", self.model)),
            token_usage={
                "prompt_tokens": int(usage["prompt_tokens"]),
                "completion_tokens": int(usage["completion_tokens"]),
                "total_tokens": int(usage["total_tokens"]),
            }
            if usage
            else None,
            finish_reason=str(choice.get("finish_reason") or "stop"),
        )

    def stream(self, request: LLMRequest) -> AsyncIterator[LLMChunk]:
        raise ProviderUnavailable("streaming is not enabled for this provider build")

    async def health_check(self) -> ProviderHealth:
        # no key-bearing GET probing in-process: the operator checks the key by
        # asking a question; health reports configuration truth.
        return ProviderHealth(healthy=True, detail=f"configured for {self.model}")


class AnthropicCompatibleProvider:
    """The /v1/messages wire (Anthropic)."""

    name = "anthropic_compatible"

    def __init__(
        self, *, api_key: str, model: str, base_url: str = "https://api.anthropic.com"
    ) -> None:
        if not api_key:
            raise AnalystError("an API key is required for the anthropic_compatible provider")
        self._api_key = api_key
        self.model = model
        self._base_url = base_url.rstrip("/")

    async def generate_structured(self, request: LLMRequest) -> LLMResponse:
        payload = {
            "model": self.model,
            "system": request.system_prompt,
            "messages": [
                {
                    "role": m["role"] if m["role"] != "analyst" else "assistant",
                    "content": m["content"],
                }
                for m in request.messages
            ],
            "max_tokens": request.max_output_tokens or 1024,
        }
        data = await _post_json_async(
            f"{self._base_url}/v1/messages",
            {
                "x-api-key": self._api_key,
                "anthropic-version": "2023-06-01",
                "Content-Type": "application/json",
            },
            payload,
            request.timeout_seconds,
        )
        try:
            text_parts = [
                block.get("text", "") for block in data["content"] if block.get("type") == "text"
            ]
            usage = data.get("usage")
        except (KeyError, TypeError) as error:
            raise ProviderInvalidAnswer("unexpected /v1/messages shape") from error
        return LLMResponse(
            content=_extract_json_object("".join(text_parts)),
            model=str(data.get("model", self.model)),
            token_usage={
                "prompt_tokens": int(usage["input_tokens"]),
                "completion_tokens": int(usage["output_tokens"]),
                "total_tokens": int(usage["input_tokens"]) + int(usage["output_tokens"]),
            }
            if usage
            else None,
            finish_reason=str(data.get("stop_reason") or "end_turn"),
        )

    def stream(self, request: LLMRequest) -> AsyncIterator[LLMChunk]:
        raise ProviderUnavailable("streaming is not enabled for this provider build")

    async def health_check(self) -> ProviderHealth:
        return ProviderHealth(healthy=True, detail=f"configured for {self.model}")


async def _post_json_async(
    url: str, headers: Mapping[str, str], payload: Mapping[str, Any], timeout_seconds: float
) -> dict[str, Any]:
    """The sync wire call wrapped for async callers (one short thread hop)."""
    import asyncio

    return await asyncio.to_thread(_post_json, url, headers, payload, timeout_seconds)


class ProviderRegistry:
    """Resolve providers by configured name; expose the capability registry."""

    def __init__(self, providers: Mapping[str, Any]) -> None:
        self._providers = dict(providers)

    def get(self, name: str) -> Any:
        try:
            return self._providers[name]
        except KeyError as error:
            raise ProviderUnavailable(f"provider {name!r} is not configured") from error

    def capabilities(self, name: str) -> dict[str, Any]:
        caps = capabilities_for(name)
        return {
            "structured_output": caps.structured_output,
            "tool_calling": caps.tool_calling,
            "streaming": caps.streaming,
            "context_limit_tokens": caps.context_limit_tokens,
            "constraints": caps.constraints,
        }
