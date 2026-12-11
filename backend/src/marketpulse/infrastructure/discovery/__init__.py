"""External discovery providers (v8.2) — the real connectors behind §8.6/§13.6.

For two years the seams existed (ADR-011 payloads, the ``SearchProvider`` port,
the ingestion endpoints) but shipped EMPTY: ``deps.get_search_provider`` wired
``UnconfiguredSearchProvider`` and the Trends/Customer-Voice pages could only
show what a human pasted in by hand. The owner asked for REAL, FREE, keyless
sources — with the freedom to swap any of them later without touching the
product. This package is that.

Design rules (each earned the hard way, on the author's box and in the logs):

1. **Keyless first, always free.** Every shipped provider works with zero API
   keys: Google News RSS, GDELT DOC API, Hacker News (Algolia) public API,
   Reddit public JSON, DuckDuckGo web search (via the optional ``ddgs``
   package). A provider that needs a key may be added later; it must never
   become load-bearing by default.
2. **Swappable by env, not by code.`` The chains are plain setting strings
   (``MP_DISCOVERY_TREND_PROVIDERS=gdelt,google_news``). Changing the default
   source for any kind of search is a config edit; a NEW source is one class
   registered in ``registry.PROVIDER_CLASSES`` plus a chain entry.
3. **Chains, not single points of truth.** The same query can 429 on Reddit,
   succeed on Hacker News, and time out on GDELT a minute later (observed live
   while building this). Each kind of search walks its fallback chain until a
   provider answers; partial degradation is reported honestly, never hidden.
4. **Bounded and polite.** Every fetch has a timeout, a byte cap, a fixed
   User-Agent identifying the application, and in-process rate limiting (one
   request per provider per minimum interval) — these are free services; being
   a good citizen is what keeps them free.
5. **Honest emptiness.** When every provider fails, callers get
   ``DiscoveryRun(degraded=True)`` with the per-provider failure notes — the
   same honesty §8.6 demanded of discovery, extended to trends and voice.
"""

from __future__ import annotations

from .base import (
    DiscoveryItem,
    DiscoveryKind,
    DiscoveryRun,
    ProviderUnavailable,
    http_get,
)
from .providers import PROVIDER_CLASSES
from .registry import run_discovery

__all__ = [
    "PROVIDER_CLASSES",
    "DiscoveryItem",
    "DiscoveryKind",
    "DiscoveryRun",
    "ProviderUnavailable",
    "http_get",
    "run_discovery",
]
