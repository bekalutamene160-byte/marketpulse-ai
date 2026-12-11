"""v9.7.5 gates: the agent-solidity fixes the owner's 13:51-14:06 session demanded.

- greetings/tests are refused BEFORE any provider call (searching "hello"
  across five engines was unprofessional and burned the free APIs' budgets);
- Reddit sends a browser-shaped UA (the identifying UA now 403s on
  reddit.com/*.json, which collapsed Customer Voice onto Hacker News) and
  falls back to a site:reddit.com engine search when Reddit still refuses;
- tool results are capped at the gateway boundary (Groq free tier rejects
  requests above 8000 TPM — the live log showed 413 at 14458/21627 tokens,
  killing every follow-up turn, including "read the report above");
- HTTP 413 retries the turn fresh once, then fails with an honest
  token-limit message instead of a generic provider rejection.
"""

from __future__ import annotations

import asyncio
import json
import sys
from types import ModuleType, SimpleNamespace
from uuid import uuid4

import pytest

from marketpulse.config import Settings
from marketpulse.domain.analyst import DEFAULT_BUDGETS
from marketpulse.infrastructure.discovery.base import (
    DiscoveryItem,
    ProviderUnavailable,
)
from marketpulse.infrastructure.discovery.providers import RedditProvider
from marketpulse.infrastructure.discovery.registry import _is_trivial_query, run_discovery

# --- the greeting/test guard ---------------------------------------------------


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("hello", True),
        ("hi", True),
        ("hello!", True),
        ("hii", True),
        ("test", True),
        ("testing", True),
        ("ok", True),
        ("thank you", True),
        ("good morning", True),
        ("???", True),
        ("a", True),
        ("   ", True),
        ("laptops", False),
        ("laptop battery complaints", False),
        ("hello world", False),
        ("hi-fi laptops", False),
        ("notes app", False),
    ],
)
def test_trivial_query_classification(query: str, expected: bool) -> None:
    assert _is_trivial_query(query) is expected


class _SpyProvider:
    """Records calls; raises if the guard ever lets a trivial query through."""

    def __init__(self, name: str, items: list[DiscoveryItem] | None = None) -> None:
        self.name = name
        self._items = items or []
        self.calls: list[str] = []

    def fetch(self, query: str, *, limit: int, geography: str) -> list[DiscoveryItem]:
        self.calls.append(query)
        return self._items


def _registry(monkeypatch: pytest.MonkeyPatch, providers: dict[str, _SpyProvider]) -> Settings:
    """Patch the registry with UNKNOWN provider names: the guard path never
    builds providers, and unknown names route through the generic `cls()`
    constructor instead of the real network-backed special cases."""
    monkeypatch.setenv("MP_DISCOVERY_ENABLED", "true")
    monkeypatch.setenv("MP_DISCOVERY_CACHE_SECONDS", "600")
    monkeypatch.setenv("MP_DISCOVERY_COMPLAINTS_PROVIDERS", "alpha,beta")
    monkeypatch.setenv("MP_DISCOVERY_WEB_PROVIDERS", "alpha,beta")
    import marketpulse.infrastructure.discovery.registry as reg

    def _class_for(provider: _SpyProvider):
        return lambda *args, **kwargs: provider

    monkeypatch.setattr(
        reg, "_PROVIDER_CLASSES", {name: _class_for(p) for name, p in providers.items()}
    )
    return Settings(_env_file=None, environment="test", log_level="WARNING")


def test_greetings_are_refused_before_any_provider_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    alpha = _SpyProvider("alpha")
    beta = _SpyProvider("beta")
    settings = _registry(monkeypatch, {"alpha": alpha, "beta": beta})

    run = run_discovery(settings, "complaints", "hello", limit=8, sleep=lambda _: None)

    assert run.degraded
    assert alpha.calls == [] and beta.calls == []  # NO network happened
    assert any("not a searchable topic" in note for note in run.notes)
    assert "laptop battery complaints" in " ".join(run.notes)


def test_real_topics_still_reach_the_providers(monkeypatch: pytest.MonkeyPatch) -> None:
    alpha = _SpyProvider(
        "alpha",
        [
            DiscoveryItem(
                title="Battery drains in weeks",
                url="https://www.reddit.com/r/laptops/comments/x",
                snippet="my battery died",
                source_name="Reddit r/laptops",
            )
        ],
    )
    beta = _SpyProvider("beta")
    settings = _registry(monkeypatch, {"alpha": alpha, "beta": beta})

    run = run_discovery(
        settings, "complaints", "laptop battery complaints", limit=8, sleep=lambda _: None
    )

    assert not run.degraded
    assert alpha.calls == ["laptop battery complaints"]
    assert beta.calls == ["laptop battery complaints"]


# --- Reddit: browser UA + site-scoped engine fallback ---------------------------


def _reddit_api_payload() -> dict[str, object]:
    return {
        "data": {
            "children": [
                {
                    "data": {
                        "title": "Battery dies in weeks",
                        "selftext": "My laptop battery drained in two weeks.",
                        "permalink": "/r/laptops/comments/abc/battery/",
                        "subreddit": "laptops",
                        "created_utc": "1764600000",
                        "id": "abc",
                        "score": 42,
                        "num_comments": 7,
                    }
                }
            ]
        }
    }


def test_reddit_json_call_sends_browser_user_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    observed: dict[str, object] = {}

    def fake_http_get(url: str, **kwargs: object) -> bytes:
        observed["url"] = url
        observed["headers"] = kwargs.get("headers")
        return json.dumps(_reddit_api_payload()).encode()

    import marketpulse.infrastructure.discovery.providers as providers_module

    monkeypatch.setattr(providers_module, "http_get", fake_http_get)
    items = RedditProvider(timeout_seconds=1, retries=0).fetch(
        "laptop battery", limit=5, geography="US"
    )

    assert len(items) == 1 and items[0].source_name == "Reddit r/laptops"
    headers = observed["headers"]
    assert isinstance(headers, dict)
    assert str(headers["User-Agent"]).startswith("Mozilla/5.0")
    assert headers["Accept"] == "application/json"


class _FakeDDGS:
    def __init__(self) -> None:
        self.queries: list[str] = []

    def text(self, query: str, *, max_results: int, backend: str, region: str):
        self.queries.append(query)
        assert "site:reddit.com" in query
        return [
            {
                "title": "Battery dies in weeks",
                "href": "https://www.reddit.com/r/laptops/comments/xyz/battery/",
                "body": "engine-indexed thread",
            },
            {
                "title": "Not reddit at all",
                "href": "https://www.example.com/reviews",
                "body": "should be filtered out",
            },
        ]


def test_reddit_falls_back_to_site_scoped_engines_when_blocked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def blocked_http_get(url: str, **kwargs: object) -> bytes:
        raise ProviderUnavailable("HTTP 403 from url")

    import marketpulse.infrastructure.discovery.providers as providers_module

    monkeypatch.setattr(providers_module, "http_get", blocked_http_get)

    fake_ddgs = ModuleType("ddgs")
    fake_ddgs.DDGS = _FakeDDGS  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "ddgs", fake_ddgs)

    items = RedditProvider(timeout_seconds=1, retries=0).fetch(
        "laptop battery", limit=5, geography="US"
    )

    assert len(items) == 1
    assert items[0].source_name == "Reddit r/laptops"
    assert items[0].url and items[0].url.startswith("https://www.reddit.com/r/")
    assert "engine-indexed thread" in items[0].snippet


def test_reddit_raises_honest_error_when_both_paths_fail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def blocked_http_get(url: str, **kwargs: object) -> bytes:
        raise ProviderUnavailable("HTTP 403 from url")

    import marketpulse.infrastructure.discovery.providers as providers_module

    monkeypatch.setattr(providers_module, "http_get", blocked_http_get)

    fake_ddgs = ModuleType("ddgs")

    class _EmptyDDGS:
        def text(self, query: str, *, max_results: int, backend: str, region: str):
            return []

    fake_ddgs.DDGS = _EmptyDDGS  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "ddgs", fake_ddgs)

    with pytest.raises(ProviderUnavailable, match="HTTP 403 from url"):
        RedditProvider(timeout_seconds=1, retries=0).fetch(
            "laptop battery", limit=5, geography="US"
        )


# --- tool result caps (the 413 fix) ---------------------------------------------


def _fat_output(rows: int = 40) -> dict[str, object]:
    results = [
        {
            "id": f"row-{i}",
            "label": f"Result {i}",
            "snippet": "x" * 900,
            "scraped": {"page": "y" * 600, "prices": [10 + i]},
        }
        for i in range(rows)
    ]
    return {
        "results": results,
        "citations": [
            {"entity_type": "web_result", "entity_id": f"row-{i}", "label": f"Result {i}"}
            for i in range(rows)
        ],
        "limitations": "Public search results are discovery leads.",
    }


def test_cap_tool_output_trims_fat_results_to_the_budget() -> None:
    from marketpulse.infrastructure.llm.pydantic_ai_agent import (
        _TOOL_OUTPUT_CHAR_BUDGET,
        _cap_tool_output,
    )

    fat = _fat_output()
    assert len(json.dumps(fat)) > _TOOL_OUTPUT_CHAR_BUDGET * 2

    capped = _cap_tool_output(fat)  # type: ignore[arg-type]

    assert len(json.dumps(capped, default=str)) <= _TOOL_OUTPUT_CHAR_BUDGET + 600
    assert len(capped["results"]) >= 2
    assert len(capped["results"]) < len(fat["results"])
    assert "were trimmed" in str(capped["limitations"])
    kept_ids = {row["id"] for row in capped["results"]}
    for citation in capped["citations"]:
        assert citation["entity_id"] in kept_ids  # no dangling references


def test_cap_tool_output_leaves_small_results_untouched() -> None:
    from marketpulse.infrastructure.llm.pydantic_ai_agent import _cap_tool_output

    small = {
        "results": [{"id": "row-1", "label": "Small", "snippet": "tiny"}],
        "citations": [{"entity_type": "web_result", "entity_id": "row-1"}],
        "limitations": "",
    }
    assert _cap_tool_output(small) is small  # same object: nothing was copied


# --- the 413 path: fresh-turn retry, then an honest token-limit failure ---------


class _FakeGateway:
    def execute(self, ctx: object, *, run_id: object, name: str, arguments: object, role: str):
        return SimpleNamespace(
            ok=True,
            name=name,
            latency_ms=1,
            rows=0,
            error_code=None,
            output={"results": [{"id": "x", "label": "x"}], "citations": []},
        )


def _make_agent(monkeypatch: pytest.MonkeyPatch, outcomes: list[Exception | str]) -> object:
    from marketpulse.application.ports.analyst import AgentTurnRequest
    from marketpulse.infrastructure.llm.pydantic_ai_agent import PydanticAIAnalyst

    calls = {"n": 0}

    class FakeAgent:
        def __init__(self, *, model, output_type, system_prompt, tools, **_kwargs) -> None:
            self._tools = tools

        async def run(self, prompt: str, *, usage_limits):
            index = min(calls["n"], len(outcomes) - 1)
            calls["n"] += 1
            outcome = outcomes[index]
            if isinstance(outcome, Exception):
                raise outcome
            return SimpleNamespace(output=outcome)

    class FakeUsageLimits:
        def __init__(self, **kwargs: object) -> None:
            for key, value in kwargs.items():
                setattr(self, key, value)

    fake_module = ModuleType("pydantic_ai")
    fake_module.Agent = FakeAgent  # type: ignore[attr-defined]
    fake_module.UsageLimits = FakeUsageLimits  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "pydantic_ai", fake_module)

    gateway = _FakeGateway()
    agent = PydanticAIAnalyst(
        gateway, provider_name="openai_compatible", model_name="test-model", api_key="test-key"
    )
    monkeypatch.setattr(agent, "_resolve_model", lambda _module=None: object())
    request = AgentTurnRequest(
        run_id=uuid4(),
        organization_id=uuid4(),
        user_id=uuid4(),
        question="Summarize the report above",
        history=(),
        workspace_memories=(),
        budgets=DEFAULT_BUDGETS,
        allowlisted_tools=frozenset(),
    )
    return agent, request


class _FakeProviderHTTPError(Exception):
    """Shaped like openai.APIStatusError: status_code + body dict."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status
        self.body = {"error": {"message": message}}


def _groq_413() -> Exception:
    return _FakeProviderHTTPError(
        413,
        "Request too large for model `openai/gpt-oss-120b` on tokens per minute "
        "(TPM): Limit 8000, Requested 14458, please reduce your message size",
    )


def test_http_413_retries_the_turn_fresh_then_succeeds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    good_answer = json.dumps(
        {
            "answer": "Found your report.",
            "status": "succeeded",
            "abstention": None,
            "citations": [],
            "confidence": None,
            "limitations": "",
        }
    )
    agent, request = _make_agent(monkeypatch, [_groq_413(), good_answer])

    result = asyncio.run(agent.answer(request))  # type: ignore[attr-defined]

    assert result.status == "succeeded"
    assert "Found your report." in result.text


def test_persistent_413_fails_with_an_honest_token_limit_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from marketpulse.infrastructure.llm.providers import ProviderRejectedRequest

    agent, request = _make_agent(monkeypatch, [_groq_413(), _groq_413()])

    with pytest.raises(ProviderRejectedRequest, match="token limit exceeded"):
        asyncio.run(agent.answer(request))  # type: ignore[attr-defined]
