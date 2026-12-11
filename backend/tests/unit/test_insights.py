"""v9.5 insights service + route tests: mode-labeled page summaries.

v9.7 additions (the owner's live report "the AI summary on every page is
completely not working"):
- an ARRAY payload (what the pages actually send - catalogue, competitors,
  trends all load row arrays) reaches the writer as {"items": [...]} and NEVER
  422s - the old ``dict[str, Any]`` rejected every one of them;
- the deterministic writer names the entities, extracts price evidence and
  status distributions from the payload's own rows (the "10 competitors - who
  are they, what do they sell, how do prices sit" requirement);
- the mode honesty line lives in evidence_notes (the summary text carries
  analysis, not setup instructions).

Contracts pinned:
- deterministic writer serves without a key, honestly labeled;
- the LLM writer serves when a provider is configured, labeled llm;
- a provider failure or unparseable answer falls back to deterministic —
  the summary card NEVER renders an error;
- identical payloads hit the in-process cache (one bill, not two);
- the route rate-limits per org+user (429) and bounds the payload.
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi.testclient import TestClient

from marketpulse.application.ports.analyst import LLMRequest, LLMResponse
from marketpulse.application.services.insights import InsightsService
from marketpulse.core.tenancy import TenantContext

ORG = uuid.uuid4()
CTX = TenantContext(organization_id=ORG, user_id=uuid.uuid4())


class FakeLLMProvider:
    name = "openai_compatible"
    model = "openai/gpt-oss-120b"

    def __init__(self, content: dict[str, Any] | None = None, error: Exception | None = None):
        self.calls = 0
        self._content = content or {
            "summary": "Catalogue growing: 10 products across 2 categories.",
            "highlights": ["Laptops lead with 6 products"],
            "evidence_notes": ["Counts from this page's own data"],
        }
        self._error = error

    async def generate_structured(self, request: LLMRequest) -> LLMResponse:
        self.calls += 1
        if self._error is not None:
            raise self._error
        return LLMResponse(
            content=self._content, model=self.model, token_usage=None, finish_reason="stop"
        )


class TestDeterministicMode:
    def test_no_key_serves_honest_template(self) -> None:
        svc = InsightsService(provider=None, model_name="deterministic-template")
        result = svc.summarize(CTX, page="overview", title="Overview", payload={"products": 10})
        assert result.mode == "deterministic"
        assert "products" in result.summary
        # mode honesty is an evidence note, not setup chatter in the summary
        assert any("deterministic" in note.lower() for note in result.evidence_notes)

    def test_empty_payload_gets_onboarding_text(self) -> None:
        svc = InsightsService(provider=None, model_name="deterministic-template")
        result = svc.summarize(CTX, page="trends", title="Trends", payload={})
        assert "nothing recorded" in result.summary


class TestDeterministicRowInsight:
    """v9.7: the template analyst reads the rows (who / what / price / status)."""

    def _svc(self) -> InsightsService:
        return InsightsService(provider=None, model_name="deterministic-template")

    def test_names_the_entities(self) -> None:
        rows = [
            {"name": "Amazon", "lifecycle": "approved"},
            {"name": "Apple", "lifecycle": "candidate"},
        ]
        result = self._svc().summarize(
            CTX, page="competitors", title="Competitors", payload={"items": rows}
        )
        assert "Amazon" in result.summary and "Apple" in result.summary
        assert "2 record(s)" in result.summary

    def test_extracts_price_evidence_range(self) -> None:
        rows = [
            {"name": "Shop A", "price_min": 1099.0, "currency": "GBP"},
            {"name": "Shop B", "price_min": 1499.0},
        ]
        result = self._svc().summarize(
            CTX, page="competitors", title="Competitors", payload={"items": rows}
        )
        joined = " ".join([result.summary, *result.highlights])
        assert "1,099" in joined and "1,499" in joined

    def test_price_from_string_evidence_with_currency(self) -> None:
        rows = [
            {"name": "KingsLaptop", "price_sample": "£1,250.00"},
            {"name": "PixelShop", "price_sample": "£999"},
        ]
        result = self._svc().summarize(
            CTX, page="competitors", title="Competitors", payload={"items": rows}
        )
        joined = " ".join([result.summary, *result.highlights])
        assert "£999" in joined and "1,250" in joined

    def test_status_distribution(self) -> None:
        rows = [
            {"name": "A", "lifecycle": "candidate"},
            {"name": "B", "lifecycle": "candidate"},
            {"name": "C", "lifecycle": "monitored"},
        ]
        result = self._svc().summarize(
            CTX, page="competitors", title="Competitors", payload={"items": rows}
        )
        assert any("2 candidate" in h and "1 monitored" in h for h in result.highlights)

    def test_what_they_sell_highlight(self) -> None:
        rows = [
            {"name": "A", "market": "laptops in Addis Ababa"},
            {"name": "B", "market": "phones"},
        ]
        result = self._svc().summarize(
            CTX, page="competitors", title="Competitors", payload={"items": rows}
        )
        assert any("laptops in Addis Ababa" in h for h in result.highlights)

    def test_ten_competitors_owner_scenario(self) -> None:
        """The owner's exact example: ten found competitors -> identify them."""
        rows = [
            {
                "name": f"Competitor {i}",
                "lifecycle": "candidate",
                "market": "laptops",
                "price_sample": f"£{1000 + i}",
            }
            for i in range(10)
        ]
        result = self._svc().summarize(
            CTX, page="competitors", title="Competitors", payload={"items": rows}
        )
        assert "10 record(s)" in result.summary
        assert "Competitor 0" in result.summary and "5 more" in result.summary
        assert any("£1,00" in h or "1,000" in h for h in result.highlights)
        assert any("10 candidate" in h for h in result.highlights)


class TestLLMMode:
    def test_configured_provider_serves_llm_summary(self) -> None:
        provider = FakeLLMProvider()
        svc = InsightsService(provider=provider, model_name="openai/gpt-oss-120b")
        result = svc.summarize(CTX, page="overview", title="Overview", payload={"products": 10})
        assert result.mode == "llm"
        assert result.summary.startswith("Catalogue growing")
        assert result.highlights == ("Laptops lead with 6 products",)

    def test_provider_failure_falls_back_never_errors(self) -> None:
        provider = FakeLLMProvider(error=RuntimeError("provider down"))
        svc = InsightsService(provider=provider, model_name="openai/gpt-oss-120b")
        result = svc.summarize(CTX, page="overview", title="Overview", payload={"products": 10})
        assert result.mode == "deterministic"  # graceful, labeled honestly

    def test_empty_llm_answer_falls_back(self) -> None:
        provider = FakeLLMProvider(content={"summary": "   "})
        svc = InsightsService(provider=provider, model_name="m")
        result = svc.summarize(CTX, page="overview", title="Overview", payload={"x": 1})
        assert result.mode == "deterministic"

    def test_competitor_page_prompt_gets_page_focus(self) -> None:
        captured: dict[str, LLMRequest] = {}

        class CaptureProvider(FakeLLMProvider):
            async def generate_structured(self, request: LLMRequest) -> LLMResponse:  # type: ignore[override]
                captured["request"] = request
                return await super().generate_structured(request)

        svc = InsightsService(provider=CaptureProvider(), model_name="m")
        svc.summarize(CTX, page="competitors", title="Competitors", payload={"items": []})
        system = captured["request"].system_prompt
        assert "WHO they are" in system or "who they are" in system
        assert "competitors" in system.lower()


class TestCache:
    def test_identical_payload_hits_cache(self) -> None:
        provider = FakeLLMProvider()
        svc = InsightsService(provider=provider, model_name="m")
        first = svc.summarize(CTX, page="overview", title="Overview", payload={"a": 1})
        second = svc.summarize(CTX, page="overview", title="Overview", payload={"a": 1})
        assert first is second  # cached object, one provider call
        assert provider.calls == 1
        changed = svc.summarize(CTX, page="overview", title="Overview", payload={"a": 2})
        assert changed is not first
        assert provider.calls == 2


def _client() -> TestClient:
    from marketpulse.config import Settings
    from marketpulse.main import create_app

    settings = Settings(
        _env_file=None,
        environment="test",
        log_level="WARNING",
        database_url=None,
        redis_url=None,
        enable_dev_tenant_header=True,
    )
    app = create_app(settings, None)
    return TestClient(app)


_HEADERS = {"X-MP-Organization": str(ORG), "X-MP-User": str(CTX.user_id)}


class TestRoutes:
    def test_capabilities_and_summary_on_the_wire(self) -> None:
        client = _client()
        caps = client.get("/api/v1/insights/capabilities", headers=_HEADERS)
        assert caps.status_code == 200
        assert caps.json()["mode"] == "deterministic"
        summary = client.post(
            "/api/v1/insights/summary",
            headers=_HEADERS,
            json={"page": "overview", "title": "Overview", "payload": {"products": 10}},
        )
        assert summary.status_code == 200
        body = summary.json()
        assert body["mode"] == "deterministic"
        assert body["page"] == "overview"

    def test_array_payload_is_normalized_not_422(self) -> None:
        """THE v9.7 regression test: pages send row arrays, never an error."""
        client = _client()
        rows = [
            {"name": "Amazon", "lifecycle": "candidate"},
            {"name": "Apple", "lifecycle": "candidate"},
        ]
        response = client.post(
            "/api/v1/insights/summary",
            headers=_HEADERS,
            json={"page": "competitors", "title": "Competitors", "payload": rows},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["mode"] == "deterministic"
        assert "Amazon" in body["summary"]

    def test_null_payload_is_accepted(self) -> None:
        client = _client()
        response = client.post(
            "/api/v1/insights/summary",
            headers=_HEADERS,
            json={"page": "trends", "title": "Trends", "payload": None},
        )
        assert response.status_code == 200
        assert "nothing recorded" in response.json()["summary"]

    def test_bad_page_name_is_422(self) -> None:
        client = _client()
        response = client.post(
            "/api/v1/insights/summary",
            headers=_HEADERS,
            json={"page": "Not A Slug!", "title": "x", "payload": {}},
        )
        assert response.status_code == 422

    def test_rate_limit_429(self) -> None:
        client = _client()
        last = 200
        for _ in range(35):
            last = client.post(
                "/api/v1/insights/summary",
                headers=_HEADERS,
                json={"page": "overview", "title": "Overview", "payload": {"n": 1}},
            ).status_code
            if last == 429:
                break
        assert last == 429
