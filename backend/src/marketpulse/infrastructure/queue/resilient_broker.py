"""A RedisBroker that survives managed-Redis quota errors (v9.5).

The v9.4.3 live outage: Upstash's free tier enforces a monthly command quota
(500,000 commands). An idle dramatiq worker still long-polls the queue — 3
consumer threads fetching ~1/second — roughly 250k commands/day, so a
multi-day demo structurally exhausts the quota. Once exhausted, Upstash
answers every command with::

    redis.exceptions.ResponseError: max requests limit exceeded.
    Limit: 500000, Usage: 500002.

Dramatiq's consumer thread only maps ``redis.ConnectionError`` to a graceful
restart; a ``ResponseError`` escapes as CRITICAL "Consumer encountered an
unexpected error" and the thread restarts every 3 seconds forever — 45 crash
cycles in the owner's log, each cycle burning MORE commands against the
already-exhausted quota.

The fix rides dramatiq's own idle path instead of fighting it:

- ``_ResilientConsumer.__next__`` catches quota-shaped ``ResponseError`` and
  returns ``None`` — the exact signal a healthy consumer emits when the queue
  is empty. No restart, no traceback, no delay-queue reset.
- Each quota hit sleeps exponentially longer (3 s doubling to a 60 s cap),
  so an exhausted free tier costs ~1 command per minute instead of ~20, and
  recovers BY ITSELF the moment the quota resets (a successful fetch clears
  the counter) or the deployment switches to a quota-free Redis.
- One plain-language WARNING is logged per backoff step (not per retry)
  naming the cause and the two remedies.

Non-quota ResponseErrors keep stock behavior (propagate → loud CRITICAL), so
real bugs are never silenced. Unit tests pin the classification, the backoff
curve, and the None-on-quota contract.
"""

from __future__ import annotations

import logging
import time
from typing import Any

import redis
from dramatiq.brokers.redis import RedisBroker, _RedisConsumer

logger = logging.getLogger("marketpulse.worker.broker")

#: Substrings that identify a managed-Redis command/requests quota rejection
#: (Upstash "max requests limit exceeded", Redis Cloud "quota exceeded", and
#: generic policy phrasings).
_QUOTA_MARKERS = (
    "max requests limit exceeded",
    "max number of requests",
    "request limit exceeded",
    "quota exceeded",
    "monthly quota",
)

#: Backoff bounds for quota sleeps (seconds). 3 s doubles to the 60 s cap:
#: ~1 command/min at the cap — cheap enough to ride out a month-end quota
#: reset without any operator action.
_MIN_BACKOFF_SECONDS = 3.0
_MAX_BACKOFF_SECONDS = 60.0


def is_quota_error(exc: BaseException) -> bool:
    """True when the Redis error is a managed-quota rejection."""
    if not isinstance(exc, redis.exceptions.ResponseError):
        return False
    message = str(exc).lower()
    return any(marker in message for marker in _QUOTA_MARKERS)


def quota_backoff_seconds(consecutive_quota_hits: int) -> float:
    """Exponential fetch delay: 3, 6, 12, 24, 48, capped at 60 seconds."""
    doubled = float(_MIN_BACKOFF_SECONDS * (2 ** max(0, consecutive_quota_hits - 1)))
    return float(min(doubled, _MAX_BACKOFF_SECONDS))


class _ResilientConsumer(_RedisConsumer):
    """_RedisConsumer that treats quota rejections like an empty poll.

    Everything else is inherited unchanged: prefetching, acking, idle
    long-poll backoff. Only the quota error widens the taxonomy — the broker
    cannot serve us until the quota window resets, which is precisely what
    the idle path (sleep + return None) was built for.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)  # type: ignore[no-untyped-call]
        self._mp_quota_hits = 0
        self._mp_last_logged_step = 0

    def __next__(self) -> Any:
        try:
            message = super().__next__()  # type: ignore[no-untyped-call]
        except redis.exceptions.ResponseError as exc:
            if not is_quota_error(exc):
                raise  # a real server-side error must stay loud
            self._mp_quota_hits += 1
            backoff = quota_backoff_seconds(self._mp_quota_hits)
            if self._mp_quota_hits > self._mp_last_logged_step:
                # One line per backoff STEP (3s,6s,12s,...): informative,
                # never spammy — the outage log showed 45 identical
                # tracebacks where 6 lines would have told the whole story.
                self._mp_last_logged_step = self._mp_quota_hits
                logger.warning(
                    "Redis command quota exhausted (managed free tier, e.g. "
                    "Upstash): %s. The worker is NOT crashing - it now polls "
                    "every %.0f s until the quota resets, then resumes "
                    "automatically. To avoid this entirely, point "
                    "MP_REDIS_URL at a quota-free Redis (Render Key Value, "
                    "a paid Upstash plan, or self-hosted).",
                    str(exc).strip(),
                    backoff,
                )
            time.sleep(backoff)
            return None  # dramatiq's own "queue empty this poll" signal
        if self._mp_quota_hits:
            # First successful fetch after an outage: clear the backoff.
            self._mp_quota_hits = 0
            self._mp_last_logged_step = 0
            logger.info("Redis command quota recovered - resuming normal polling.")
        return message


class ResilientRedisBroker(RedisBroker):
    """RedisBroker whose consumers survive managed-Redis quota exhaustion.

    Drop-in: constructed exactly like RedisBroker. The ``consumer_class``
    hook is dramatiq's documented extension point, so maintenance sweeps,
    heartbeats, delayed messages and acking behave identically to stock.
    """

    @property
    def consumer_class(self) -> type[_ResilientConsumer]:
        return _ResilientConsumer


__all__ = ["ResilientRedisBroker", "is_quota_error", "quota_backoff_seconds"]
