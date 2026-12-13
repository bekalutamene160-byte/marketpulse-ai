"""Dramatiq worker entrypoint (a separate OS process from the API, ADR-001/0003).

Run from the backend folder (PowerShell, local development):

    uv run dramatiq marketpulse.worker.app --processes 1 --threads 4

Two actors:

- ``process_workflow`` — one broker delivery per attempt of a durable workflow
  run. All state lives in PostgreSQL (ADR-0003); ``worker.runtime`` owns the
  claim/idempotency/retry/lease rules that make the Phase 5 exit gate true.
- ``dispatch_outbox`` — the self-rescheduling outbox dispatcher (ADR-0004). It
  re-schedules itself every ``MP_OUTBOX_POLL_MILLISECONDS``; the global
  ``outbox_dispatcher`` lease makes exactly one pass act across processes.

The worker needs BOTH URLs configured: PostgreSQL is the system of record it
reads and writes (``MP_DATABASE_URL``, pooled, application role) and Redis is
the job transport it cannot start without (``MP_REDIS_URL``).
"""

from __future__ import annotations

import logging
import multiprocessing
import os
import socket
import threading
import time
import uuid
from pathlib import Path
from typing import Any

import dramatiq

from marketpulse.application.ports.workflows import WorkflowMessageSender
from marketpulse.config import get_settings
from marketpulse.infrastructure.db.session import DatabaseSessionManager
from marketpulse.infrastructure.queue.redis_options import with_worker_connection_options
from marketpulse.infrastructure.queue.resilient_broker import ResilientRedisBroker, is_quota_error
from marketpulse.infrastructure.storage.local_evidence import LocalEvidenceStorage
from marketpulse.worker.dispatcher import dispatch_pass
from marketpulse.worker.executors import ExecutorEnv, assert_full_coverage
from marketpulse.worker.runtime import WorkflowProcessor

logger = logging.getLogger("marketpulse.worker")

_settings = get_settings()
if _settings.database_dsn is None:
    raise RuntimeError(
        "MP_DATABASE_URL is not set: the worker reads and writes the durable "
        "workflow state in PostgreSQL (ADR-0003). See docs/DEPLOYMENT.md."
    )

# v9.6: MP_REDIS_URL is OPTIONAL. Set → the dramatiq Redis path below (scaled,
# multi-process). Unset/blank → thread mode (worker/thread_mode.py): the same
# dispatch_pass + WorkflowProcessor + retry backoff run in-process against
# PostgreSQL with zero external brokers — the fix for the Upstash free-tier
# 500k-command quota exhausting itself on idle polling. Durable semantics
# (outbox, claim guard, leases, stale sweeps) are identical in both modes.
# v9.6.1: a CONFIGURED but unusable Redis (quota exhausted, unreachable after
# the bounded wait) ALSO falls back to thread mode instead of sitting on a
# dead broker — the "trends / customer voice / competitors / AI agent do
# nothing" live incident (Usage 500002 > Limit 500000).
MP_THREAD_MODE = _settings.redis_dsn is None

if MP_THREAD_MODE:
    logger.info(
        "MP_REDIS_URL is not set - starting in THREAD MODE: no broker, the "
        "dispatcher and consumers run in this process against PostgreSQL "
        "(outbox, claims, leases and retries are all database-driven)."
    )


# v8.2: wait for Redis BEFORE constructing the broker. The owner's outage log
# showed the worker crash-looping with "Error 11001 ... getaddrinfo failed" and
# "pop from empty list": RedisBroker's constructor and consumer threads die at
# startup when DNS/TCP fails. A bounded wait with plain-language logs turns that
# into "worker waiting for Redis, attempt 3/30" and a clean start once the
# network heals - no human restart, no crash loop.
# v9.6.1: the verdict flips the worker into THREAD MODE when Redis is
# quota-dead or unreachable (no crash, no idle broker, no dead features).
def _wait_for_redis(url: str, *, attempts: int = 30, delay_seconds: float = 2.0) -> bool:
    """Wait for an authenticated Redis PING; False when Redis is unusable.

    v9.6.1 returns a verdict instead of returning silently: the caller uses it
    to decide between the broker path and the THREAD MODE fallback. False means
    the quota is exhausted (Upstash free tier) or Redis never answered the
    bounded wait - in both cases a broker would sit idle while workflow runs
    pile up, which is exactly the "trends / customer voice / competitors / AI
    agent do nothing" outage the owner hit with Usage: 500002 > Limit: 500000.
    """
    from urllib.parse import urlparse

    import redis

    parsed = urlparse(url)
    host = parsed.hostname or "localhost"
    port = parsed.port or 6379
    for attempt in range(1, attempts + 1):
        client = redis.Redis.from_url(
            url,
            socket_connect_timeout=5,
            socket_timeout=10,
            health_check_interval=30,
            socket_keepalive=True,
        )
        try:
            client.ping()
            logger.info(
                "Redis authenticated PING succeeded at %s:%s (attempt %d/%d).",
                host,
                port,
                attempt,
                attempts,
            )
            return True
        except Exception as exc:  # DNS, TLS, authentication and socket errors
            if is_quota_error(exc):
                # v9.5: the Upstash free tier's monthly command quota is
                # exhausted - PINGs cannot succeed until the quota resets, so
                # 30 rapid retries are pure noise. Say it once, plainly, and
                # let the caller decide (thread mode keeps the product alive).
                logger.warning(
                    "Redis command quota is exhausted at %s:%s (managed free "
                    "tier, e.g. Upstash): %s. The broker cannot poll until "
                    "the quota resets - the worker will run in THREAD MODE "
                    "instead so workflows keep flowing against PostgreSQL.",
                    host,
                    port,
                    str(exc).strip()[:200],
                )
                return False
            logger.warning(
                "Waiting for Redis at %s:%s - PING attempt %d/%d failed: %s. "
                "The worker will retry; check the internet connection and MP_REDIS_URL.",
                host,
                port,
                attempt,
                attempts,
                type(exc).__name__,
            )
            if attempt < attempts:
                time.sleep(delay_seconds)
        finally:
            client.close()
    logger.warning(
        "Redis at %s:%s did not pass an authenticated PING after %d attempts "
        "(%.0f s). The worker will run in THREAD MODE instead of failing: "
        "durable semantics are identical, and restarting with a healthy "
        "MP_REDIS_URL restores the broker path.",
        host,
        port,
        attempts,
        attempts * delay_seconds,
    )
    return False


# The wait is env-gated (MP_REDIS_WAIT=0) so unit tests can import this
# module against a not-running local Redis without a 60 s stall; production
# and the start_demo path always wait. Thread mode skips it entirely (no
# broker to wait for). v9.6.1: a False verdict (quota exhausted or never
# answered) flips this process into thread mode — the workflow engine keeps
# running against PostgreSQL while the broker would have been dead weight.
if not MP_THREAD_MODE and os.environ.get("MP_REDIS_WAIT", "1") != "0":
    redis_dsn = _settings.redis_dsn
    if redis_dsn is None:  # pragma: no cover - MP_THREAD_MODE covers this
        raise RuntimeError("MP_REDIS_URL disappeared between checks.")
    if not _wait_for_redis(redis_dsn):
        MP_THREAD_MODE = True

# v9.5: ResilientRedisBroker instead of stock RedisBroker. The owner's
# Upstash outage log showed 45 CRITICAL crash-restart cycles after the free
# tier's 500k command quota ran out — a ResponseError dramatiq does not map
# to its graceful restart path. The resilient consumer treats quota errors
# like an empty poll with exponential backoff (3 s -> 60 s cap), logs ONE
# plain-language warning per backoff step, and recovers by itself when the
# quota resets. See infrastructure/queue/resilient_broker.py.
# v9.6: only constructed when MP_REDIS_URL is set; thread mode has no broker.
if not MP_THREAD_MODE:
    redis_dsn = _settings.redis_dsn
    if redis_dsn is None:  # pragma: no cover - MP_THREAD_MODE covers this
        raise RuntimeError("MP_REDIS_URL disappeared between checks.")
    broker = ResilientRedisBroker(url=with_worker_connection_options(redis_dsn))  # type: ignore[no-untyped-call]
    dramatiq.set_broker(broker)

# A step plan without an executor is a configuration bug: fail fast, not mid-run.
assert_full_coverage()

_db_manager = DatabaseSessionManager.from_settings(_settings)
if _db_manager is None:  # unrepresentable: the MP_DATABASE_URL check above raises first
    raise RuntimeError("MP_DATABASE_URL is not set (see docs/DEPLOYMENT.md).")
_database: DatabaseSessionManager = _db_manager

_worker_id = f"{socket.gethostname()}:{os.getpid()}"


def _build_evidence_storage(settings: Any) -> Any:
    """S3-compatible evidence storage when configured; local filesystem otherwise.

    Same selection rule as the API (main.py): a configured bucket wins. The
    worker and the API MUST agree, or evidence written by collection would be
    unreadable by the import path — both read the same Settings source.
    """
    if settings.evidence_s3_bucket:
        from marketpulse.infrastructure.storage.s3_evidence import S3EvidenceStorage

        return S3EvidenceStorage(
            bucket=settings.evidence_s3_bucket,
            access_key_id=settings.evidence_s3_access_key_id or "",
            secret_access_key=settings.evidence_s3_secret_access_key or "",
            region=settings.evidence_s3_region,
            endpoint_url=settings.evidence_s3_endpoint_url,
            prefix=settings.evidence_s3_prefix,
            timeout_seconds=settings.evidence_s3_timeout_seconds,
        )
    return LocalEvidenceStorage(Path(settings.evidence_dir))


_evidence_storage = _build_evidence_storage(_settings)

# I/O-capable executors (Phase 6 web collection) get the process-wide env ONCE:
# the same PostgreSQL manager, the bounded settings, and the evidence store the
# API would use (7.8: raw bytes live OUTSIDE the database).
_executor_env = ExecutorEnv(
    session_factory=_database.session_factory,
    settings=_settings,
    storage=_build_evidence_storage(_settings),
)


# The sender port is filled in below by the mode branch (broker or thread).
# Declared up front with the port type so the shared functions above and the
# mode wiring below agree for mypy.
_sender: WorkflowMessageSender


def _process_one(run_id: str, organization_id: str) -> None:
    """One delivery of one workflow attempt (idempotent: the claim guards it).

    Shared by the dramatiq actor and thread mode — the SAME rules in both
    transports, one function to test.
    """
    session = _database.session_factory()
    try:
        WorkflowProcessor(
            session,
            sender=_sender,
            worker=_worker_id,
            lease_seconds=int(_settings.job_lease_seconds),
            max_backoff_base_seconds=_settings.job_backoff_base_seconds,
            executor_env=_executor_env,
        ).process(uuid.UUID(run_id), uuid.UUID(organization_id))
    finally:
        session.close()


class _BrokerSender:
    """The ``WorkflowMessageSender`` port over this process's broker.

    Phase 5 routes every message to the ``process_workflow`` actor: outbox
    events (``workflow.enqueue``), retry messages and lost-message sweeps all
    carry the same {run_id, organization_id} payload — the run row is the
    state. The actor is resolved through the broker so module import order
    between this class and the actor definitions never matters.
    """

    def send(self, event_type: str, payload: dict[str, Any], *, delay_seconds: int = 0) -> None:
        actor = dramatiq.get_broker().get_actor("process_workflow")
        kwargs = {"run_id": payload["run_id"], "organization_id": payload["organization_id"]}
        if delay_seconds > 0:
            # dramatiq 2.x: send_with_options takes the ACTOR kwargs explicitly
            # via kwargs=... — bare keyword arguments land in message OPTIONS
            # instead, so the actor received no run_id/organization_id and the
            # delayed retry deliveries all died with TypeError (caught by the
            # e2e walkthrough as dead-lettered empty-kwargs messages).
            actor.send_with_options(delay=int(delay_seconds * 1000), kwargs=kwargs)
        else:
            actor.send(**kwargs)


def _run_dispatch_pass() -> Any:
    """One outbox dispatch pass (shared by the actor loop and thread mode)."""
    return dispatch_pass(
        _database.session_factory,
        sender=_sender,
        owner=_worker_id,
        lease_seconds=int(_settings.job_lease_seconds),
        batch_size=_settings.outbox_batch_size,
        stale_after_seconds=int(_settings.job_lease_seconds) * 2,
        default_max_attempts=_settings.job_max_attempts,
    )


if not MP_THREAD_MODE:

    @dramatiq.actor(
        queue_name="workflows",
        max_retries=0,  # retries are DB-driven with backoff (worker.runtime), not broker-driven
        time_limit=_settings.job_time_limit_seconds * 1000,
    )
    def process_workflow(run_id: str, organization_id: str) -> None:
        """One delivery of one workflow attempt (idempotent: the claim guards it)."""
        _process_one(run_id, organization_id)

    @dramatiq.actor(queue_name="outbox", max_retries=0)
    def dispatch_outbox() -> None:
        """One dispatch pass, then schedule the next one — a self-sustaining loop."""
        _run_dispatch_pass()
        _schedule_next_dispatch()

    def _schedule_next_dispatch() -> None:
        dispatch_outbox.send_with_options(delay=_settings.outbox_poll_milliseconds)

    @dramatiq.actor(queue_name="outbox", max_retries=0)
    def prune_evidence() -> None:
        """v8.2 (§7.8): prune evidence payload blobs per MP_EVIDENCE_RETENTION_DAYS.

        A no-op when the setting is 0 (keep forever — the historical default). The
        audit journal is never pruned; see LocalEvidenceStorage.prune_older_than.
        The S3 adapter does not delete objects from the worker: object stores own
        lifecycle through bucket rules (the adapter documents this), so the loop
        only logs the honest state instead of pretending to prune.
        Re-schedules itself every 24 h like dispatch_outbox does per poll interval.
        """
        days = _settings.evidence_retention_days
        if days > 0:
            if isinstance(_evidence_storage, LocalEvidenceStorage):
                removed = _evidence_storage.prune_older_than(days)
                logger.info(
                    "evidence retention: removed %d payload blobs older than %d days.",
                    removed,
                    days,
                )
            else:
                logger.info(
                    "evidence retention: %d-day policy is enforced by the S3 bucket "
                    "lifecycle rule (worker pruning applies to local storage only).",
                    days,
                )
        prune_evidence.send_with_options(delay=24 * 60 * 60 * 1000)

    # Kick the dispatcher loop ONCE, in the MAIN process only: spawned worker
    # subprocesses import this module too, and every import that kicked would start
    # another parallel loop (harmless thanks to the lease, but pointless noise).
    if multiprocessing.current_process().name == "MainProcess":
        try:
            prune_evidence.send_with_options(delay=60_000)  # first pass one minute after boot
        except Exception:  # pragma: no cover - broker unreachable at boot is fatal anyway
            logger.warning("evidence retention loop could not be scheduled at boot.")
        try:
            _schedule_next_dispatch()
        except Exception:  # pragma: no cover - broker unreachable at boot is fatal anyway
            logger.warning("could not kick the outbox dispatcher at startup", exc_info=True)

    # v10.0.1: the broker branch MUST fill the sender port in — thread mode does
    # (below), and the declaration at module top is annotation-only. Without
    # this assignment the first dispatch_outbox pass crashed with
    # NameError: _sender, and because the actor carries max_retries=0 the
    # self-rescheduling loop died after ONE pass: every workflow.enqueue
    # outbox event stayed pending forever (dispatch_attempts=0) and no
    # workflow run was ever processed. The e2e walkthrough caught it; the
    # gate had simply never run on this codebase before.
    _sender = _BrokerSender()

    def main() -> None:  # pragma: no cover - exercised by the entrypoint below
        """Broker mode under `python -m marketpulse.worker.app`: hand off to dramatiq.

        v9.6.1: `python -m marketpulse.worker.app` is the ONE entrypoint for
        both modes (start_demo no longer guesses between two commands). In
        broker mode it re-execs the dramatiq CLI in this interpreter; in
        thread mode the runtime below runs in-process.
        """
        import sys

        from dramatiq.cli import main as dramatiq_main

        logger.info("broker mode - handing off to the dramatiq CLI")
        sys.argv = [
            "dramatiq",
            "marketpulse.worker.app",
            "--processes",
            "1",
            "--threads",
            "4",
        ]
        dramatiq_main()  # type: ignore[no-untyped-call]

else:
    # ---- THREAD MODE (v9.6): no broker, same rules ------------------------
    from marketpulse.worker.thread_mode import ThreadWorkerRuntime

    _thread_runtime = ThreadWorkerRuntime(
        dispatch_pass_fn=_run_dispatch_pass,
        process_fn=_process_one,
        poll_seconds=max(0.1, _settings.outbox_poll_milliseconds / 1000.0),
        consumer_count=max(1, int(os.environ.get("MP_THREAD_CONSUMERS", "2"))),
    )
    # The sender points at the in-process delayed queue; retries keep the
    # exact backoff the broker path schedules server-side.
    _sender = _thread_runtime.sender

    def _thread_prune_loop() -> None:
        """The 24h evidence-prune pass as a plain timer thread (thread mode)."""
        while True:
            time.sleep(24 * 60 * 60)
            days = _settings.evidence_retention_days
            if days > 0 and isinstance(_evidence_storage, LocalEvidenceStorage):
                removed = _evidence_storage.prune_older_than(days)
                logger.info(
                    "evidence retention: removed %d payload blobs older than %d days.",
                    removed,
                    days,
                )

    def _thread_main() -> None:  # pragma: no cover - exercised by main() below
        """Thread mode: run the runtime in-process until SIGINT/SIGTERM."""
        import signal

        _thread_runtime.start()
        threading.Thread(target=_thread_prune_loop, name="mp-prune", daemon=True).start()
        stop_event = threading.Event()

        def _stop(signum: int, frame: Any) -> None:
            stop_event.set()

        signal.signal(signal.SIGINT, _stop)
        signal.signal(signal.SIGTERM, _stop)
        logger.info("thread-mode worker ready - Ctrl+C to stop")
        while not stop_event.is_set():
            time.sleep(0.5)
        _thread_runtime.stop()
        logger.info("thread-mode worker stopped cleanly")

    _THREAD_MAIN = _thread_main

    def get_thread_runtime() -> ThreadWorkerRuntime:
        """Public handle for embedding the worker in another process.

        v10: the API lifespan (MP_WORKER_INPROCESS=true, Render free tier)
        starts/stops this runtime inside the web service. Only defined in
        thread mode; config validation refuses worker_inprocess together with
        MP_REDIS_URL, so a broker-mode process can never reach this call.
        """
        return _thread_runtime

    def main() -> None:
        """Thread mode entry: run the in-process runtime until Ctrl+C."""
        _thread_main()


if __name__ == "__main__":
    # v9.6.1: one entrypoint for both modes. Each branch defines its own
    # main() above (thread mode runs the runtime in-process; broker mode
    # hands off to the dramatiq CLI), so the call is the same either way.
    main()  # noqa: F821 — defined in exactly one branch above
