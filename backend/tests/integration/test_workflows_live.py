"""Integration test: durable workflows against live PostgreSQL (Phase 5 gate).

Proves on a real PostgreSQL (migration 0005) the exact clauses of the Phase 5
exit gate (blueprint 20):

- API-side enqueue writes the run, its steps and the outbox publication in ONE
  transaction; a repeated Idempotency-Key returns the same run and creates
  nothing.
- The worker processes a run end to end (claim -> steps -> succeeded + result).
- Duplicate delivery changes nothing: a second process() of a finished run is a
  no-op because the claim is a conditional UPDATE.
- A cancelled queued run is never claimed.
- Transient failures retry with backoff: the attempt count climbs in
  PostgreSQL, a delayed message is scheduled, and after max_attempts the run is
  FAILED with WORKFLOW_RETRY_EXHAUSTED — inspectable, not lost.
- Worker restart during work is recoverable: a run claimed by a "crashed"
  worker becomes claimable again once its lease expires, and completes.
- Cancellation between steps: the run is re-read before each step, so a cancel
  that lands mid-run skips the remaining steps.
- The dispatcher publishes pending outbox rows (and marks ONLY the sent ones),
  defers failed publishes with backoff, and sweeps stale queued runs.
- RLS on the four new tables: default-deny except the narrowly-scoped
  dispatcher-discovery reads (queued/pending ids); full access tenant-scoped.

    MP_DATABASE_URL=... MP_DATABASE_DIRECT_URL=... \
        uv run pytest -m integration tests/integration/test_workflows_live.py
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text

from marketpulse.application.services.audit import AuditService
from marketpulse.application.services.provisioning import TenantProvisioningService
from marketpulse.application.services.workflows import WorkflowService
from marketpulse.core.clock import SystemClock
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.tenancy import Role
from marketpulse.infrastructure.db.audit import SqlAlchemyAuditWriter
from marketpulse.infrastructure.db.repositories import (
    SqlAlchemyMembershipRepository,
    SqlAlchemyOrganizationRepository,
    SqlAlchemyUserRepository,
)
from marketpulse.infrastructure.db.session import DatabaseSessionManager, set_tenant_context
from marketpulse.infrastructure.db.workflow_repositories import (
    SqlAlchemyOutboxRepository,
    SqlAlchemyWorkerLeaseStore,
    SqlAlchemyWorkflowRunRepository,
)
from marketpulse.worker.dispatcher import dispatch_pass
from marketpulse.worker.runtime import WorkflowProcessor
from tests.fakes import RecordingSender

pytestmark = pytest.mark.integration


def _make_service(app_mgr: DatabaseSessionManager, ctx: TenantContext, *, max_attempts: int = 4):
    """A real WorkflowService on the app role inside one tenant tx."""
    session = app_mgr.session_factory()
    tx = session.begin()
    set_tenant_context(session, ctx)
    service = WorkflowService(
        runs=SqlAlchemyWorkflowRunRepository(session),
        outbox=SqlAlchemyOutboxRepository(session),
        audit=AuditService(SqlAlchemyAuditWriter(session)),
        clock=SystemClock(),
        max_attempts=max_attempts,
        leases=SqlAlchemyWorkerLeaseStore(session),
    )
    _open_txs.append((session, tx))
    return service, session, tx


#: Service sessions register here so the autouse fixture below can force-close
#: any transaction a FAILED test left open — an uncommitted tx holds row locks
#: that would deadlock every later test and the fixture teardown.
_open_txs: list[tuple[object, object]] = []


@pytest.fixture(autouse=True)
def _close_leaked_service_sessions():
    yield
    for session, tx in _open_txs:
        try:
            if tx.is_active:
                tx.rollback()
        except Exception:  # noqa: S110 - teardown is deliberately best-effort
            pass
        session.close()
    _open_txs.clear()


def _in_tenant(app_mgr: DatabaseSessionManager, ctx: TenantContext, fn):
    session = app_mgr.session_factory()
    try:
        with session.begin():
            set_tenant_context(session, ctx)
            return fn(session)
    finally:
        session.close()


def _get_run(mgr, ctx, run_id):
    return _in_tenant(
        mgr,
        ctx,
        lambda s: SqlAlchemyWorkflowRunRepository(s).get(run_id, ctx.organization_id),
    )


def _get_steps(mgr, ctx, run_id):
    return _in_tenant(
        mgr,
        ctx,
        lambda s: SqlAlchemyWorkflowRunRepository(s).get_steps(run_id, ctx.organization_id),
    )


def _claim_run(mgr, ctx, run_id, worker):
    return _in_tenant(
        mgr,
        ctx,
        lambda s: SqlAlchemyWorkflowRunRepository(s).claim(
            run_id, ctx.organization_id, worker=worker, lease_seconds=120
        ),
    )


def _cancel_run(mgr, ctx, run_id):
    return _in_tenant(
        mgr,
        ctx,
        lambda s: SqlAlchemyWorkflowRunRepository(s).cancel(run_id, ctx.organization_id),
    )


def _list_failed_runs(mgr, ctx):
    return _in_tenant(
        mgr,
        ctx,
        lambda s: SqlAlchemyWorkflowRunRepository(s).list_failed(ctx.organization_id),
    )


def _pending_outbox(mgr, ctx):
    return _in_tenant(
        mgr,
        ctx,
        lambda s: SqlAlchemyOutboxRepository(s).list_pending(ctx.organization_id, limit=10),
    )


def _processor(app_mgr: DatabaseSessionManager, sender: RecordingSender, worker: str):
    session = app_mgr.session_factory()

    class _Processor:
        def __enter__(self):
            return WorkflowProcessor(
                session,
                sender=sender,
                worker=worker,
                lease_seconds=120,
                max_backoff_base_seconds=2.0,
            )

        def __exit__(self, *exc):
            session.close()
            return False

    return _Processor()


@pytest.fixture
def tenant(migrated_schema: str):
    """One provisioned tenant; the direct (owner) DSN for setup/teardown."""
    direct = migrated_schema
    priv_mgr = DatabaseSessionManager.from_dsn(direct)
    suffix = uuid.uuid4().hex[:8]
    slug = f"p5-wf-{suffix}"
    email = f"wf-{suffix}@p5.test"
    session = priv_mgr.session_factory()
    try:
        with session.begin():
            provisioning = TenantProvisioningService(
                SqlAlchemyOrganizationRepository(session),
                SqlAlchemyUserRepository(session),
                SqlAlchemyMembershipRepository(session),
                AuditService(SqlAlchemyAuditWriter(session)),
                SystemClock(),
            )
            org = provisioning.create_organization(
                slug=slug,
                display_name="Phase5 WF",
                default_market="US",
                timezone="UTC",
                base_currency="USD",
            )
            user = provisioning.create_user(email=email, password="pw-p5")
            provisioning.add_membership(organization_id=org.id, user_id=user.id, role=Role.OWNER)
    finally:
        session.close()
    yield TenantContext(organization_id=org.id, user_id=user.id), priv_mgr
    session = priv_mgr.session_factory()
    try:
        with session.begin():
            session.execute(text("DELETE FROM organizations WHERE slug = :s"), {"s": slug})
            session.execute(text("DELETE FROM users WHERE email = :e"), {"e": email})
    finally:
        session.close()
    priv_mgr.dispose()


def _app_manager(app_role_dsn: str) -> DatabaseSessionManager:
    return DatabaseSessionManager.from_dsn(app_role_dsn)


def test_enqueue_writes_run_steps_and_outbox_in_one_tx(tenant, app_role_dsn: str) -> None:
    ctx, _ = tenant
    mgr = _app_manager(app_role_dsn)
    service, session, tx = _make_service(mgr, ctx)
    try:
        result = service.enqueue(
            ctx, run_kind="system.ping", payload={"hi": 1}, idempotency_key="k1"
        )
        assert result.duplicate is False
        # All three kinds of rows exist before any worker ever ran.
        rows = session.execute(
            text(
                "SELECT (SELECT count(*) FROM workflow_runs WHERE id = cast(:id AS uuid)),"
                "       (SELECT count(*) FROM workflow_steps WHERE run_id = cast(:id AS uuid)),"
                "       (SELECT count(*) FROM outbox_events"
                "          WHERE payload->>'run_id' = cast(:id AS text)"
                "             AND status = 'pending')"
            ),
            {"id": str(result.run.id)},
        ).one()
        assert tuple(rows) == (1, 2, 1)
        tx.commit()
    finally:
        session.close()
    mgr.dispose()


def test_repeated_idempotency_key_creates_nothing(tenant, app_role_dsn: str) -> None:
    ctx, _ = tenant
    mgr = _app_manager(app_role_dsn)
    service, session, tx = _make_service(mgr, ctx)
    try:
        first = service.enqueue(ctx, run_kind="system.ping", payload=None, idempotency_key="same")
        second = service.enqueue(ctx, run_kind="system.ping", payload=None, idempotency_key="same")
        assert second.duplicate is True and second.run.id == first.run.id
        count = session.execute(
            text("SELECT count(*) FROM workflow_runs WHERE organization_id = cast(:o AS uuid)"),
            {"o": str(ctx.organization_id)},
        ).scalar()
        assert count == 1
        tx.commit()
    finally:
        session.close()
    mgr.dispose()


def test_worker_processes_ping_end_to_end_and_duplicates_are_noops(
    tenant, app_role_dsn: str
) -> None:
    ctx, _ = tenant
    mgr = _app_manager(app_role_dsn)
    service, session, tx = _make_service(mgr, ctx)
    enqueued = service.enqueue(ctx, run_kind="system.ping", payload={"n": 7}, idempotency_key="e2e")
    tx.commit()
    session.close()
    sender = RecordingSender()
    run_id = enqueued.run.id
    with _processor(mgr, sender, "worker-a") as processor:
        processor.process(run_id, ctx.organization_id)
        state = _get_run(mgr, ctx, run_id)
        assert state is not None and state.status == "succeeded" and state.attempts == 1
        steps = _get_steps(mgr, ctx, run_id)
        assert [s.status for s in steps] == ["succeeded", "succeeded"]
        # Duplicate delivery: the claim returns None, NOTHING changes.
        processor.process(run_id, ctx.organization_id)
        after = _get_run(mgr, ctx, run_id)
        assert after is not None and after.status == "succeeded" and after.attempts == 1
    mgr.dispose()


def test_cancelled_queued_run_is_never_claimed(tenant, app_role_dsn: str) -> None:
    ctx, _ = tenant
    mgr = _app_manager(app_role_dsn)
    service, session, tx = _make_service(mgr, ctx)
    enqueued = service.enqueue(ctx, run_kind="system.ping", payload=None, idempotency_key="c1")
    cancelled = service.cancel(ctx, enqueued.run.id)
    assert cancelled is not None and cancelled.status == "cancelled"
    tx.commit()
    session.close()
    with _processor(mgr, RecordingSender(), "worker-a") as processor:
        processor.process(enqueued.run.id, ctx.organization_id)
    final = _get_run(mgr, ctx, enqueued.run.id)
    assert final is not None and final.status == "cancelled"
    steps = _get_steps(mgr, ctx, enqueued.run.id)
    assert all(s.status == "pending" for s in steps)  # never started
    mgr.dispose()


def test_transient_failure_retries_then_fails_inspectably(tenant, app_role_dsn: str) -> None:
    ctx, _ = tenant
    mgr = _app_manager(app_role_dsn)
    service, session, tx = _make_service(mgr, ctx, max_attempts=2)
    enqueued = service.enqueue(
        ctx, run_kind="system.fail_transient", payload=None, idempotency_key="t1"
    )
    tx.commit()
    session.close()
    sender = RecordingSender()
    run_id = enqueued.run.id
    # Attempt 1: claims, fails, schedules a delayed retry message.
    with _processor(mgr, sender, "worker-a") as processor:
        processor.process(run_id, ctx.organization_id)
    assert len(sender.sent) == 1
    event_type, payload, delay = sender.sent[0]
    assert event_type == "workflow.process" and delay > 0
    assert payload["run_id"] == str(run_id)
    mid = _get_run(mgr, ctx, run_id)
    assert mid is not None and mid.status == "queued" and mid.attempts == 1
    # Attempt 2: the retry budget is spent; the run FAILS, inspectably.
    with _processor(mgr, sender, "worker-b") as processor:
        processor.process(run_id, ctx.organization_id)
    final = _get_run(mgr, ctx, run_id)
    assert final is not None and final.status == "failed"
    assert final.attempts == 2 and final.error_code == "WORKFLOW_RETRY_EXHAUSTED"
    steps = _get_steps(mgr, ctx, run_id)
    assert [s.status for s in steps] == ["failed"]  # the plan is one explode step
    failed = _list_failed_runs(mgr, ctx)
    assert any(r.id == run_id for r in failed)  # /admin/failed-jobs finds it
    mgr.dispose()


def test_permanent_failure_never_retries(tenant, app_role_dsn: str) -> None:
    ctx, _ = tenant
    mgr = _app_manager(app_role_dsn)
    service, session, tx = _make_service(mgr, ctx, max_attempts=4)
    enqueued = service.enqueue(ctx, run_kind="system.fail", payload=None, idempotency_key="p1")
    tx.commit()
    session.close()
    sender = RecordingSender()
    with _processor(mgr, sender, "worker-a") as processor:
        processor.process(enqueued.run.id, ctx.organization_id)
    final = _get_run(mgr, ctx, enqueued.run.id)
    assert final is not None and final.status == "failed"
    assert final.attempts == 1 and final.error_code == "WORKFLOW_STEP_FAILED"
    assert sender.sent == []  # no retry message for a permanent error (18.2)
    mgr.dispose()


def test_worker_restart_during_work_is_recoverable(tenant, app_role_dsn: str) -> None:
    ctx, _ = tenant
    mgr = _app_manager(app_role_dsn)
    service, session, tx = _make_service(mgr, ctx)
    enqueued = service.enqueue(ctx, run_kind="system.ping", payload=None, idempotency_key="r1")
    tx.commit()
    session.close()
    run_id = enqueued.run.id
    # A worker claims the run, then "crashes" without finishing.
    _claim_run(mgr, ctx, run_id, "crashed-worker")

    def _backdate(s):
        s.execute(
            text(
                "UPDATE workflow_runs SET lease_until = now() - interval '1 second' "
                "WHERE id = cast(:id AS uuid)"
            ),
            {"id": str(run_id)},
        )

    _in_tenant(mgr, ctx, _backdate)
    # The redelivered message (or the sweep) finds an EXPIRED lease: recoverable.
    with _processor(mgr, RecordingSender(), "worker-b") as processor:
        processor.process(run_id, ctx.organization_id)
    final = _get_run(mgr, ctx, run_id)
    assert final is not None and final.status == "succeeded" and final.attempts == 2
    mgr.dispose()


def test_cancel_during_run_skips_remaining_steps(tenant, app_role_dsn: str, monkeypatch) -> None:
    ctx, _ = tenant
    mgr = _app_manager(app_role_dsn)
    service, session, tx = _make_service(mgr, ctx)
    enqueued = service.enqueue(ctx, run_kind="system.ping", payload=None, idempotency_key="cd1")
    tx.commit()
    session.close()
    run_id = enqueued.run.id

    # A concurrent canceller: the FIRST echo step cancels the run (from another
    # session) while the worker is between steps — exactly the 9.1 boundary.
    original_calls = {"n": 0}

    def _cancelling_echo(context):
        original_calls["n"] += 1
        _cancel_run(mgr, ctx, run_id)
        return {"echoed_payload": context.run.payload, "executed_at": "t"}

    import marketpulse.worker.runtime as runtime_module

    monkeypatch.setattr(runtime_module, "executor_for", lambda name: _cancelling_echo)
    with _processor(mgr, RecordingSender(), "worker-a") as processor:
        processor.process(run_id, ctx.organization_id)
    final = _get_run(mgr, ctx, run_id)
    assert final is not None and final.status == "cancelled" and final.finished_at is not None
    steps = _get_steps(mgr, ctx, run_id)
    assert [s.status for s in steps] == ["succeeded", "skipped"]
    mgr.dispose()


def test_dispatcher_publishes_and_marks_only_the_sent(tenant, app_role_dsn: str) -> None:
    ctx, _ = tenant
    mgr = _app_manager(app_role_dsn)
    service, session, tx = _make_service(mgr, ctx)
    a = service.enqueue(ctx, run_kind="system.ping", payload=None, idempotency_key="d1")
    b = service.enqueue(ctx, run_kind="system.ping", payload=None, idempotency_key="d2")
    tx.commit()
    session.close()
    sender = RecordingSender()
    stats = dispatch_pass(
        mgr.session_factory,
        sender=sender,
        owner="worker-a",
        lease_seconds=60,
        batch_size=50,
        stale_after_seconds=600,
    )
    assert stats.lease_held is True and stats.dispatched == 2
    assert {payload["run_id"] for _, payload, _ in sender.sent} == {str(a.run.id), str(b.run.id)}
    pending = _pending_outbox(mgr, ctx)
    assert pending == []  # both marked dispatched
    # A second dispatcher instance cannot act while the lease is fresh.
    stats2 = dispatch_pass(
        mgr.session_factory,
        sender=RecordingSender(),
        owner="worker-b",
        lease_seconds=60,
        batch_size=50,
        stale_after_seconds=600,
    )
    assert stats2.lease_held is False
    mgr.dispose()


def test_dispatcher_defers_publish_failures_with_backoff(tenant, app_role_dsn: str) -> None:
    ctx, _ = tenant
    mgr = _app_manager(app_role_dsn)
    service, session, tx = _make_service(mgr, ctx)
    service.enqueue(ctx, run_kind="system.ping", payload=None, idempotency_key="df1")
    tx.commit()
    session.close()
    stats = dispatch_pass(
        mgr.session_factory,
        sender=RecordingSender(fail_times=1),
        owner="worker-a",
        lease_seconds=60,
        batch_size=50,
        stale_after_seconds=600,
    )
    assert stats.dispatched == 0 and stats.deferred == 1 and stats.failed == 0
    # The deferred row is pending AGAIN (backoff), so list_pending hides it until
    # available_at passes — inspect the row directly instead.
    row = _in_tenant(
        mgr,
        ctx,
        lambda s: s.execute(
            text("SELECT status, dispatch_attempts, available_at, last_error FROM outbox_events")
        ).one(),
    )
    assert row.status == "pending" and row.dispatch_attempts == 1
    assert row.available_at is not None and row.last_error is not None
    mgr.dispose()


def test_dispatcher_sweeps_stale_queued_runs(tenant, app_role_dsn: str) -> None:
    ctx, _ = tenant
    mgr = _app_manager(app_role_dsn)
    service, session, tx = _make_service(mgr, ctx)
    enqueued = service.enqueue(ctx, run_kind="system.ping", payload=None, idempotency_key="sw1")
    tx.commit()
    session.close()
    run_id = enqueued.run.id

    # The outbox row was dispatched but the message was lost: the run sits
    # queued and untouched. Backdate it past the sweep threshold.
    def _backdate(s):
        s.execute(
            text(
                "UPDATE workflow_runs SET updated_at = now() - interval '1 hour' "
                "WHERE id = cast(:id AS uuid)"
            ),
            {"id": str(run_id)},
        )

    _in_tenant(mgr, ctx, _backdate)
    sender = RecordingSender()
    stats = dispatch_pass(
        mgr.session_factory,
        sender=sender,
        owner="worker-a",
        lease_seconds=60,
        batch_size=50,
        stale_after_seconds=600,
    )
    assert stats.swept == 1
    assert any(p["run_id"] == str(run_id) for _, p, _ in sender.sent)
    mgr.dispose()


def test_rls_on_workflow_tables(tenant, app_role_dsn: str, migrated_schema: str) -> None:
    ctx, priv_mgr = tenant
    mgr = _app_manager(app_role_dsn)
    service, session, tx = _make_service(mgr, ctx)
    enqueued = service.enqueue(
        ctx, run_kind="system.ping", payload={"secret": "x"}, idempotency_key="rls1"
    )
    tx.commit()
    session.close()
    run_id = enqueued.run.id
    # Without a tenant GUC: queued rows are discoverable (dispatcher policy),
    # but nothing else is.
    session = mgr.session_factory()
    try:
        with session.begin():
            queued_ids = session.execute(text("SELECT id FROM workflow_runs")).scalars().all()
            assert str(run_id) in [str(i) for i in queued_ids]
    finally:
        session.close()
    # Mark it running in-tenant; now it is INVISIBLE without a GUC (default-deny).
    _claim_run(mgr, ctx, run_id, "w")
    session = mgr.session_factory()
    try:
        with session.begin():
            ids = session.execute(text("SELECT id FROM workflow_runs")).scalars().all()
            assert str(run_id) not in [str(i) for i in ids]
    finally:
        session.close()

    # With the tenant GUC: full access to the org's own rows, all statuses.
    def _own(s):
        rows = s.execute(
            text("SELECT id, payload FROM workflow_runs WHERE id = cast(:id AS uuid)"),
            {"id": str(run_id)},
        ).first()
        return rows

    own = _in_tenant(mgr, ctx, _own)
    assert own is not None and own.payload["secret"] == "x"
    # The lease table is GLOBAL (no RLS): readable without a tenant GUC.
    session = mgr.session_factory()
    try:
        with session.begin():
            leases = SqlAlchemyWorkerLeaseStore(session)
            # A UNIQUE name: earlier dispatcher tests may still hold the real
            # "outbox_dispatcher" lease (global table, persists across tests).
            probe = f"probe-{uuid.uuid4().hex[:8]}"
            assert leases.acquire(probe, owner="t", lease_seconds=30) is True
            assert any(row["name"] == probe for row in leases.list())
    finally:
        session.close()
    priv_mgr.dispose()
    mgr.dispose()
