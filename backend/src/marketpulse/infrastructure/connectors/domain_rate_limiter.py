"""Per-domain request pacing (Phase 6, blueprint 8.5 + 9.4).

One polite crawler rule: never send two requests to the same site closer
together than the configured interval, no matter how fast the pages parse.
The limiter is keyed by REGISTRABLE HOST (www stripped, scheme/port ignored —
the site's load does not care where our URL pointed), injectable-clock so
tests run without sleeping, and used by the collection service BETWEEN page
fetches (never inside the fetcher, which stays a pure one-shot client).

Backoff after failures is the SOURCE's ``sync_failure_streak`` (blueprint 9.4
"backoff after repeated failures; don't hammer broken sources"), handled by
the collection service; this limiter only paces requests WITHIN one run.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol
from urllib.parse import urlsplit


class SleepFn(Protocol):
    """The injected pause; production uses time.sleep, tests use a no-op."""

    def __call__(self, seconds: float) -> None: ...


class DomainRateLimiter:
    """Minimum interval between requests to the same host."""

    def __init__(
        self,
        *,
        interval_seconds: float,
        monotonic: Callable[[], float],
        sleep: SleepFn,
    ) -> None:
        if interval_seconds < 0:
            raise ValueError("interval_seconds must be >= 0")
        self._interval = interval_seconds
        self._monotonic = monotonic
        self._sleep = sleep
        self._next_allowed: dict[str, float] = {}

    def wait_turn(self, url: str) -> None:
        """Block until this host is due again; call BEFORE each request.

        First request to a host is immediate; each subsequent request waits so
        that it starts at least ``interval_seconds`` after the previous one
        started (not finished — requests that time out still cost the site a
        hit, so they count).
        """
        host = registrable_host(url)
        now = self._monotonic()
        allowed = self._next_allowed.get(host)
        if allowed is not None and now < allowed:
            self._sleep(allowed - now)
            now = allowed
        self._next_allowed[host] = now + self._interval


def registrable_host(url: str) -> str:
    """The pacing key: hostname with a leading ``www.`` dropped, lower-cased."""
    host = (urlsplit(url).hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    return host
