"""Unit tests for the workflow use cases (Phase 5, blueprint 9.1 + 14.2).

In-memory doubles, same discipline as the import tests: what ``enqueue`` must
guarantee is that the run AND its outbox publication are decisions made together
(the caller's transaction commits both or neither), that an Idempotency-Key
never duplicates a run, and that cancel only touches non-terminal runs.
"""

from __future__ import annotations

import uuid

import pytest

from marketpulse.application.services.audit import AuditService
from marketpulse.application.services.workflows import (
    MAX_PAYLOAD_JSON_CHARS,
    WorkflowService,
)
from marketpulse.core.errors import AppError
from marketpulse.core.tenancy import TenantContext
from tests.fakes import (
    FakeClock,
    FakeLeaseStore,
    FakeOutboxRepository,
    FakeWorkflowRunRepository,
    RecordingAuditWriter,
)

ORG = uuid.uuid4()
OWNER_ID = uuid.uuid4()
CTX = TenantContext(organization_id=ORG, user_id=OWNER_ID)


ORG = uuid.uuid4()
OWNER_ID = uuid.uuid4()
CTX = TenantContext(organization_id=ORG, user_id=OWNER_ID)


def _fixed():
    from datetime import UTC, datetime

    return datetime(2026, 11, 22, 12, 0, 0, tzinfo=UTC)


def _service(
    max_attempts: int = 4,
) -> tuple[WorkflowService, FakeWorkflowRunRepository, FakeOutboxRepository, RecordingAuditWriter]:
    runs = FakeWorkflowRunRepository()
    outbox = FakeOutboxRepository()
    audit_writer = RecordingAuditWriter()
    service = WorkflowService(
        runs=runs,
        outbox=outbox,
        audit=AuditService(audit_writer),
        clock=FakeClock(_fixed()),
        max_attempts=max_attempts,
        leases=FakeLeaseStore(),
    )
    return service, runs, outbox, audit_writer


def test_enqueue_writes_run_steps_and_outbox_event_together() -> None:
    service, runs, outbox, audit_writer = _service()
    result = service.enqueue(
        CTX, run_kind="system.ping", payload={"hello": "world"}, idempotency_key="key-1"
    )
    assert result.duplicate is False
    assert result.run.status == "queued"
    assert result.run.max_attempts == 4
    stored = runs.get(result.run.id, ORG)
    assert stored is not None and stored.run_kind == "system.ping"
    steps = runs.get_steps(result.run.id, ORG)
    assert [s.step_name for s in steps] == ["echo", "echo"]  # ordered, inspectable
    assert all(s.status == "pending" for s in steps)
    # The outbox event rides in the SAME transaction (ADR-0004): exactly one,
    # carrying ONLY ids — the broker is transport, not state (ADR-0003).
    pending = outbox.list_pending(ORG, limit=10)
    assert len(pending) == 1
    assert pending[0].event_type == "workflow.enqueue"
    assert pending[0].payload == {"run_id": str(result.run.id), "organization_id": str(ORG)}
    assert [a["action"].value for a in audit_writer.events] == ["workflow.enqueued"]


def test_repeated_idempotency_key_returns_the_existing_run() -> None:
    service, runs, outbox, audit_writer = _service()
    first = service.enqueue(CTX, run_kind="system.ping", payload=None, idempotency_key="same")
    second = service.enqueue(
        CTX, run_kind="system.ping", payload={"ignored": True}, idempotency_key="same"
    )
    assert second.duplicate is True and second.run.id == first.run.id
    assert len(runs.runs) == 1  # no duplicate run
    assert len(outbox.events) == 1  # no duplicate publication
    assert [a["action"].value for a in audit_writer.events] == [
        "workflow.enqueued",
        "workflow.duplicate_skipped",
    ]


def test_unknown_run_kind_is_rejected_before_any_write() -> None:
    service, runs, outbox, _ = _service()
    with pytest.raises(AppError) as err:
        service.enqueue(CTX, run_kind="phase6.web_collection", payload=None, idempotency_key="k")
    assert err.value.status_code == 422
    assert runs.runs == {} and outbox.events == []


def test_oversized_or_non_object_payload_is_rejected() -> None:
    service, runs, outbox, _ = _service()
    big = {"blob": "x" * (MAX_PAYLOAD_JSON_CHARS + 1)}
    with pytest.raises(AppError) as err:
        service.enqueue(CTX, run_kind="system.ping", payload=big, idempotency_key="k")
    assert err.value.status_code == 422
    with pytest.raises(AppError):
        service.enqueue(
            CTX, run_kind="system.ping", payload=["not", "an", "object"], idempotency_key="k2"
        )
    with pytest.raises(AppError):
        service.enqueue(
            CTX, run_kind="system.ping", payload={"bad": object()}, idempotency_key="k3"
        )
    assert runs.runs == {} and outbox.events == []


def test_blank_idempotency_key_is_rejected() -> None:
    service, _, _, _ = _service()
    with pytest.raises(AppError) as err:
        service.enqueue(CTX, run_kind="system.ping", payload=None, idempotency_key="")
    assert err.value.status_code == 422


def test_cancel_moves_queued_to_cancelled_but_not_terminal_runs() -> None:
    service, runs, _, _ = _service()
    queued = service.enqueue(CTX, run_kind="system.ping", payload=None, idempotency_key="q")
    cancelled = service.cancel(CTX, queued.run.id)
    assert cancelled is not None and cancelled.status == "cancelled"
    # A terminal run cannot be cancelled again (the API turns None into 409).
    assert service.cancel(CTX, queued.run.id) is None


def test_list_validates_the_status_filter() -> None:
    service, _, _, _ = _service()
    with pytest.raises(AppError):
        service.list_runs(CTX, status="not-a-status")
    service.enqueue(CTX, run_kind="system.ping", payload=None, idempotency_key="l1")
    assert len(service.list_runs(CTX)) == 1
    assert service.list_runs(CTX, status="failed") == []


def test_worker_health_reports_lease_and_counts() -> None:
    service, runs, _, _ = _service()
    service.enqueue(CTX, run_kind="system.ping", payload=None, idempotency_key="h")
    health = service.worker_health(CTX)
    assert health["runs_by_status"] == {"queued": 1}
    assert health["leases"] == []
