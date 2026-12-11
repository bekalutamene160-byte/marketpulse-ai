"""Fast-fail circuit around database session acquisition (v8.2).

Why this exists — the owner's first real outage: Neon (or the local network)
became unreachable, and EVERY request paid the full connect timeout (10-12 s)
before failing. With Starlette's threadpool saturated, observed latencies hit
77 s and the UI looked frozen; the readiness probes added more load. A service
that cannot reach its database must say so in MILLISECONDS, not minutes.

The shape (three states, thread-safe):

- CLOSED: connections are attempted normally.
- OPEN: every acquisition fails fast with ``SERVICE_UNAVAILABLE`` until the
  cool-down elapses — no connect attempts, no piled-up threads.
- HALF-OPEN: after the cool-down exactly one attempt is allowed through as a
  probe; success closes the circuit, failure re-opens it for another cool-down.

One failure opens the circuit: connect timeouts already mean the caller waited
long enough. The cool-down (default 15 s) is shorter than typical Neon
scale-to-zero resume plus DNS hiccups, so recovery is quick and self-driving:
no human has to restart the API.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any


class ConnectionCircuit:
    """Tracks connection outcomes and gates new attempts (see module docstring)."""

    def __init__(
        self,
        *,
        cooldown_seconds: float = 15.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._cooldown = cooldown_seconds
        self._clock = clock
        # Reentrant: snapshot() reads fields while calling seconds_until_probe(),
        # which locks again. A plain Lock deadlocks on that call chain (pinned by
        # the circuit tests); RLock makes the nested read safe.
        self._lock = threading.RLock()
        self._opened_at: float | None = None
        self._probe_in_flight = False
        self._consecutive_failures = 0
        self._last_error: str | None = None

    def allow_attempt(self) -> bool:
        """CLOSED -> yes. OPEN -> no until cool-down. HALF-OPEN -> one probe."""
        now = self._clock()
        with self._lock:
            if self._opened_at is None:
                return True
            elapsed = now - self._opened_at
            if elapsed >= self._cooldown and not self._probe_in_flight:
                # One probe passes through; the outcome decides the next state.
                self._probe_in_flight = True
                return True
            return False

    def record_success(self) -> None:
        with self._lock:
            self._opened_at = None
            self._probe_in_flight = False
            self._consecutive_failures = 0
            self._last_error = None

    def record_failure(self, detail: str | None = None) -> None:
        with self._lock:
            self._opened_at = self._clock()
            self._probe_in_flight = False
            self._consecutive_failures += 1
            self._last_error = detail

    def seconds_until_probe(self) -> float:
        """How long until the next probe is allowed (for the caller's message)."""
        with self._lock:
            if self._opened_at is None:
                return 0.0
            remaining = self._cooldown - (self._clock() - self._opened_at)
            return max(0.0, remaining)

    def is_open(self) -> bool:
        with self._lock:
            return self._opened_at is not None

    def snapshot(self) -> dict[str, Any]:
        """Observability for /ops: the honest state, in plain numbers."""
        with self._lock:
            return {
                "state": "open" if self._opened_at is not None else "closed",
                "consecutive_failures": self._consecutive_failures,
                "retry_in_seconds": round(self.seconds_until_probe(), 1),
                "last_error": self._last_error,
            }


__all__ = ["ConnectionCircuit"]
