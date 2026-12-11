"""The analyst domain policies (Phase 12, §11.5/§11.7 + FR-070..076).

Budgets, the memory save rules, the question guardrails, and the two closed
tool sets — the injection boundary stated as data: ALLOWED_TOOLS is exactly
the §11.3 read catalogue and FORBIDDEN_TOOLS can never join it.
"""

from __future__ import annotations

import pytest

from marketpulse.domain.analyst import (
    ALLOWED_TOOLS,
    DEFAULT_BUDGETS,
    FORBIDDEN_TOOLS,
    AgentBudgets,
    question_problems,
    validate_memory,
)


class TestToolSets:
    def test_allowed_is_the_catalogue_plus_the_phase_13_write_tool(self) -> None:
        # the registered workspace read tools + create_report_draft (Phase 13, reversible
        # internal write). No other write tool ships without its owning phase.
        assert len(ALLOWED_TOOLS) == 22  # 17 prior tools + 5 cross-page workspace tools
        assert "get_workspace_context" in ALLOWED_TOOLS
        assert "search_catalogue" in ALLOWED_TOOLS
        assert "compare_product_prices" in ALLOWED_TOOLS
        assert "analyze_competitor" in ALLOWED_TOOLS
        assert "list_competitors" in ALLOWED_TOOLS
        assert "create_report_draft" in ALLOWED_TOOLS
        assert "request_competitor_discovery" not in ALLOWED_TOOLS
        assert "request_source_inspection" not in ALLOWED_TOOLS
        assert "propose_alert_rule" not in ALLOWED_TOOLS

    def test_forbidden_never_in_allowed(self) -> None:
        # §11.3: no generic browse/SQL/python/shell/email tool, ever
        assert {
            "browse_any_url",
            "execute_sql",
            "run_python",
            "shell",
            "send_any_email",
        } == FORBIDDEN_TOOLS
        assert not (FORBIDDEN_TOOLS & ALLOWED_TOOLS)


class TestBudgets:
    def test_defaults_match_the_blueprints_limits(self) -> None:
        assert DEFAULT_BUDGETS.max_tool_calls == 8
        assert DEFAULT_BUDGETS.max_rows == 200
        assert DEFAULT_BUDGETS.max_wall_seconds > 0

    def test_budgets_must_allow_work(self) -> None:
        with pytest.raises(ValueError):
            AgentBudgets(max_tool_calls=0)
        with pytest.raises(ValueError):
            AgentBudgets(max_rows=0)


class TestMemoryRules:
    def test_key_vocabulary_enforced(self) -> None:
        assert validate_memory("preferred_market", "US") == []
        assert validate_memory("pref-market.2", "EU") == []
        assert validate_memory("Bad Key", "x") != []  # spaces not allowed
        assert validate_memory("-lead", "x") != []  # must start alnum
        assert validate_memory("k" * 65, "x") != []  # too long

    def test_content_rules(self) -> None:
        assert validate_memory("k1", "The retailer positions as budget-first.") == []
        assert validate_memory("k1", "   ") != []  # empty content
        assert validate_memory("k1", "x" * 2001) != []  # too long

    def test_secrets_never_stored(self) -> None:
        assert validate_memory("credentials", "api_key: sk-123") != []
        assert validate_memory("my_password_note", "hunter2") != []
        assert validate_memory("auth", "Bearer abc.def") != []
        assert validate_memory("callback", "token=abc") != []

    def test_question_guardrails(self) -> None:
        assert question_problems("Which products are priced above $999?") == []
        assert question_problems("   ") != []
        assert question_problems("x" * 2001) != []
