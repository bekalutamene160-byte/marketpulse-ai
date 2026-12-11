"""Workflow vocabulary (Phase 5, blueprint 9.1 + 20 Phase 5).

The durable machinery has its own closed vocabulary here in the domain layer so
the API service, the worker runtime and the repositories all speak the same
language without reaching across layers. Run KINDS are a closed enum: Phase 5
ships the machinery plus three honest demonstration kinds the exit gate needs
(enqueue -> process, failure inspection, retry/backoff); Phase 6 adds the first
real collection kinds (blueprint 9.2 pipeline). A kind without an executor
never reaches a worker: the service rejects it at enqueue time.
"""

from __future__ import annotations

from enum import StrEnum


class WorkflowRunStatus(StrEnum):
    """Lifecycle of ``workflow_runs.status`` (closed set, service-validated)."""

    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class WorkflowStepStatus(StrEnum):
    """Lifecycle of ``workflow_steps.status`` (closed set, worker-validated)."""

    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"  # cancelled before the step started
    CANCELLED = "cancelled"


class OutboxStatus(StrEnum):
    """Lifecycle of ``outbox_events.status`` (closed set, dispatcher-validated)."""

    PENDING = "pending"
    DISPATCHED = "dispatched"
    FAILED = "failed"


class RunKind(StrEnum):
    """What a workflow run does. Closed until each phase adds its real kinds."""

    #: Echo payload back through one step — proves enqueue -> dispatch -> process.
    SYSTEM_PING = "system.ping"
    #: Always fails with a PERMANENT error: no retry, failed + inspectable.
    SYSTEM_FAIL = "system.fail"
    #: Always fails with a TRANSIENT error: retries with backoff until
    #: max_attempts, then failed with WORKFLOW_RETRY_EXHAUSTED.
    SYSTEM_FAIL_TRANSIENT = "system.fail_transient"
    #: One bounded website collection attempt (Phase 6, blueprint 8.5/9.2):
    #: fetch pages (robots-aware, SSRF-checked, rate-limited), normalize, and
    #: persist through the CENTRAL import path. Failures carry stage-coded
    #: stable codes (WEB_POLICY_*/WEB_FETCH_*/WEB_PARSE_*/WEB_SOURCE_*).
    WEB_COLLECT = "web.collect"
    #: Deliver pending alert emails (Phase 9, blueprint 12.5): the outbox row
    #: exists; the provider attempt is recorded per FR-084. Queued != sent.
    EMAIL_DELIVER = "email.deliver"
    #: Reconcile ONE product through an authorized API (Phase 14, §8.8): a
    #: verified webhook names the product, this run RE-FETCHES it through the
    #: read-only connector and lands it via the central import path — the
    #: webhook payload is never the canonical product state (§15.6).
    API_RECONCILE = "api.reconcile"
    #: One bounded full-catalogue fetch through an authorized API (Phase 14):
    #: the initial import and the periodic/scheduled reconciliation sweep.
    API_SYNC = "api.sync"


#: Permanent vs transient failures (blueprint 18.2 retry classification):
#: permanent errors finalize the run as failed immediately; transient errors
#: are retried with exponential backoff + jitter until max_attempts.
PERMANENT_RUN_KINDS: frozenset[str] = frozenset({RunKind.SYSTEM_FAIL.value})
TRANSIENT_RUN_KINDS: frozenset[str] = frozenset({RunKind.SYSTEM_FAIL_TRANSIENT.value})

#: The step plan per run kind: pure DATA in the domain layer, so steps exist as
#: rows from the moment a run is enqueued (inspectable before the worker ever
#: touches it) and the service can validate an enqueue against a real plan. The
#: WORKER maps each step name to its executor function; coverage of every plan
#: is asserted at import time (a misconfigured worker fails fast, not mid-run).
_STEP_PLANS: dict[str, tuple[str, ...]] = {
    # Two echo steps ON PURPOSE: the exit gate must prove ordered multi-step
    # execution and the between-steps cancellation boundary (blueprint 9.1),
    # which a single-step plan could never exercise.
    RunKind.SYSTEM_PING.value: ("echo", "echo"),
    RunKind.SYSTEM_FAIL.value: ("explode",),
    RunKind.SYSTEM_FAIL_TRANSIENT.value: ("explode",),
    # One step by design: page payloads cannot ride the run row (16 KB bound),
    # so the pipeline stages are recorded as collection-run error
    # classifications and stage-coded step errors, not as separate steps.
    RunKind.WEB_COLLECT.value: ("web_collect",),
    # One step by design: the delivery row IS the outbox record; the step
    # resolves recipients, attempts the send, and records the outcome.
    RunKind.EMAIL_DELIVER.value: ("email_deliver",),
    # One step by design (mirrors web_collect): fetch-verify-persist for the
    # named product happens inside one bounded step; stage details live on the
    # collection-run rows, not as separate workflow steps.
    RunKind.API_RECONCILE.value: ("api_reconcile",),
    RunKind.API_SYNC.value: ("api_sync",),
}


def step_plan_for(run_kind: str) -> tuple[str, ...]:
    """The ordered step names for a run kind, or empty for an unknown kind."""
    return _STEP_PLANS.get(run_kind, ())


class PermanentWorkflowError(Exception):
    """A step failure that must NOT be retried (blueprint 18.2).

    Raised for validation/permission/unsupported-input failures. The worker
    finalizes the run as ``failed`` with the given code and message — the run is
    inspectable and replayable only after the cause is fixed. The error code is
    REQUIRED: every producer states its own stable code (blueprint 18.1).
    """

    def __init__(self, message: str, *, error_code: str) -> None:
        super().__init__(message)
        self.message = message
        self.error_code = error_code


class TransientWorkflowError(Exception):
    """A step failure worth retrying (network, throttling, cold start).

    Retried with exponential backoff + jitter until ``job_max_attempts``; when
    attempts are exhausted the run fails with ``WORKFLOW_RETRY_EXHAUSTED``
    unless the producer states a more specific code.
    """

    def __init__(self, message: str, *, error_code: str = "WORKFLOW_RETRY_EXHAUSTED") -> None:
        super().__init__(message)
        self.message = message
        self.error_code = error_code
