"""Per-domain pacing and failure backoff (Phase 6, blueprint 8.5 + 9.4).

The limiter is driven by an injected clock, so pacing is proven without
sleeping; the sleep recordings show exactly WHEN a request would have been
sent. The backoff function is pure schedule math (9.4: a broken source is
backed off, never hammered, never forgotten).
"""

from __future__ import annotations

import pytest

from marketpulse.infrastructure.connectors.domain_rate_limiter import (
    DomainRateLimiter,
    registrable_host,
)


class FakeClock:
    """Manual monotonic clock: tests advance time explicitly."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class RecordingSleep:
    """Captures the pauses the limiter would take."""

    def __init__(self, clock: FakeClock) -> None:
        self.clock = clock
        self.paused: list[float] = []

    def __call__(self, seconds: float) -> None:
        self.paused.append(seconds)
        self.clock.now += seconds  # sleeping advances the fake clock


class TestDomainRateLimiter:
    def test_first_request_is_immediate(self) -> None:
        clock = FakeClock()
        sleep = RecordingSleep(clock)
        limiter = DomainRateLimiter(interval_seconds=2.0, monotonic=clock, sleep=sleep)
        limiter.wait_turn("https://example.com/products")
        assert sleep.paused == []

    def test_second_request_waits_the_interval(self) -> None:
        clock = FakeClock()
        sleep = RecordingSleep(clock)
        limiter = DomainRateLimiter(interval_seconds=2.0, monotonic=clock, sleep=sleep)
        limiter.wait_turn("https://example.com/a")
        limiter.wait_turn("https://example.com/b")
        assert sleep.paused == [pytest.approx(2.0)]

    def test_domains_are_paced_independently(self) -> None:
        clock = FakeClock()
        sleep = RecordingSleep(clock)
        limiter = DomainRateLimiter(interval_seconds=5.0, monotonic=clock, sleep=sleep)
        limiter.wait_turn("https://a.example.com/x")
        limiter.wait_turn("https://b.example.com/x")
        assert sleep.paused == []  # different registrable hosts, no pause

    def test_www_and_apex_are_the_same_host(self) -> None:
        clock = FakeClock()
        sleep = RecordingSleep(clock)
        limiter = DomainRateLimiter(interval_seconds=3.0, monotonic=clock, sleep=sleep)
        limiter.wait_turn("https://www.example.com/x")
        limiter.wait_turn("https://example.com/y")
        assert len(sleep.paused) == 1  # same site after www-stripping

    def test_negative_interval_refused(self) -> None:
        clock = FakeClock()
        with pytest.raises(ValueError):
            DomainRateLimiter(interval_seconds=-1.0, monotonic=clock, sleep=lambda s: None)

    def test_registrable_host_normalization(self) -> None:
        assert registrable_host("https://WWW.Example.com/a") == "example.com"
        assert registrable_host("http://example.com:8080/a") == "example.com"
        assert registrable_host("not a url") == ""


class TestFailureBackoff:
    def test_first_failure_costs_one_cadence(self) -> None:
        from marketpulse.domain.web_collection import failure_backoff_seconds

        assert failure_backoff_seconds(3600.0, 0) == 3600.0

    def test_streak_doubles(self) -> None:
        from marketpulse.domain.web_collection import failure_backoff_seconds

        assert failure_backoff_seconds(3600.0, 1) == 7200.0
        assert failure_backoff_seconds(3600.0, 3) == 3600.0 * 8

    def test_caps_at_a_week(self) -> None:
        from marketpulse.domain.web_collection import failure_backoff_seconds

        # 10_000 * 2^6 = 640_000 exceeds the cap -> exactly one week
        assert failure_backoff_seconds(10_000.0, 20) == 604_800.0
        assert failure_backoff_seconds(3600.0, 20) == 3600.0 * 64

    def test_cadence_must_be_positive(self) -> None:
        from marketpulse.domain.web_collection import failure_backoff_seconds

        with pytest.raises(ValueError):
            failure_backoff_seconds(0, 0)
