"""Worker entrypoint tests (Phase 5 + v9.6 thread mode): wiring and fail-closed
startup.

v9.6: ``MP_REDIS_URL`` is OPTIONAL. Set → the dramatiq Redis path (actors
registered at import, broker construction, resilient consumer). Unset →
THREAD MODE: no broker at all, the ThreadWorkerRuntime is wired with the same
dispatch_pass/process functions. PostgreSQL stays mandatory in both modes —
it is the durable state (ADR-0003).

These tests run in an EMPTY working directory on purpose: ``worker.app``
constructs ``Settings()`` from the process environment, and on a developer's
machine the real ``backend/.env`` sets watched URLs. An empty cwd makes the
startup paths deterministic on every machine, with or without a real .env.
"""

from __future__ import annotations

import importlib
import sys

import pytest

from marketpulse.config import get_settings


@pytest.fixture(autouse=True)
def _fresh_settings(tmp_path: object, monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    get_settings.cache_clear()
    sys.modules.pop("marketpulse.worker.app", None)
    monkeypatch.chdir(tmp_path)  # no .env here, whatever this machine carries
    yield
    get_settings.cache_clear()
    sys.modules.pop("marketpulse.worker.app", None)


def _configure(monkeypatch: pytest.MonkeyPatch, *, database: bool = True) -> None:
    monkeypatch.setenv("MP_REDIS_URL", "redis://127.0.0.1:6379/0")
    monkeypatch.setenv("MP_REDIS_WAIT", "0")  # tests import against a not-running Redis
    if database:
        monkeypatch.setenv("MP_DATABASE_URL", "postgresql://app:pw@localhost:5432/db")


def test_worker_registers_the_phase5_actors(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure(monkeypatch)
    module = importlib.import_module("marketpulse.worker.app")
    assert module.process_workflow.actor_name == "process_workflow"
    assert module.process_workflow.queue_name == "workflows"
    assert module.process_workflow.options["max_retries"] == 0  # retries are DB-driven
    assert module.dispatch_outbox.actor_name == "dispatch_outbox"
    assert module.dispatch_outbox.queue_name == "outbox"


def test_worker_thread_mode_when_redis_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    # v9.6: no Redis configured -> thread mode, not a refusal. The runtime is
    # wired with the SAME dispatch/process functions the actors use.
    _configure(monkeypatch)
    monkeypatch.setenv("MP_REDIS_URL", "")
    module = importlib.import_module("marketpulse.worker.app")
    assert module.MP_THREAD_MODE is True
    assert hasattr(module, "_thread_runtime")
    assert hasattr(module, "main")  # v9.6.1: one entrypoint for both modes
    assert not hasattr(module, "process_workflow"), "no actors without a broker"


def test_worker_falls_back_to_thread_mode_when_redis_quota_dead(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # v9.6.1 live incident: Redis CONFIGURED (Upstash free tier) but over its
    # monthly command quota (Usage 500002 > Limit 500000) - the broker path
    # would sit idle and every workflow feature (trends, customer voice,
    # competitor discovery, AI analyst tools) would silently do nothing. The
    # PING raises the quota ResponseError, the wait returns False and the
    # worker flips to thread mode: no crash, no idle broker, the product
    # keeps running against PostgreSQL.
    #
    # NOTE: the module runs _wait_for_redis AT IMPORT, so patching the module
    # attribute is useless (setattr imports the module first). Patch what the
    # wait calls: redis.Redis.from_url.
    import redis

    class _QuotaDeadClient:
        def ping(self) -> None:
            raise redis.exceptions.ResponseError(
                "max requests limit exceeded. Limit: 500000, Usage: 500002. "
                "See https://upstash.com/docs/redis/troubleshooting/max_requests_limit"
            )

        def close(self) -> None:
            return None

    monkeypatch.setattr(
        "redis.Redis.from_url",
        classmethod(lambda cls, url, **kwargs: _QuotaDeadClient()),
    )
    _configure(monkeypatch)
    monkeypatch.setenv("MP_REDIS_WAIT", "1")  # the default: the wait runs
    module = importlib.import_module("marketpulse.worker.app")
    assert module.MP_THREAD_MODE is True
    assert hasattr(module, "_thread_runtime")
    assert not hasattr(module, "process_workflow"), "quota-dead Redis means no broker"


def test_worker_falls_back_to_thread_mode_when_redis_unreachable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Same verdict for a Redis that never answers the bounded wait: the pre-
    # v9.6.1 behavior raised RuntimeError and crashed the worker window. The
    # sleeps are stubbed so the 30 attempts complete instantly.
    class _UnreachableClient:
        def ping(self) -> None:
            raise ConnectionError("connection refused (fake)")

        def close(self) -> None:
            return None

    monkeypatch.setattr("time.sleep", lambda seconds: None)
    monkeypatch.setattr(
        "redis.Redis.from_url",
        classmethod(lambda cls, url, **kwargs: _UnreachableClient()),
    )
    _configure(monkeypatch)
    monkeypatch.setenv("MP_REDIS_WAIT", "1")
    module = importlib.import_module("marketpulse.worker.app")
    assert module.MP_THREAD_MODE is True


def test_worker_stays_on_broker_when_redis_healthy(monkeypatch: pytest.MonkeyPatch) -> None:
    # A healthy Redis keeps the broker path (actors registered, no runtime).
    class _HealthyClient:
        def ping(self) -> bool:
            return True

        def close(self) -> None:
            return None

    monkeypatch.setattr(
        "redis.Redis.from_url",
        classmethod(lambda cls, url, **kwargs: _HealthyClient()),
    )
    _configure(monkeypatch)
    monkeypatch.setenv("MP_REDIS_WAIT", "1")
    module = importlib.import_module("marketpulse.worker.app")
    assert module.MP_THREAD_MODE is False
    assert hasattr(module, "process_workflow"), "healthy Redis means the broker path"


def test_worker_refuses_to_start_without_postgres(monkeypatch: pytest.MonkeyPatch) -> None:
    # PostgreSQL is canonical (ADR-0003): a worker without it has no state.
    _configure(monkeypatch, database=False)
    monkeypatch.setenv("MP_DATABASE_URL", "")
    with pytest.raises(RuntimeError, match="MP_DATABASE_URL"):
        importlib.import_module("marketpulse.worker.app")
