"""The v8.1 gates born from the user's first-boot failures on Windows.

Three rules these tests pin forever:

1. The SHIPPED `.env.example` must boot Settings verbatim — a template line is
   code. v8 shipped an active ``MP_LLM_PROVIDER`` with a blank key and an empty
   ``MP_ANALYST_DAILY_RUN_QUOTA=``; the first crashed boot (int parse of ""),
   the second would have failed every analyst turn with auth errors. Neither
   can ship again.
2. An EMPTY value for the optional quota means "unlimited", never a parse error.
3. A provider configured with a blank key serves the deterministic agent and
   SAYS so — it must never present itself as a working LLM provider.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from marketpulse.api.deps import _resolve_analyst_agent
from marketpulse.application.services.deterministic_analyst import DeterministicAnalyst
from marketpulse.config import Settings
from marketpulse.infrastructure.llm.pydantic_ai_agent import PydanticAIAnalyst

_BACKEND = Path(__file__).resolve().parents[2]
_TEMPLATE = _BACKEND / ".env.example"


def _template_env() -> dict[str, str]:
    """Every ACTIVE (uncommented) KEY=VALUE line of the shipped template."""
    parsed: dict[str, str] = {}
    for raw_line in _TEMPLATE.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        if not key.startswith("MP_"):
            continue
        parsed[key] = value
    return parsed


def _settings_with(monkeypatch: pytest.MonkeyPatch, env: dict[str, str]) -> Settings:
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    return Settings(_env_file=None, environment="test", log_level="WARNING")


class TestShippedTemplateBoots:
    """Rule 1: the template IS code — it must boot exactly as shipped."""

    def test_settings_boot_from_the_verbatim_template(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        env = _template_env()
        assert env, "the template must contain active MP_ lines to test"
        settings = _settings_with(monkeypatch, env)
        assert settings is not None

    def test_shipped_llm_block_is_keyless_safe_and_key_activates(self) -> None:
        """v9.5 contract: the template ships provider=auto with the four
        MP_LLM_* lines active EXCEPT the key, so (a) a verbatim-template boot
        has no key and stays deterministic, and (b) the ONLY edit a user
        makes is pasting the key. An active provider with an active EMPTY key
        would still be the v8 bug, so the key line ships commented."""
        active = _template_env()
        assert active.get("MP_LLM_PROVIDER") == "auto", (
            "the template must ship MP_LLM_PROVIDER=auto: key present => LLM "
            "(the owner's 'make it LLM' directive); no key => deterministic."
        )
        assert "MP_LLM_API_KEY" not in active, (
            "MP_LLM_API_KEY must ship COMMENTED: an active provider line "
            "with an active empty key is the v8 boot/auth bug."
        )
        # The verbatim template still boots deterministic (no key present).
        settings = Settings(_env_file=None, environment="test")
        assert settings.llm_provider == "auto"
        assert settings.llm_api_key is None

    def test_empty_active_lines_only_on_string_typed_fields(self) -> None:
        # The v6 template intentionally ships setup-filled lines EMPTY
        # (MP_DATABASE_URL= etc. — setup writes real values). That is legal for
        # str/SecretStr fields but CRASHES numeric/bool fields (the v8 quota
        # bug). Rule: an empty active line is only allowed when its Settings
        # field accepts a plain string.
        allowed = {"str", "SecretStr"}
        offenders: list[str] = []
        for key, value in _template_env().items():
            if value.strip() != "":
                continue
            field = Settings.model_fields.get(key.removeprefix("MP_").lower())
            if field is None:
                offenders.append(f"{key} (no such Settings field)")
                continue
            annotation = str(field.annotation or "")
            if not any(kind in annotation for kind in allowed):
                offenders.append(f"{key} ({annotation})")
        assert offenders == [], (
            "empty active template lines crash numeric fields; comment them "
            f"out or fill them: {offenders}"
        )


class TestBlankQuotaMeansUnlimited:
    """Rule 2: '' parses as unlimited (the exact user crash, pinned)."""

    def test_empty_env_value_is_none(self, monkeypatch: pytest.MonkeyPatch) -> None:
        settings = _settings_with(monkeypatch, {"MP_ANALYST_DAILY_RUN_QUOTA": ""})
        assert settings.analyst_daily_run_quota is None

    def test_whitespace_env_value_is_none(self, monkeypatch: pytest.MonkeyPatch) -> None:
        settings = _settings_with(monkeypatch, {"MP_ANALYST_DAILY_RUN_QUOTA": "   "})
        assert settings.analyst_daily_run_quota is None

    def test_real_value_still_parses(self, monkeypatch: pytest.MonkeyPatch) -> None:
        settings = _settings_with(monkeypatch, {"MP_ANALYST_DAILY_RUN_QUOTA": "200"})
        assert settings.analyst_daily_run_quota == 200


class TestBlankKeyServesDeterministicHonestly:
    """Rule 3: provider without a key -> deterministic agent, honest label."""

    def test_blank_key_falls_back_with_honest_label(self) -> None:
        agent, label, model = _resolve_analyst_agent(
            gateway=object(),  # type: ignore[arg-type]
            provider_name="openai_compatible",
            model_name="openai/gpt-oss-120b",
            api_key="   ",
            base_url="https://api.groq.com/openai/v1",
        )
        assert agent.agent_kind == "deterministic"
        assert "no API key set" in label
        assert label.startswith("openai_compatible")
        assert model == "deterministic-stub"

    def test_none_key_falls_back_the_same_way(self) -> None:
        agent, label, _ = _resolve_analyst_agent(
            gateway=object(),  # type: ignore[arg-type]
            provider_name="openai_compatible",
            model_name="openai/gpt-oss-120b",
            api_key=None,
            base_url=None,
        )
        assert agent.agent_kind == "deterministic"
        assert "no API key set" in label

    def test_every_honest_label_fits_the_agent_runs_provider_column(self) -> None:
        """v9.7 regression pin: the fallback labels ARE the stored provider.

        The deterministic-mode label overflowed agent_runs.provider (40 chars)
        and every no-key analyst ask answered 500 (StringDataRightTruncation,
        found live on the E2E pass). Every label the resolver can produce must
        fit the column the run record writes it to.
        """
        from marketpulse.infrastructure.db.models.analyst import AgentRunORM

        column = next(c for c in AgentRunORM.__table__.columns if c.name == "provider")
        column_length = column.type.length
        assert column_length is not None and column_length >= 100
        for provider, key in (
            ("auto", None),
            ("auto", "   "),
            ("openai_compatible", None),
            ("openai_compatible", "sk-key"),
            ("anthropic_compatible", None),
            ("stub", None),
            ("stub", "sk-key"),
        ):
            _, label, _ = _resolve_analyst_agent(
                gateway=object(),  # type: ignore[arg-type]
                provider_name=provider,
                model_name="openai/gpt-oss-120b",
                api_key=key,
                base_url=None,
            )
            assert len(label) <= column_length, (provider, key, label)

    def test_configured_key_runs_the_llm_path(self) -> None:
        agent, label, _ = _resolve_analyst_agent(
            gateway=object(),  # type: ignore[arg-type]
            provider_name="openai_compatible",
            model_name="openai/gpt-oss-120b",
            api_key="gsk_test",
            base_url="https://api.groq.com/openai/v1",
        )
        # v9.7.6: the configured key now serves the HYBRID agent — per-task
        # routing with the LLM (PydanticAI) wrapped inside it.
        assert agent.agent_kind == "hybrid"
        assert isinstance(agent._llm, PydanticAIAnalyst)
        assert isinstance(agent._deterministic, DeterministicAnalyst)
        assert label == "openai_compatible"

    def test_stub_needs_no_key_and_reports_stub(self) -> None:
        agent, label, model = _resolve_analyst_agent(
            gateway=object(),  # type: ignore[arg-type]
            provider_name="stub",
            model_name="deterministic-stub",
            api_key=None,
            base_url=None,
        )
        assert agent.agent_kind == "deterministic"
        assert label == "stub"
        assert model == "deterministic-stub"

    def test_auto_provider_with_key_activates_the_llm_path(self) -> None:
        """v9.5 "key present => LLM": the new default provider "auto" must
        not let a pasted key sit idle — the owner's top complaint ("the
        analyst is still deterministic"). auto + key upgrades to
        openai_compatible with the shipped Groq default model."""
        agent, label, model = _resolve_analyst_agent(
            gateway=object(),  # type: ignore[arg-type]
            provider_name="auto",
            model_name="deterministic-stub",
            api_key="gsk_test",
            base_url=None,
        )
        assert agent.agent_kind == "hybrid"
        assert label == "openai_compatible"
        assert model == "openai/gpt-oss-120b"

    def test_auto_provider_without_key_falls_back_honestly(self) -> None:
        agent, label, model = _resolve_analyst_agent(
            gateway=object(),  # type: ignore[arg-type]
            provider_name="auto",
            model_name="deterministic-stub",
            api_key=None,
            base_url=None,
        )
        assert agent.agent_kind == "deterministic"
        assert label == "auto (no API key set - deterministic fallback)"
        assert model == "deterministic-stub"

    def test_auto_provider_with_key_keeps_a_custom_model(self) -> None:
        agent, label, model = _resolve_analyst_agent(
            gateway=object(),  # type: ignore[arg-type]
            provider_name="auto",
            model_name="llama-3.3-70b-versatile",
            api_key="gsk_test",
            base_url="https://api.groq.com/openai/v1",
        )
        assert agent.agent_kind == "hybrid"
        assert model == "llama-3.3-70b-versatile"

    def test_explicit_stub_with_key_stays_deterministic(self) -> None:
        """Opting out must remain possible: an explicit MP_LLM_PROVIDER=stub
        WITH a key serves the deterministic agent, honestly labeled."""
        agent, label, model = _resolve_analyst_agent(
            gateway=object(),  # type: ignore[arg-type]
            provider_name="stub",
            model_name="deterministic-stub",
            api_key="gsk_test",
            base_url=None,
        )
        assert agent.agent_kind == "deterministic"
        assert label == "stub"
        assert model == "deterministic-stub"
