"""Shared contracts and HTTP plumbing for discovery providers.

``http_get`` is the ONLY way a provider touches the network: it pins the
User-Agent (free APIs require an identifying agent; anonymous fetches get
blocked), bounds the response size (a runaway feed must not eat memory),
and retries transient failures (429/5xx) with exponential backoff — the
rate limits observed while building this are per-minute and clear in seconds.
"""

from __future__ import annotations

import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Literal

#: Identifies the application to the free APIs (Reddit/GDELT require honesty).
USER_AGENT = "MarketPulse/8.2 (+local demo; competitive monitoring)"

#: Hard cap on any single response (10 MiB — feeds and search pages are small).
MAX_RESPONSE_BYTES = 10 * 1024 * 1024

DiscoveryKind = Literal["web", "complaints", "trends"]


class ProviderUnavailable(Exception):
    """A provider could not serve THIS query; the chain moves on.

    Wraps the underlying cause so the discovery run can report WHY each
    provider was skipped (timeout / blocked / parse error) in plain language.
    """


@dataclass(frozen=True, slots=True)
class DiscoveryItem:
    """One provider answer, normalized across all sources.

    ``extra`` carries provider-specific fields (subreddit, article count,
    relative volume) so the route layer can build ADR-011 payloads without
    the providers importing domain models.
    """

    title: str
    url: str | None
    snippet: str
    source_name: str
    published_at: date | None = None
    external_ref: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class DiscoveryRun:
    """The outcome of one discovery query across a provider chain.

    ``degraded=True`` with empty items means every provider failed — the UI
    must say so, not show a silent empty list (the exact complaint that led
    to this package).
    """

    query: str
    kind: DiscoveryKind
    items: tuple[DiscoveryItem, ...]
    served_by: str | None
    attempted: tuple[str, ...]
    notes: tuple[str, ...]

    @property
    def degraded(self) -> bool:
        return len(self.items) == 0

    def summary_note(self) -> str | None:
        if self.served_by is not None:
            return f"Source: {self.served_by} (free public API)."
        return "No external source answered: " + "; ".join(self.notes)


def http_get(
    url: str,
    *,
    timeout_seconds: float = 10.0,
    retries: int = 1,
    headers: dict[str, str] | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> bytes:
    """Polite bounded GET: UA, size cap, exponential backoff on 429/5xx.

    Raises ``ProviderUnavailable`` for anything the chain should skip.
    """
    merged = {"User-Agent": USER_AGENT, "Accept": "*/*"}
    if headers:
        merged.update(headers)
    last_error: Exception | None = None
    for attempt in range(retries + 1):
        started = clock()
        try:
            # S310 is audited: callers pass provider-built https URLs only; the
            # app layer SSRF-checks user-supplied URLs before they reach here.
            request = urllib.request.Request(url, headers=merged)  # noqa: S310
            with urllib.request.urlopen(request, timeout=timeout_seconds) as response:  # noqa: S310
                payload: bytes = response.read(MAX_RESPONSE_BYTES + 1)
            if len(payload) > MAX_RESPONSE_BYTES:
                raise ProviderUnavailable(f"response exceeded {MAX_RESPONSE_BYTES} bytes")
            return payload
        except urllib.error.HTTPError as exc:
            last_error = exc
            if exc.code not in (429, 500, 502, 503, 504):
                raise ProviderUnavailable(f"HTTP {exc.code} from {url}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_error = exc
        if attempt < retries:
            # 429s observed in practice clear within seconds; back off politely.
            delay = 2.0**attempt
            sleep(delay)
    raise ProviderUnavailable(
        f"GET failed after {retries + 1} attempts "
        f"({(clock() - started) * 1000:.0f} ms last try): {last_error}"
    )


def parse_date(value: str | None) -> date | None:
    """Tolerant date parsing: RFC822 (RSS pubDate), RFC3339/ISO (JSON APIs).

    The formats come from different providers; both matter. Returns None when
    nothing parses — callers treat unknown dates as "outside the window".
    """
    if not value:
        return None
    value = value.strip()
    # RFC822 first (RSS feeds: "Tue, 25 Nov 2026 10:33:00 +0000").
    try:
        from email.utils import parsedate_to_datetime  # noqa: PLC0415 — stdlib, cheap

        return parsedate_to_datetime(value).date()
    except (TypeError, ValueError):
        pass
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(value).date()
    except ValueError:
        return None


__all__ = [
    "DiscoveryItem",
    "DiscoveryKind",
    "DiscoveryRun",
    "ProviderUnavailable",
    "USER_AGENT",
    "http_get",
    "parse_date",
]
