"""In-process thread mode: the worker without a Redis broker (v9.6).

WHY THIS EXISTS
===============
The v9.5 outage: Upstash's free tier enforces a 500,000-command monthly
quota, and dramatiq's idle long-poll burns ~250k commands/day — a multi-day
demo structurally exhausts the quota no matter how defensively the broker
behaves. Redis was only ever the WAKE-UP channel (ADR-0003): every durable
fact — the queue (outbox), attempts, leases, retries, backoff — already
lives in PostgreSQL, and the claim guard makes duplicate deliveries no-ops.

Thread mode drops the transport and runs the exact same rules in-process:

- a dispatcher thread performs ``dispatch_pass`` every poll interval — the
  same function the dramatiq actor runs, lease-protected, publishing to a
  thread-safe queue instead of a broker;
- consumer threads pop (run_id, organization_id) and run the very same
  ``WorkflowProcessor`` the ``process_workflow`` actor runs;
- retries keep their exponential backoff: a ``delay_seconds`` on a message
  schedules it into a delayed queue that a timer thread releases when due;
- crash recovery is unchanged — an in-flight run whose process dies leaves
  an expired lease, and the NEXT start's stale sweep re-sends it (the
  outbox rows and stale-queued runs live in PostgreSQL).

Trade-off (honest): thread mode is single-PROCESS. Scale-out still means
Redis (or a compatible broker) + ``dramatiq marketpulse.worker.app``. For a
single-box deployment — the demo, a VPS, one Render service — one process
with N threads is the whole need, with ZERO external moving parts.

Env selection (``worker/app.py``): ``MP_REDIS_URL`` set → the dramatiq
Redis path exactly as before; unset/blank → thread mode. Nothing about the
durable semantics differs between the two.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from marketpulse.application.ports.workflows import WorkflowMessageSender

logger = logging.getLogger("marketpulse.worker.threads")

#: Seconds between dispatcher passes when a pass finds no work (a pass that
#: finds work runs again immediately). 1.0 s matches the default
#: MP_OUTBOX_POLL_MILLISECONDS so both modes feel identical.
_IDLE_POLL_SECONDS = 1.0


@dataclass(frozen=True, slots=True)
class _Delivery:
    """One wake-up message: exactly the ids the Redis path would carry."""

    run_id: str
    organization_id: str
    not_before: float = 0.0  # epoch seconds; 0 = immediately due


class _DelayedQueue:
    """A thread-safe queue whose entries can carry a not-before time.

    Retry semantics must match the broker path, where ``send_with_options(
    delay=ms)`` holds the message server-side until due. Here a timer thread
    moves due entries into the live queue; consumers only ever see due work.
    """

    def __init__(self) -> None:
        self._live: queue.Queue[_Delivery] = queue.Queue()
        self._delayed: list[tuple[float, _Delivery]] = []  # (not_before, delivery)
        self._lock = threading.Lock()
        self._wakeup = threading.Event()

    def put(self, delivery: _Delivery) -> None:
        """Enqueue now or schedule for later; wake the releaser if needed."""
        with self._lock:
            if delivery.not_before <= time.time():
                self._live.put(delivery)
            else:
                self._delayed.append((delivery.not_before, delivery))
                self._delayed.sort(key=lambda pair: pair[0])
        self._wakeup.set()

    def get(self, timeout: float) -> _Delivery | None:
        """Block up to ``timeout`` for a DUE delivery; None on timeout."""
        try:
            return self._live.get(timeout=timeout)
        except queue.Empty:
            return None

    def release_due(self) -> None:
        """Move every delayed delivery whose time has come into the live queue."""
        now = time.time()
        due: list[_Delivery] = []
        with self._lock:
            while self._delayed and self._delayed[0][0] <= now:
                due.append(self._delayed.pop(0)[1])
        for delivery in due:
            self._live.put(delivery)

    def next_due_at(self) -> float | None:
        """When the earliest scheduled delivery becomes due (None = nothing)."""
        with self._lock:
            return self._delayed[0][0] if self._delayed else None

    def clear_wakeup(self) -> None:
        self._wakeup.clear()

    def wait_for_wakeup(self, timeout: float) -> bool:
        """Block until a put() or the timeout; True when a put happened."""
        return self._wakeup.wait(timeout=timeout)

    @property
    def pending(self) -> int:
        """Live + delayed count (the /ops queue-depth surface)."""
        with self._lock:
            return self._live.qsize() + len(self._delayed)


class ThreadSender(WorkflowMessageSender):
    """The broker sender port over the in-process delayed queue.

    The dramatiq ``_BrokerSender`` resolves the actor and sends
    ``{run_id, organization_id}`` — the payload is ONLY ids (ADR-0003). This
    port does the same, so ``dispatch_pass`` and ``WorkflowProcessor`` run
    unmodified and the retry backoff survives the transport swap.
    """

    def __init__(self, delayed: _DelayedQueue) -> None:
        self._queue = delayed

    def send(self, event_type: str, payload: dict[str, Any], *, delay_seconds: int = 0) -> None:
        not_before = time.time() + max(0, delay_seconds)
        self._queue.put(
            _Delivery(
                run_id=str(payload["run_id"]),
                organization_id=str(payload["organization_id"]),
                not_before=not_before,
            )
        )


@dataclass
class ThreadStats:
    """Observable counters for /ops and the log line (mirrors broker stats)."""

    delivered: int = 0
    processed: int = 0
    no_claim: int = 0
    errors: int = 0
    started_at: float = field(default_factory=time.time)

    def snapshot(self) -> dict[str, int | float]:
        return {
            "delivered": self.delivered,
            "processed": self.processed,
            "no_claim": self.no_claim,
            "errors": self.errors,
            "uptime_seconds": round(time.time() - self.started_at, 1),
            "queue_pending": 0,  # filled by the runtime (needs the queue)
        }


class ThreadWorkerRuntime:
    """Wires dispatcher + consumers + delayed releaser into one supervisor.

    ``start()`` launches the threads; ``stop()`` sets the shutdown flag and
    joins them. The threads never raise the process down: every iteration
    catches, logs ONE plain-language line per failure, and continues — the
    durable state is in PostgreSQL, so a lost in-flight attempt is recovered
    by the lease expiry + stale sweep on the next pass, exactly like a
    crashed broker worker.
    """

    def __init__(
        self,
        *,
        dispatch_pass_fn: Any,
        process_fn: Any,
        poll_seconds: float,
        consumer_count: int = 2,
        queue_depth_fn: Any = None,
    ) -> None:
        self._dispatch_pass_fn = dispatch_pass_fn  # () -> DispatchStats
        self._process_fn = process_fn  # (run_id: str, org_id: str) -> None
        self._poll_seconds = poll_seconds
        self._consumer_count = max(1, consumer_count)
        self._queue_depth_fn = queue_depth_fn
        self.delayed = _DelayedQueue()
        self.sender = ThreadSender(self.delayed)
        self.stats = ThreadStats()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._worker_id = f"threadmode:{threading.get_ident()}"

    # --- lifecycle ---------------------------------------------------------

    def start(self) -> None:
        self._threads = [
            threading.Thread(target=self._dispatcher_loop, name="mp-dispatcher", daemon=True),
            threading.Thread(target=self._releaser_loop, name="mp-releaser", daemon=True),
        ]
        for i in range(self._consumer_count):
            self._threads.append(
                threading.Thread(target=self._consumer_loop, name=f"mp-consumer-{i}", daemon=True)
            )
        for thread in self._threads:
            thread.start()
        logger.info(
            "thread mode started: dispatcher (poll %.2fs) + %d consumers, no Redis broker",
            self._poll_seconds,
            self._consumer_count,
        )

    def stop(self, timeout: float = 10.0) -> None:
        self._stop.set()
        self.delayed.clear_wakeup()
        self.delayed._wakeup.set()  # wake the releaser so it can exit
        for thread in self._threads:
            thread.join(timeout=timeout)
        final_stats = self.stats.snapshot() | {"queue_pending": self.delayed.pending}
        logger.info("thread mode stopped: %s", final_stats)

    # --- loops -------------------------------------------------------------

    def _dispatcher_loop(self) -> None:
        """The outbox dispatch pass on a timer — the actor loop, in a thread."""
        while not self._stop.is_set():
            started = time.time()
            try:
                stats = self._dispatch_pass_fn()
                if self._has_work(stats):
                    continue  # work is waiting: run the next pass immediately
            except Exception:
                logger.warning(
                    "dispatch pass failed (PostgreSQL state is untouched; the next "
                    "pass retries): %s",
                    exc_info=True,
                )
            elapsed = time.time() - started
            time.sleep(max(0.0, self._poll_seconds - elapsed))

    @staticmethod
    def _has_work(stats: Any) -> bool:
        try:
            return bool(
                getattr(stats, "dispatched", 0)
                or getattr(stats, "deferred", 0)
                or getattr(stats, "swept", 0)
                or getattr(stats, "scheduled", 0)
            )
        except Exception:
            return False

    def _releaser_loop(self) -> None:
        """Sleep until the earliest delayed retry is due, then release it."""
        while not self._stop.is_set():
            due_at = self.delayed.next_due_at()
            if due_at is None:
                # Nothing scheduled: park until a put() wakes us or we re-check.
                self.delayed.clear_wakeup()
                if self.delayed.next_due_at() is not None:
                    continue  # a put() landed between clear and wait
                self.delayed.wait_for_wakeup(timeout=1.0)
                continue
            wait = max(0.0, min(due_at - time.time(), 1.0))
            time.sleep(wait)
            if not self._stop.is_set():
                self.delayed.release_due()

    def _consumer_loop(self) -> None:
        """Pop a due delivery and run the same processor the actor runs."""
        while not self._stop.is_set():
            try:
                delivery = self.delayed.get(timeout=0.5)
            except queue.Empty:
                continue
            if delivery is None:
                continue
            self.stats.delivered += 1
            run_id = delivery.run_id
            org_id = delivery.organization_id
            try:
                # Same contract as process_workflow: exceptions are swallowed
                # by the runtime's own handling; anything that escapes is a
                # worker bug, logged loudly but never fatal to the loop.
                self._process_fn(run_id, org_id)
                self.stats.processed += 1
            except Exception:
                self.stats.errors += 1
                logger.exception(
                    "thread-mode processing failed for run %s (state is in "
                    "PostgreSQL; the stale sweep will re-drive it)",
                    run_id,
                )

    # --- observability ------------------------------------------------------

    def stats_snapshot(self) -> dict[str, int | float]:
        snapshot = self.stats.snapshot()
        snapshot["queue_pending"] = self.delayed.pending
        return snapshot
