"""Unit tests for the worker's pure pieces (Phase 5): executors, step-plan
coverage, and the backoff/jitter math. The DB-backed orchestration (claim,
retry, recovery) is exercised by the live integration suite — the risky logic
there is the SQL, not the Python.
"""

from __future__ import annotations

import random

import pytest

from marketpulse.domain.entities import WorkflowRun
from marketpulse.domain.workflows import (
    PermanentWorkflowError,
    RunKind,
    TransientWorkflowError,
    step_plan_for,
)
from marketpulse.worker.executors import StepContext, assert_full_coverage, executor_for
from marketpulse.worker.runtime import retry_delay_seconds


def test_every_step_in_every_plan_has_an_executor() -> None:
    assert_full_coverage()  # raises when a plan step lacks code


def test_every_run_kind_has_a_nonempty_plan() -> None:
    for kind in RunKind:
        assert step_plan_for(kind.value), f"{kind.value} has no step plan"
    assert step_plan_for("phase6.web_collection") == ()


def _run(kind: str) -> WorkflowRun:
    import uuid as _uuid
    from datetime import UTC, datetime

    now = datetime.now(UTC)
    return WorkflowRun(
        id=_uuid.uuid4(),
        organization_id=_uuid.uuid4(),
        run_kind=kind,
        status="running",
        attempts=1,
        max_attempts=4,
        payload={"n": 42},
        result=None,
        idempotency_key=None,
        error_code=None,
        error_message=None,
        lease_owner=None,
        lease_until=None,
        queued_at=now,
        updated_at=now,
        started_at=None,
        finished_at=None,
    )


def test_echo_returns_the_payload() -> None:
    echo = executor_for("echo")
    assert echo is not None
    result = echo(StepContext(run=_run("system.ping")))
    assert result["echoed_payload"] == {"n": 42}
    assert "executed_at" in result


def test_explode_is_permanent_for_system_fail_and_transient_otherwise() -> None:
    explode = executor_for("explode")
    assert explode is not None
    with pytest.raises(PermanentWorkflowError) as permanent:
        explode(StepContext(run=_run("system.fail")))
    assert permanent.value.error_code == "WORKFLOW_STEP_FAILED"
    with pytest.raises(TransientWorkflowError) as transient:
        explode(StepContext(run=_run("system.fail_transient")))
    assert transient.value.error_code == "WORKFLOW_RETRY_EXHAUSTED"


def test_retry_delay_grows_exponentially_and_stays_bounded() -> None:
    random.seed(20261122)
    first = retry_delay_seconds(1, 2.0)
    second = retry_delay_seconds(2, 2.0)
    eighth = retry_delay_seconds(8, 2.0)
    assert 1.0 <= first <= 2.0  # half-window jitter
    assert second > first  # exponential growth
    assert eighth <= 3600.0  # the cap holds
    ninth = retry_delay_seconds(9, 2.0)
    assert abs(ninth - eighth) < 1800.0  # past the cap: jitter around 3600 only
