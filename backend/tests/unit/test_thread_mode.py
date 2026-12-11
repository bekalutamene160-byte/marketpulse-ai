"""Thread-mode tests (v9.6): the delayed queue, the sender, and the runtime
loops that replace the Redis broker when MP_REDIS_URL is unset.

The contract mirrors the broker path exactly (worker/app.py):
- ThreadSender.send(delay_seconds=N) must NOT deliver before N seconds;
- the releaser thread moves due deliveries into the live queue;
- consumers run the process function and survive an exception (state lives
  in PostgreSQL; the stale sweep re-drives failures);
- stop() joins every thread within the timeout.

Time-boxed: every test finishes in well under 5 s.
"""

from __future__ import annotations

import time

from marketpulse.worker.thread_mode import (
    ThreadSender,
    ThreadStats,
    ThreadWorkerRuntime,
    _DelayedQueue,
    _Delivery,
)


def test_immediate_delivery_is_due_now() -> None:
    q = _DelayedQueue()
    q.put(_Delivery(run_id="r1", organization_id="o1"))
    got = q.get(timeout=0.5)
    assert got is not None and got.run_id == "r1"


def test_delayed_delivery_blocks_until_due() -> None:
    q = _DelayedQueue()
    q.put(_Delivery(run_id="r1", organization_id="o1", not_before=time.time() + 60))
    # Not due: the live queue stays empty...
    assert q.get(timeout=0.2) is None
    # ...and pending counts it.
    assert q.pending == 1
    # Forcing time forward (the releaser loop does this on the wall clock)
    # makes it deliverable.
    q._delayed[0] = (time.time() - 1, q._delayed[0][1])
    q.release_due()
    got = q.get(timeout=0.5)
    assert got is not None and got.run_id == "r1"


def test_sender_applies_delay_seconds() -> None:
    q = _DelayedQueue()
    sender = ThreadSender(q)
    sender.send("workflow.enqueue", {"run_id": "r1", "organization_id": "o1"})
    sender.send(
        "workflow.process",
        {"run_id": "r2", "organization_id": "o1"},
        delay_seconds=30,
    )
    first = q.get(timeout=0.5)
    assert first is not None and first.run_id == "r1"
    assert q.get(timeout=0.2) is None  # r2 is still scheduled, not live
    assert q.pending == 1


def test_runtime_delivers_and_processes() -> None:
    processed: list[tuple[str, str]] = []
    dispatched: list[int] = []

    def fake_dispatch_pass() -> object:
        dispatched.append(1)
        # Enqueue one delivery like the outbox would.
        if len(dispatched) == 1:
            runtime.sender.send("workflow.enqueue", {"run_id": "r1", "organization_id": "o1"})
        return None

    def fake_process(run_id: str, org_id: str) -> None:
        processed.append((run_id, org_id))

    runtime = ThreadWorkerRuntime(
        dispatch_pass_fn=fake_dispatch_pass,
        process_fn=fake_process,
        poll_seconds=0.05,
        consumer_count=1,
    )
    runtime.start()
    deadline = time.time() + 5
    while not processed and time.time() < deadline:
        time.sleep(0.02)
    runtime.stop(timeout=5)
    assert processed == [("r1", "o1")]
    # The dispatcher may legitimately re-publish while the first message is
    # still in flight (the claim guard makes duplicates no-ops, by design),
    # so assert >= the delivered message, not an exact count.
    assert runtime.stats.delivered >= 1
    assert runtime.stats.processed == 1
    assert runtime.stats.errors == 0


def test_consumer_survives_exceptions() -> None:
    """A raising process_fn must not kill the consumer loop (the stale sweep
    re-drives the run; the worker keeps serving others)."""

    ticks: list[int] = []

    def fake_dispatch_pass() -> object:
        ticks.append(1)
        # Keep feeding deliveries so the consumer gets work after the crash.
        runtime.sender.send("workflow.enqueue", {"run_id": "bad", "organization_id": "o1"})
        return None

    def fake_process(run_id: str, org_id: str) -> None:
        raise RuntimeError("boom")

    runtime = ThreadWorkerRuntime(
        dispatch_pass_fn=fake_dispatch_pass,
        process_fn=fake_process,
        poll_seconds=0.02,
        consumer_count=1,
    )
    runtime.start()
    # Wait until several deliveries were attempted after the first error.
    deadline = time.time() + 5
    while (runtime.stats.errors < 3 or runtime.stats.delivered < 3) and time.time() < deadline:
        time.sleep(0.02)
    runtime.stop(timeout=5)
    assert runtime.stats.errors >= 3
    assert runtime.stats.delivered >= 3  # the loop kept accepting work
    assert len(ticks) >= 3


def test_dispatcher_survives_dispatch_failure() -> None:
    """A raising dispatch_pass must not kill the dispatcher thread."""
    ticks: list[int] = []

    def flaky_dispatch_pass() -> object:
        ticks.append(1)
        raise RuntimeError("db blip")

    runtime = ThreadWorkerRuntime(
        dispatch_pass_fn=flaky_dispatch_pass,
        process_fn=lambda run_id, org_id: None,
        poll_seconds=0.02,
        consumer_count=1,
    )
    runtime.start()
    deadline = time.time() + 3
    while len(ticks) < 3 and time.time() < deadline:
        time.sleep(0.02)
    runtime.stop(timeout=5)
    assert len(ticks) >= 3, "dispatcher died instead of retrying"


def test_retry_backoff_survives_transport() -> None:
    """The retry path (runtime._handle_transient) calls send(delay_seconds=N);
    in thread mode that must schedule, not deliver, exactly like the broker."""
    q = _DelayedQueue()
    sender = ThreadSender(q)
    # A retry with the smallest backoff the runtime computes (base >= 1s).
    sender.send(
        "workflow.process",
        {"run_id": "r1", "organization_id": "o1"},
        delay_seconds=1,
    )
    assert q.get(timeout=0.2) is None  # not live for the first second
    time.sleep(1.1)
    q.release_due()
    got = q.get(timeout=0.5)
    assert got is not None and got.run_id == "r1"


def test_stats_snapshot_shape() -> None:
    stats = ThreadStats()
    snapshot = stats.snapshot()
    assert set(snapshot) == {
        "delivered",
        "processed",
        "no_claim",
        "errors",
        "uptime_seconds",
        "queue_pending",
    }


def test_stop_is_idempotent_and_fast() -> None:
    runtime = ThreadWorkerRuntime(
        dispatch_pass_fn=lambda: None,
        process_fn=lambda run_id, org_id: None,
        poll_seconds=0.5,
        consumer_count=2,
    )
    runtime.start()
    started = time.time()
    runtime.stop(timeout=5)
    runtime.stop(timeout=5)  # second stop must not hang
    assert time.time() - started < 5
    # All threads exited.
    for thread in runtime._threads:
        assert not thread.is_alive()
