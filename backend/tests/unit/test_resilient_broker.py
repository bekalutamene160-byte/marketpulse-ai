"""ResilientRedisBroker tests (v9.5): quota errors must not crash-loop.

The owner's live outage (2026-12-03): Upstash's free tier exhausted its
500k-command monthly quota; every dramatiq consumer fetch then raised
``ResponseError: max requests limit exceeded`` which dramatiq does NOT map to
its graceful restart path — 45 CRITICAL "Consumer encountered an unexpected
error" cycles, one every 3 seconds, each burning more commands.

Pinned contracts:
- quota-shaped ResponseErrors are classified correctly (Upstash + generic);
- non-quota ResponseErrors are NOT classified (real errors stay loud);
- the backoff curve doubles from 3 s and caps at 60 s;
- the resilient consumer returns None (dramatiq's own idle signal) on a
  quota error, sleeps the backoff, and clears its state on recovery;
- the worker entrypoint builds the resilient broker class.
"""

from __future__ import annotations

import importlib
import sys
from typing import Any

import pytest
import redis

from marketpulse.config import get_settings
from marketpulse.infrastructure.queue.resilient_broker import (
    ResilientRedisBroker,
    _ResilientConsumer,
    is_quota_error,
    quota_backoff_seconds,
)

_UPSTASH = "max requests limit exceeded. Limit: 500000, Usage: 500002. See https://upstash.com/docs"
_GENERIC_QUOTA = "Request limit exceeded for this subscription"
_NON_QUOTA = "WRONGTYPE Operation against a key holding the wrong kind of value"


def test_upstash_quota_message_is_classified() -> None:
    assert is_quota_error(redis.exceptions.ResponseError(_UPSTASH)) is True


def test_generic_quota_phrasings_are_classified() -> None:
    for message in ("quota exceeded", "monthly quota exceeded", "max number of requests reached"):
        assert is_quota_error(redis.exceptions.ResponseError(message)) is True


def test_non_quota_response_errors_stay_loud() -> None:
    # A real server-side error must never be swallowed as "quota".
    assert is_quota_error(redis.exceptions.ResponseError(_NON_QUOTA)) is False


def test_connection_errors_are_not_quota_errors() -> None:
    assert is_quota_error(redis.exceptions.ConnectionError("connection reset")) is False


def test_backoff_doubles_then_caps_at_60s() -> None:
    assert quota_backoff_seconds(1) == 3.0
    assert quota_backoff_seconds(2) == 6.0
    assert quota_backoff_seconds(3) == 12.0
    assert quota_backoff_seconds(4) == 24.0
    assert quota_backoff_seconds(5) == 48.0
    assert quota_backoff_seconds(6) == 60.0  # capped (96 would exceed)
    assert quota_backoff_seconds(600) == 60.0


def _make_consumer() -> _ResilientConsumer:
    """A _ResilientConsumer without the broker-bound parent init.

    The wrapper under test only touches _mp_quota_hits/_mp_last_logged_step,
    so __new__ plus those two attributes is a faithful instance.
    """
    consumer = _ResilientConsumer.__new__(_ResilientConsumer)
    consumer._mp_quota_hits = 0
    consumer._mp_last_logged_step = 0
    return consumer


def test_quota_error_returns_none_and_backs_off(monkeypatch: pytest.MonkeyPatch) -> None:
    from dramatiq.brokers.redis import _RedisConsumer as _Stock

    sleeps: list[float] = []
    monkeypatch.setattr(
        "marketpulse.infrastructure.queue.resilient_broker.time.sleep",
        lambda s: sleeps.append(s),
    )

    def _raise(self: Any) -> Any:
        raise redis.exceptions.ResponseError(_UPSTASH)

    monkeypatch.setattr(_Stock, "__next__", _raise)
    consumer = _make_consumer()
    assert consumer.__next__() is None  # dramatiq's own "queue empty this poll"
    assert consumer._mp_quota_hits == 1
    assert sleeps == [3.0]


def test_quota_error_sleeps_exponential_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    from dramatiq.brokers.redis import _RedisConsumer as _Stock

    sleeps: list[float] = []
    monkeypatch.setattr(
        "marketpulse.infrastructure.queue.resilient_broker.time.sleep",
        lambda s: sleeps.append(s),
    )

    def _raise(self: Any) -> Any:
        raise redis.exceptions.ResponseError(_UPSTASH)

    monkeypatch.setattr(_Stock, "__next__", _raise)
    consumer = _make_consumer()
    for _ in range(5):
        assert consumer.__next__() is None
    assert sleeps == [3.0, 6.0, 12.0, 24.0, 48.0]


def test_non_quota_response_error_propagates(monkeypatch: pytest.MonkeyPatch) -> None:
    from dramatiq.brokers.redis import _RedisConsumer as _Stock

    monkeypatch.setattr(
        "marketpulse.infrastructure.queue.resilient_broker.time.sleep",
        lambda s: pytest.fail("non-quota errors must not be swallowed"),
    )

    def _raise(self: Any) -> Any:
        raise redis.exceptions.ResponseError(_NON_QUOTA)

    monkeypatch.setattr(_Stock, "__next__", _raise)
    consumer = _make_consumer()
    with pytest.raises(redis.exceptions.ResponseError, match="WRONGTYPE"):
        consumer.__next__()


def test_recovery_clears_the_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    from dramatiq.brokers.redis import _RedisConsumer as _Stock

    sleeps: list[float] = []
    monkeypatch.setattr(
        "marketpulse.infrastructure.queue.resilient_broker.time.sleep",
        lambda s: sleeps.append(s),
    )
    calls = {"n": 0}

    def _flaky(self: Any) -> Any:
        calls["n"] += 1
        if calls["n"] in (1, 2):  # two quota hits, then healthy, then quota again
            raise redis.exceptions.ResponseError(_UPSTASH)
        if calls["n"] == 4:
            raise redis.exceptions.ResponseError(_UPSTASH)
        return "message" if calls["n"] == 3 else None

    monkeypatch.setattr(_Stock, "__next__", _flaky)
    consumer = _make_consumer()
    assert consumer.__next__() is None  # quota 1 -> sleep 3
    assert consumer.__next__() is None  # quota 2 -> sleep 6
    assert consumer.__next__() == "message"  # recovered: state cleared
    assert consumer._mp_quota_hits == 0
    assert consumer.__next__() is None  # a NEW outage restarts from the floor
    assert sleeps == [3.0, 6.0, 3.0]


def test_worker_entrypoint_uses_the_resilient_broker(monkeypatch: pytest.MonkeyPatch) -> None:
    """The wiring test: marketpulse.worker.app must build ResilientRedisBroker."""
    get_settings.cache_clear()
    sys.modules.pop("marketpulse.worker.app", None)
    monkeypatch.chdir(__import__("tempfile").mkdtemp())
    monkeypatch.setenv("MP_REDIS_URL", "redis://127.0.0.1:6379/0")
    monkeypatch.setenv("MP_REDIS_WAIT", "0")
    monkeypatch.setenv("MP_DATABASE_URL", "postgresql://app:pw@localhost:5432/db")
    try:
        module = importlib.import_module("marketpulse.worker.app")
        assert isinstance(module.broker, ResilientRedisBroker)
        assert module.broker.consumer_class is _ResilientConsumer
    finally:
        get_settings.cache_clear()
        sys.modules.pop("marketpulse.worker.app", None)
