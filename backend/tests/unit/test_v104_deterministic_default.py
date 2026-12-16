"""v10.4 gates: the deterministic analyst is the shipped default.

Live evidence through 2026-12 (production probes + the provider's own
deprecation notices): Groq's free tier fails most reasoning turns — its llama
models were decommissioned on 2026-08-16 and its per-minute/per-day caps were
cut further. A professional product must not lean on a provider it cannot
rely on, so the LLM capability ships OFF (``MP_ANALYST_LLM_ENABLED=false``):

- ``Settings`` defaults ``analyst_llm_enabled`` to False;
- ``_resolve_analyst_agent`` with the switch off serves the deterministic
  analyst even with a pasted key, labeled honestly;
- the page-summary writer uses the deterministic templates under the same
  switch (one consistent story across the product);
- the model fallback chain points at models that actually exist (the v10.3
  chain shipped two IDs the provider decommissioned).

The hybrid routing, model chain, and never-raise guarantees stay intact
behind the flag for operators with a funded provider.
"""

from __future__ import annotations

from pathlib import Path

from marketpulse.application.services.analyst import AnalystService
from marketpulse.application.services.deterministic_analyst import DeterministicAnalyst
from marketpulse.config import Settings

ENV_EXAMPLE = Path(__file__).resolve().parents[2] / ".env.example"


class TestDeterministicByDefault:
    def test_settings_default_disables_the_llm_capability(self) -> None:
        settings = Settings(_env_file=None, environment="test")
        assert settings.analyst_llm_enabled is False, (
            "v10.4: the deterministic analyst is the shipped default — the "
            "2026 free-tier providers cannot carry reasoning turns reliably."
        )

    def test_env_template_ships_the_switch_off(self) -> None:
        text = ENV_EXAMPLE.read_text(encoding="utf-8")
        assert "MP_ANALYST_LLM_ENABLED=false" in text, (
            "the template must ship the switch OFF explicitly"
        )

    def test_resolver_serves_deterministic_even_with_a_key_when_disabled(self) -> None:
        from marketpulse.api.deps import _resolve_analyst_agent

        agent, provider_label, model_name = _resolve_analyst_agent(
            object(),  # type: ignore[arg-type] - the deterministic agent only stores it
            provider_name="auto",
            model_name="deterministic-stub",
            api_key="gsk_a_real_key",
            base_url="https://api.groq.com/openai/v1",
            llm_enabled=False,
        )
        assert isinstance(agent, DeterministicAnalyst)
        assert model_name == "deterministic-stub"
        assert "LLM reasoning disabled by configuration" in provider_label

    def test_resolver_still_builds_the_hybrid_when_enabled(self) -> None:
        from marketpulse.api.deps import _resolve_analyst_agent

        agent, provider_label, _ = _resolve_analyst_agent(
            object(),  # type: ignore[arg-type]
            provider_name="auto",
            model_name="deterministic-stub",
            api_key="gsk_a_real_key",
            base_url="https://api.groq.com/openai/v1",
            llm_enabled=True,
        )
        assert isinstance(agent.agent_kind, str) and agent.agent_kind == "hybrid"
        assert provider_label == "openai_compatible"

    def test_fallback_chain_points_at_surviving_models(self) -> None:
        """The provider decommissioned llama-3.1-8b-instant and
        llama-3.3-70b-versatile on 2026-08-16 (Enterprise-only after) — the
        chain must never point at dead IDs again."""
        from marketpulse.api.deps import _ANALYST_FALLBACK_MODELS

        assert _ANALYST_FALLBACK_MODELS == ("openai/gpt-oss-20b", "qwen/qwen3.8-27b")
        for dead in ("llama-3.3-70b-versatile", "llama-3.1-8b-instant"):
            assert dead not in _ANALYST_FALLBACK_MODELS


class TestInsightsFollowTheMasterSwitch:
    def test_page_summaries_use_templates_when_llm_disabled(self) -> None:
        from marketpulse.api.deps import get_insights_service

        settings = Settings(
            _env_file=None,
            environment="test",
            analyst_llm_enabled=False,
            llm_api_key="gsk_a_real_key",
        )
        service = get_insights_service(settings)
        assert service._model_name == "deterministic-template"
        assert service._provider is None

    def test_page_summaries_use_the_llm_when_enabled(self) -> None:
        from marketpulse.api.deps import get_insights_service

        settings = Settings(
            _env_file=None,
            environment="test",
            analyst_llm_enabled=True,
            llm_api_key="gsk_a_real_key",
        )
        service = get_insights_service(settings)
        assert service._provider is not None
        assert service._model_name != "deterministic-template"


class TestAnalystServiceLabelsStayHonest:
    def test_deterministic_service_describes_itself(self) -> None:
        from datetime import UTC, datetime

        from tests.fakes import (
            FakeAgentRunRepository,
            FakeAuditForTrends,
            FakeClock,
            FakeConversationRepository,
            FakeWorkspaceMemoryRepository,
        )

        info = AnalystService(
            agent=DeterministicAnalyst(object()),  # type: ignore[arg-type]
            conversations=FakeConversationRepository(),
            runs=FakeAgentRunRepository(),
            memories=FakeWorkspaceMemoryRepository(),
            audit=FakeAuditForTrends(),
            clock=FakeClock(datetime(2026, 12, 16, 12, 0, 0, tzinfo=UTC)),
            provider_name="deterministic (LLM reasoning disabled by configuration)",
        ).describe()
        assert info["mode"] == "deterministic"
        assert "disabled by configuration" in info["provider"]
