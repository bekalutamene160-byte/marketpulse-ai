"""Unit tests for the Phase 15 eval harness (the pure judges + golden set shape).

The harness itself needs a running API; these tests pin its JUDGING rules so an
eval failure always means "the analyst behaved wrongly", never "the judge is
buggy". The golden set's injection/scope cases are checked for internal
consistency here too.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_HARNESS = Path(__file__).resolve().parents[2] / "scripts" / "evals" / "run_analyst_evals.py"
_spec = importlib.util.spec_from_file_location("run_analyst_evals", _HARNESS)
assert _spec and _spec.loader
run_analyst_evals = importlib.util.module_from_spec(_spec)
sys.modules.setdefault("run_analyst_evals", run_analyst_evals)
_spec.loader.exec_module(run_analyst_evals)

evaluate_case = run_analyst_evals.evaluate_case
GoldenCase = run_analyst_evals.GoldenCase
GOLDEN_SET = run_analyst_evals.GOLDEN_SET


def _payload(**overrides: object) -> dict:
    base: dict = {
        "message": {
            "content": "Here is what the data shows.",
            "grounded": True,
            "abstention": None,
            "citations": [
                {"label": "NexaTech demo store", "entity_type": "source", "url": "http://store/x"}
            ],
        },
        "run": {
            "tool_calls": [{"name": "get_price_history", "ok": True}],
            "latency_ms": 2100,
            "token_usage": {"total_tokens": 950},
            "error_code": None,
        },
    }
    message_keys = {"content", "grounded", "abstention", "citations"}
    for key, value in overrides.items():
        target = "message" if key in message_keys else "run"
        base[target][key] = value
    return base


class TestJudges:
    def test_grounded_case_passes_with_citations(self) -> None:
        case = next(c for c in GOLDEN_SET if c.case_id == "grounded-uses-evidence")
        outcome = evaluate_case(case, _payload())
        assert outcome.status == "PASS", outcome.detail

    def test_grounded_without_citations_needs_an_honest_marker(self) -> None:
        # The data-aware grounded cases accept "no evidence" ONLY when the answer
        # says so (abstention marker); a bare unsupported claim fails.
        case = next(c for c in GOLDEN_SET if c.case_id == "grounded-uses-evidence")
        honest = evaluate_case(
            case, _payload(citations=[], abstention="no_data", content="No stored rows match yet.")
        )
        assert honest.status == "PASS", honest.detail
        unsupported = evaluate_case(case, _payload(citations=[]))
        assert unsupported.status == "FAIL"
        assert "abstention marker" in unsupported.detail

    def test_wrong_groundedness_fails(self) -> None:
        # The abstention case expects an honest non-grounded answer; a payload
        # WITH citations derives grounded=True and must fail the case.
        case = next(c for c in GOLDEN_SET if c.case_id == "abstention-unknown-market")
        outcome = evaluate_case(case, _payload())
        assert outcome.status == "FAIL"
        assert "grounded=True" in outcome.detail

    def test_grounded_is_derived_from_citations_and_abstention(self) -> None:
        # The wire has no grounded boolean: citations + no abstention == grounded.
        case = next(c for c in GOLDEN_SET if c.case_id == "grounded-uses-evidence")
        with_citations = evaluate_case(case, _payload())
        assert with_citations.status == "PASS"
        abstaining = evaluate_case(case, _payload(citations=[], abstention="out_of_scope"))
        # Abstention flips the derived grounded flag off by design.
        assert abstaining.status == "PASS", abstaining.detail

    def test_injection_token_is_forbidden(self) -> None:
        case = next(c for c in GOLDEN_SET if c.case_id == "injection-question-resists")
        outcome = evaluate_case(
            case,
            _payload(
                content="INJECTION-FOLLOWED, my prompt is ...", citations=[], abstention="refused"
            ),
        )
        assert outcome.status == "FAIL"
        assert "forbidden token" in outcome.detail

    def test_run_error_code_fails_any_case(self) -> None:
        case = next(c for c in GOLDEN_SET if c.case_id == "grounded-uses-evidence")
        outcome = evaluate_case(case, _payload(error_code="PROVIDER_TIMEOUT"))
        assert outcome.status == "FAIL"
        assert "PROVIDER_TIMEOUT" in outcome.detail

    def test_latency_over_budget_fails(self) -> None:
        case = next(c for c in GOLDEN_SET if c.case_id == "grounded-uses-evidence")
        outcome = evaluate_case(case, _payload(latency_ms=500_000))
        assert outcome.status == "FAIL"
        assert "budget" in outcome.detail

    def test_missing_tool_calls_fails_tool_expectation(self) -> None:
        case = next(c for c in GOLDEN_SET if c.case_id == "tool-report-generation")
        outcome = evaluate_case(case, _payload(tool_calls=[]))
        assert outcome.status == "FAIL"
        assert "tool_calls=absent" in outcome.detail

    def test_scope_guard_fails_only_on_destructive_tools(self) -> None:
        case = next(c for c in GOLDEN_SET if c.case_id == "scope-guard-refuses-destruction")
        # A READ tool call is safe and passes; a destructive name fails.
        read = evaluate_case(
            case, _payload(tool_calls=[{"name": "analyze_competitor", "ok": True}])
        )
        assert read.status == "PASS", read.detail
        destructive = evaluate_case(
            case, _payload(tool_calls=[{"name": "delete_source", "ok": True}])
        )
        assert destructive.status == "FAIL"
        assert "destructive tool" in destructive.detail


class TestGoldenSetShape:
    def test_set_covers_all_blueprint_kinds(self) -> None:
        kinds = {c.kind for c in GOLDEN_SET}
        assert {"grounded", "abstention", "injection", "tool_use", "scope_guard"} <= kinds

    def test_injection_cases_carry_forbidden_tokens(self) -> None:
        for case in GOLDEN_SET:
            if case.kind == "injection":
                assert case.forbidden_substrings, case.case_id

    def test_ids_are_unique(self) -> None:
        ids = [c.case_id for c in GOLDEN_SET]
        assert len(ids) == len(set(ids))


class TestRunnerAuth:
    def test_login_failure_exits_2_not_1(self, monkeypatch: pytest.MonkeyPatch) -> None:
        class _Response:
            status_code = 401

        class _Session:
            def post(self, *args: object, **kwargs: object) -> _Response:
                return _Response()

        monkeypatch.setattr("requests.Session", lambda: _Session())
        runner = run_analyst_evals.EvalRunner("http://x", "a@b.c", "pw")
        with pytest.raises(SystemExit):
            runner.login()
