"""The concrete free providers. Each one is keyless and verified live.

- ``google_news``   Google News RSS — news search + weekly coverage counts.
- ``gdelt``         GDELT DOC API ``timelinevol`` — 15-minute news-volume
                    timeline, aggregated here into honest weekly buckets.
- ``duckduckgo``    Web search via the optional ``ddgs`` package (keyless).
- ``reddit``        Reddit public JSON search (subreddit-tagged complaints).
- ``hackernews``    Hacker News (Algolia) comment/story search.

All of them raise ``ProviderUnavailable`` instead of leaking provider-specific
exceptions; the registry records failures and merges results from the other
configured providers.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import re
import threading
import time
from collections import defaultdict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import UTC, date, datetime, timedelta
from typing import Any, Protocol
from urllib.parse import quote_plus

# defusedxml: the RSS comes from Google News' fixed endpoint, but parsing
# untrusted XML with the stdlib parser is S314-flagged — use the hardened one.
import defusedxml.ElementTree as ET  # type: ignore[import-untyped]
import httpx

from .base import (
    USER_AGENT,
    DiscoveryItem,
    DiscoveryKind,
    ProviderUnavailable,
    http_get,
    parse_date,
)

_LOGGER_NAME = "marketpulse"
logger = logging.getLogger(_LOGGER_NAME)

_TAG = re.compile(r"<[^>]+>")


def _strip_html(text: str) -> str:
    return _TAG.sub(" ", text).replace("&amp;", "&").replace("&#39;", "'").strip()


class DiscoveryProvider(Protocol):
    """One free external source; the registry calls ``fetch`` through chains."""

    name: str
    kind: DiscoveryKind

    def fetch(self, query: str, *, limit: int, geography: str) -> list[DiscoveryItem]: ...


class _RateLimiter:
    """One fetch per provider per ``min_interval_seconds`` (free-API courtesy).

    v9.5: the limiter is PER PROVIDER INSTANCE (see _limiter_for). The old
    single process-wide limiter serialized every provider through one
    1-second gate — "parallel" engine fan-out was effectively sequential.
    Per-provider keeps the courtesy spacing toward each free API while
    letting DIFFERENT providers fetch concurrently.
    """

    def __init__(self, min_interval_seconds: float = 1.0) -> None:
        self._interval = min_interval_seconds
        self._lock = threading.Lock()
        self._last = 0.0

    def wait(
        self,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        with self._lock:
            elapsed = clock() - self._last
            remaining = self._interval - elapsed
            if remaining > 0:
                sleep(remaining)
            self._last = clock()


_PROVIDER_LIMITERS: dict[str, _RateLimiter] = {}
_PROVIDER_LIMITERS_LOCK = threading.Lock()


def _limiter_for(name: str) -> _RateLimiter:
    """The per-provider shared limiter (one name -> one gate)."""
    with _PROVIDER_LIMITERS_LOCK:
        if name not in _PROVIDER_LIMITERS:
            _PROVIDER_LIMITERS[name] = _RateLimiter()
        return _PROVIDER_LIMITERS[name]


def _throttle_provider(name: str) -> None:
    """v9.5: wait on the named provider's rate limiter (per-provider courtesy)."""
    _limiter_for(name).wait()


#: Google News RSS "links" are news.google.com redirect URLs that increasingly
#: render a JS-required page instead of redirecting (the owner's live report:
#: the generated trend link "is not working"). Resolving them at discovery
#: time to the publisher's real URL keeps every rendered link clickable.
_GOOGLE_NEWS_MARKERS = ("news.google.com", "news.googleusercontent.com")
_REDIRECT_BUDGET_SECONDS = 5.0
_REDIRECT_PER_LINK_TIMEOUT = 3.0
_REDIRECT_MAX_PARALLEL = 6


def _resolve_redirect(link: str) -> str | None:
    """Follow one news.google.com redirect to its publisher URL (or None)."""
    try:
        with httpx.Client(
            timeout=_REDIRECT_PER_LINK_TIMEOUT,
            follow_redirects=True,
            headers={"User-Agent": USER_AGENT, "Accept": "*/*"},
        ) as client:
            response = client.get(link)
        final = str(response.url)
        if any(marker in final for marker in _GOOGLE_NEWS_MARKERS):
            return None  # still on Google (consent/JS page) — resolution failed
        if not final.startswith("http"):
            return None
        return final
    except Exception:  # noqa: BLE001 — a failed resolution must never fail discovery
        return None


def _resolve_google_news_redirects(items: list[DiscoveryItem]) -> list[DiscoveryItem]:
    """Swap news.google.com redirects for the real publisher URLs, bounded.

    Runs in parallel with an overall time budget: whatever resolves within
    the budget is upgraded, everything else keeps the original (working in a
    browser history, degraded in this panel) — discovery NEVER fails or
    stalls because Google's redirector had a bad moment.
    """
    targets = [
        (index, str(item.url))
        for index, item in enumerate(items)
        if item.url and any(marker in str(item.url) for marker in _GOOGLE_NEWS_MARKERS)
    ][:_REDIRECT_MAX_PARALLEL]
    if not targets:
        return items
    resolved: dict[int, str] = {}
    with ThreadPoolExecutor(max_workers=_REDIRECT_MAX_PARALLEL) as pool:
        futures = {pool.submit(_resolve_redirect, link): index for index, link in targets}
        done, _ = wait(futures, timeout=_REDIRECT_BUDGET_SECONDS)
        for future in done:
            index = futures[future]
            try:
                final = future.result()
            except Exception as exc:  # noqa: BLE001, S112 — the guard IS the policy
                logger.debug("redirect resolution failed: %s", exc)
                continue
            if final:
                resolved[index] = final
    if not resolved:
        return items

    def _upgrade(index: int, item: DiscoveryItem) -> DiscoveryItem:
        final = resolved.get(index)
        if final is None:
            return item
        # The redirect link is also the dedup/external_ref — upgrade it too so
        # the same article dedupes identically on later runs.
        return dataclasses.replace(item, url=final, external_ref=final)

    return [_upgrade(index, item) for index, item in enumerate(items)]


class GoogleNewsProvider:
    """Google News RSS: recent articles, keyless, datacenter-safe (verified).

    For ``kind="web"`` it answers competitor/news queries with article items.
    For ``kind="trends"`` it aggregates the same feed into weekly coverage
    counts (an honest ``news_coverage`` trend measure — NOT search interest,
    NOT sales data; the unit says so).
    """

    name = "google_news"
    kind: DiscoveryKind

    def __init__(
        self,
        kind: DiscoveryKind = "web",
        *,
        timeout_seconds: float = 10.0,
        retries: int = 1,
    ) -> None:
        self.kind = kind
        self._timeout = timeout_seconds
        self._retries = retries

    def fetch(self, query: str, *, limit: int, geography: str) -> list[DiscoveryItem]:
        if self.kind == "trends":
            # Trend consumers need WEEKLY BUCKETS (articles/week), not raw
            # articles — the route normalizes items with extra["value"].
            return self.weekly_coverage(query, geography=geography, weeks=limit or 8)
        return _resolve_google_news_redirects(
            self._fetch_articles(query, limit=limit, geography=geography)
        )

    def _fetch_articles(self, query: str, *, limit: int, geography: str) -> list[DiscoveryItem]:
        locale = {"US": ("en-US", "US", "US:en")}.get(geography.upper(), ("en-US", "US", "US:en"))
        hl, gl, ceid = locale
        # NOTE: no "when:" operator here — the RSS endpoint treats it as a
        # literal term and returns an EMPTY feed (verified live). The 8-week
        # window is enforced client-side in weekly_coverage() by pubDate.
        url = (
            "https://news.google.com/rss/search?q="
            + quote_plus(query)
            + f"&hl={hl}&gl={gl}&ceid={ceid}"
        )
        _throttle_provider(self.name)
        try:
            root = ET.fromstring(
                http_get(url, timeout_seconds=self._timeout, retries=self._retries)
            )
        except ET.ParseError as exc:
            raise ProviderUnavailable(f"Google News RSS returned unparseable XML: {exc}") from exc
        items: list[DiscoveryItem] = []
        for entry in root.iter("item"):
            if len(items) >= limit:
                break
            title = (entry.findtext("title") or "").strip()
            link = (entry.findtext("link") or "").strip()
            if not title:
                continue
            items.append(
                DiscoveryItem(
                    title=title,
                    url=link or None,
                    snippet=_strip_html(entry.findtext("description") or "")[:300],
                    source_name="Google News",
                    published_at=parse_date(entry.findtext("pubDate")),
                    external_ref=link or None,
                )
            )
        return items

    def weekly_coverage(self, query: str, *, geography: str, weeks: int = 8) -> list[DiscoveryItem]:
        """Trend shape: articles/week buckets from the same 8-week feed."""
        now = datetime.now(tz=UTC).date()
        start_of_current_week = now - timedelta(days=now.weekday())
        buckets: dict[str, int] = defaultdict(int)
        articles_by_week: dict[str, list[DiscoveryItem]] = defaultdict(list)
        fetched = _resolve_google_news_redirects(
            self._fetch_articles(query, limit=100, geography=geography)
        )
        oldest_valid = start_of_current_week - timedelta(weeks=weeks - 1)
        for item in fetched:
            when = item.published_at
            if when is None or when < oldest_valid:
                continue
            week_start = when - timedelta(days=when.weekday())
            key = str(week_start)
            buckets[key] += 1
            articles_by_week[key].append(item)
        trend_items: list[DiscoveryItem] = []
        for offset in range(weeks - 1, -1, -1):
            week_start = start_of_current_week - timedelta(weeks=offset)
            key = str(week_start)
            week_articles = articles_by_week.get(key, [])
            # RSS only returns matching articles, not a complete index. An
            # absent week is therefore unknown, not a verified zero-coverage
            # observation; do not manufacture a zero-valued signal or citation.
            if not week_articles:
                continue
            article_links = [
                {
                    "title": article.title[:240],
                    "url": article.url,
                    "published_at": str(article.published_at),
                    "snippet": article.snippet[:500] if article.snippet else None,
                }
                for article in week_articles[:10]
                if article.url
            ]
            trend_items.append(
                DiscoveryItem(
                    title=f"News coverage for '{query}' — week of {key}",
                    # The first publisher link is the row's primary citation;
                    # the full bounded set travels in extra.article_links.
                    url=article_links[0]["url"] if article_links else None,
                    snippet=(
                        f"{buckets.get(key, 0)} matching articles this week"
                        f" (Google News, '{geography}')"
                    ),
                    source_name="Google News",
                    published_at=week_start,
                    extra={
                        "value": buckets.get(key, 0),
                        "sample_size": buckets.get(key, 0),
                        "sample_unit": "matching indexed articles",
                        "article_links": article_links,
                    },
                )
            )
        return trend_items


class GDELTProvider:
    """GDELT DOC API ``timelinevol``: global news volume per 15 minutes, free.

    Aggregated to weekly buckets this yields an honest coverage-volume trend
    over the past month. GDELT rate-limits aggressively from shared IPs; the
    polite backoff in ``http_get`` usually clears it, and the chain moves on
    when it does not.
    """

    name = "gdelt"
    kind = "trends"

    def __init__(self, *, timeout_seconds: float = 12.0, retries: int = 1) -> None:
        self._timeout = timeout_seconds
        self._retries = retries

    def fetch(self, query: str, *, limit: int, geography: str) -> list[DiscoveryItem]:
        url = (
            "https://api.gdeltproject.org/api/v2/doc/doc?query="
            + quote_plus(query)
            + "&mode=timelinevol&timespan=1m&format=json&maxrecords=60"
        )
        _throttle_provider(self.name)
        try:
            payload = json.loads(
                http_get(url, timeout_seconds=self._timeout, retries=self._retries).decode(
                    "utf-8", "ignore"
                )
            )
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise ProviderUnavailable(f"GDELT returned unparseable JSON: {exc}") from exc
        timeline = (payload.get("timeline") or [{}])[0]
        points = timeline.get("data") or []
        if not points:
            raise ProviderUnavailable("GDELT returned an empty timeline")
        # Aggregate the 15-minute relative volumes into weekly means [0, 100].
        weekly: dict[str, list[float]] = defaultdict(list)
        for point in points:
            when = parse_date(str(point.get("date", ""))[:10])
            if when is None:
                continue
            week_start = when - timedelta(days=when.weekday())
            try:
                weekly[str(week_start)].append(float(point.get("value", 0.0)))
            except (TypeError, ValueError):
                continue
        items: list[DiscoveryItem] = []
        for week_key in sorted(weekly):
            if len(items) >= limit:
                break
            values = weekly[week_key]
            mean = sum(values) / len(values) if values else 0.0
            # v9.2: every bucket carries a REAL, working link — the GDELT DOC
            # artlist page for that exact week lists the actual articles behind
            # the volume point (the timeline API itself has no article links,
            # which left trend rows with url=None and the UI with no source).
            week_start = date.fromisoformat(week_key)
            week_end = week_start + timedelta(days=6)
            coverage_url = (
                "https://api.gdeltproject.org/api/v2/doc/doc?query="
                + quote_plus(query)
                + "&mode=artlist&format=html&maxrecords=50"
                + f"&startdatetime={week_start:%Y%m%d}000000"
                + f"&enddatetime={week_end:%Y%m%d}235959"
            )
            items.append(
                DiscoveryItem(
                    title=f"News coverage volume for '{query}' — week of {week_key}",
                    url=coverage_url,
                    snippet=(
                        f"Mean GDELT relative volume {mean:.1f} / 100 "
                        f"across {len(values)} 15-minute buckets"
                    ),
                    source_name="GDELT",
                    published_at=week_start,
                    extra={
                        "value": round(mean, 1),
                        "sample_size": len(values),
                        "sample_unit": "15-minute volume buckets",
                    },
                )
            )
        return items


class DuckDuckGoProvider:
    """Web search via the optional ``ddgs`` package (keyless, free).

    v9.2: the engine LIST is explicit configuration
    (``MP_DISCOVERY_DDGS_ENGINES``, default yahoo,brave,duckduckgo,mojeek,
    startpage). ddgs 9.16.1 upstream-DISABLED google/bing/yandex (their
    engines ship with disabled=True — observed live as "bing, google -
    backends do not exist or are disabled"), so the v8.3 default
    google,bing,yahoo silently ran on yahoo alone. The v9.2 default lists
    only engines that ship ENABLED. wikipedia/grokipedia stay out on
    purpose: encyclopedic results, not marketplace pages. The package stays
    optional: when missing or broken the chain answers with the next
    provider instead.
    """

    name = "duckduckgo"
    kind = "web"

    def __init__(
        self,
        *,
        engines: str = "yahoo,brave,duckduckgo,mojeek,startpage",
        region: str = "wt-wt",
        timeout_seconds: float = 10.0,
        retries: int = 1,
    ) -> None:
        self._engines = engines
        self._region = region
        self._timeout = timeout_seconds
        self._retries = retries

    def fetch(self, query: str, *, limit: int, geography: str) -> list[DiscoveryItem]:
        try:
            from ddgs import DDGS  # noqa: PLC0415 — optional dependency, import at use
        except ImportError as exc:
            raise ProviderUnavailable("the optional 'ddgs' package is not installed") from exc
        _throttle_provider(self.name)
        try:
            results = list(
                DDGS().text(query, max_results=limit, backend=self._engines, region=self._region)
            )
        except Exception as exc:  # ddgs raises assorted opaque errors  # noqa: BLE001
            raise ProviderUnavailable(f"ddgs search failed: {type(exc).__name__}") from exc
        items: list[DiscoveryItem] = []
        for result in results:
            title = str(result.get("title", "")).strip()
            if not title:
                continue
            items.append(
                DiscoveryItem(
                    title=title,
                    url=result.get("href") or result.get("url") or None,
                    snippet=str(result.get("body", ""))[:300],
                    source_name="DuckDuckGo",
                    published_at=None,
                    external_ref=result.get("href") or None,
                )
            )
        return items


class RedditProvider:
    """Reddit public JSON search — complaints/discussions, keyless.

    v9.7.5: reddit.com/*.json now 403s every non-browser User-Agent (the
    identifying "MarketPulse/8.2 (...)" UA included — the owner's chain
    collapse was exactly this), so the JSON call sends a browser-shaped
    UA + Accept header instead. When Reddit still refuses (some networks
    block the JSON host outright), the provider falls back to a
    ``site:reddit.com`` web-engine search so the complaints chain keeps
    getting REDDIT evidence instead of silently leaving it to Hacker News.
    """

    name = "reddit"
    kind = "complaints"

    #: reddit's public JSON endpoint filters scripted UAs; a browser-shaped
    #: UA is what a normal reader's browser sends for the same public page.
    _BROWSER_HEADERS = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
        ),
        "Accept": "application/json",
    }

    def __init__(
        self,
        *,
        timeout_seconds: float = 10.0,
        retries: int = 1,
        engines: str = "yahoo,brave,duckduckgo,mojeek,startpage",
    ) -> None:
        self._timeout = timeout_seconds
        self._retries = retries
        self._engines = engines

    def fetch(self, query: str, *, limit: int, geography: str) -> list[DiscoveryItem]:
        # v8.3: sort=relevance — the old sort=new returned whatever was newest,
        # not what actually matches the complaint query.
        url = (
            "https://www.reddit.com/search.json?q="
            + quote_plus(query)
            + f"&limit={min(limit, 25)}&sort=relevance&include_over_18=on"
        )
        _throttle_provider(self.name)
        try:
            payload = json.loads(
                http_get(
                    url,
                    timeout_seconds=self._timeout,
                    retries=self._retries,
                    headers=self._BROWSER_HEADERS,
                ).decode("utf-8", "ignore")
            )
        except ProviderUnavailable as exc:
            # v9.7.5: Reddit refused (403/429/blocked/timeout) — fall back to a
            # site-scoped web search so the chain still yields Reddit threads
            # through the search engines instead of nothing. The ORIGINAL
            # failure rides in the message: the health ledger classifies the
            # combined detail by the direct cause, and ops sees the real reason.
            return self._fetch_via_engines(query, limit=limit, reason=str(exc))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise ProviderUnavailable(f"Reddit returned unparseable JSON: {exc}") from exc
        return self._items_from_api(payload)

    def _items_from_api(self, payload: dict[str, Any]) -> list[DiscoveryItem]:
        items: list[DiscoveryItem] = []
        for child in payload.get("data", {}).get("children", []):
            post = child.get("data", {})
            text = str(post.get("selftext", "")).strip()
            title = str(post.get("title", "")).strip()
            if not title and not text:
                continue
            items.append(
                DiscoveryItem(
                    title=title or text[:80],
                    url=("https://www.reddit.com" + str(post.get("permalink", ""))) or None,
                    snippet=(text or title)[:300],
                    source_name=f"Reddit r/{post.get('subreddit', '?')}",
                    published_at=parse_date(str(post.get("created_utc", "")) or None),
                    external_ref=str(post.get("id", "")) or None,
                    extra={
                        "score": post.get("score", 0),
                        "num_comments": post.get("num_comments", 0),
                    },
                )
            )
        return items

    def _fetch_via_engines(self, query: str, *, limit: int, reason: str) -> list[DiscoveryItem]:
        """site:reddit.com search fallback (search engines index Reddit)."""
        try:
            from ddgs import DDGS  # noqa: PLC0415 — optional dependency, import at use
        except ImportError as exc:
            raise ProviderUnavailable(
                f"Reddit refused the JSON request ({reason}) and the optional "
                "'ddgs' package is not installed for the site-scoped fallback"
            ) from exc
        try:
            results = list(
                DDGS().text(
                    f"site:reddit.com {query}",
                    max_results=limit,
                    backend=self._engines,
                    region="wt-wt",
                )
            )
        except Exception as exc:  # noqa: BLE001 — ddgs raises assorted opaque errors
            raise ProviderUnavailable(
                f"Reddit refused the JSON request ({reason}) and the site:reddit.com "
                f"engine fallback failed: {type(exc).__name__}"
            ) from exc
        items: list[DiscoveryItem] = []
        for result in results:
            url = str(result.get("href") or result.get("url") or "").strip()
            title = str(result.get("title", "")).strip()
            if not title or "/r/" not in url.lower():
                continue  # keep engine hits that really are Reddit threads
            subreddit = url.lower().split("/r/", 1)[1].split("/")[0] or "?"
            items.append(
                DiscoveryItem(
                    title=title,
                    url=url or None,
                    snippet=str(result.get("body", ""))[:300],
                    source_name=f"Reddit r/{subreddit}",
                    published_at=None,
                    external_ref=url or None,
                )
            )
        if not items:
            raise ProviderUnavailable(
                f"Reddit refused the JSON request ({reason}) and the site:reddit.com "
                "fallback returned no usable Reddit threads"
            )
        return items


class HackerNewsProvider:
    """Hacker News (Algolia) search — tech-audience complaints, keyless."""

    name = "hackernews"
    kind = "complaints"

    def __init__(self, *, timeout_seconds: float = 10.0, retries: int = 1) -> None:
        self._timeout = timeout_seconds
        self._retries = retries

    def fetch(self, query: str, *, limit: int, geography: str) -> list[DiscoveryItem]:
        # Complaints live mostly in COMMENTS, not stories: query both facets
        # (two bounded calls) and merge, newest first.
        items: list[DiscoveryItem] = []
        seen: set[str] = set()
        for tags in ("story", "comment"):
            url = (
                "https://hn.algolia.com/api/v1/search?query="
                + quote_plus(query)
                + f"&tags={tags}&hitsPerPage={min(limit, 25)}"
            )
            _throttle_provider(self.name)
            try:
                payload = json.loads(
                    http_get(url, timeout_seconds=self._timeout, retries=self._retries).decode(
                        "utf-8", "ignore"
                    )
                )
            except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                raise ProviderUnavailable(f"Hacker News returned unparseable JSON: {exc}") from exc
            for hit in payload.get("hits", []):
                object_id = str(hit.get("objectID", ""))
                if not object_id or object_id in seen:
                    continue
                seen.add(object_id)
                title = str(hit.get("title") or "").strip()
                comment = str(hit.get("comment_text") or "").strip()
                story_url = hit.get("url") or f"https://news.ycombinator.com/item?id={object_id}"
                if not title and not comment:
                    continue
                items.append(
                    DiscoveryItem(
                        title=title or comment[:80],
                        url=story_url or None,
                        snippet=(hit.get("story_text") or comment)[:300],
                        source_name="Hacker News",
                        published_at=parse_date(hit.get("created_at")),
                        external_ref=object_id,
                        extra={
                            "points": hit.get("points", 0),
                            "comments": hit.get("num_comments", 0),
                        },
                    )
                )
                if len(items) >= limit:
                    return items
        return items


class WikipediaProvider:
    """Wikipedia (MediaWiki opensearch + extracts) — neutral topic reference.

    Keyless, generous rate limits. Serves the ``web`` chain: for a retailer
    researching a market ("gaming laptops in Ethiopia"), Wikipedia gives the
    stable background article next to the search-engine news hits. Extracts
    are plain-text summaries (the API strips markup server-side); the URL is
    the canonical article page with the real pageid as external_ref.
    """

    name = "wikipedia"
    kind = "web"

    def __init__(self, *, timeout_seconds: float = 10.0, retries: int = 1) -> None:
        self._timeout = timeout_seconds
        self._retries = retries

    def fetch(self, query: str, *, limit: int, geography: str) -> list[DiscoveryItem]:
        del geography  # Wikipedia is global; no per-market routing exists
        # One call: opensearch with extracts gives title, snippet and the
        # canonical URL together (formatv2). Bounded to `limit` server-side.
        url = (
            "https://en.wikipedia.org/w/api.php?action=query&format=json"
            "&generator=opensearch&gsrlimit="
            + str(min(limit, 25))
            + "&gsrsearch="
            + quote_plus(query)
            + "&prop=extracts&exintro=1&explaintext=1&exsentences=3"
            + "&redirects=1&formatversion=2"
        )
        _throttle_provider(self.name)
        try:
            payload = json.loads(
                http_get(url, timeout_seconds=self._timeout, retries=self._retries).decode(
                    "utf-8", "ignore"
                )
            )
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise ProviderUnavailable(f"Wikipedia returned unparseable JSON: {exc}") from exc
        pages = (payload.get("query") or {}).get("pages") or []
        if not pages:
            raise ProviderUnavailable("Wikipedia returned no matching articles")
        items: list[DiscoveryItem] = []
        for page in pages:
            title = str(page.get("title", "")).strip()
            extract = str(page.get("extract", "")).strip()
            page_id = str(page.get("pageid", ""))
            if not title:
                continue
            items.append(
                DiscoveryItem(
                    title=title,
                    url=f"https://en.wikipedia.org/wiki/{quote_plus(title.replace(' ', '_'))}",
                    snippet=_strip_html(extract)[:300],
                    source_name="Wikipedia",
                    published_at=None,  # articles are continuously edited; no fixed date
                    external_ref=page_id or None,
                    extra={
                        "pageid": page_id,
                        "neutral_reference": True,
                    },
                )
            )
        if not items:
            raise ProviderUnavailable("Wikipedia returned no usable articles")
        return items


PROVIDER_CLASSES: dict[str, type] = {
    GoogleNewsProvider.name: GoogleNewsProvider,
    GDELTProvider.name: GDELTProvider,
    DuckDuckGoProvider.name: DuckDuckGoProvider,
    RedditProvider.name: RedditProvider,
    HackerNewsProvider.name: HackerNewsProvider,
    WikipediaProvider.name: WikipediaProvider,
}


__all__ = [
    "PROVIDER_CLASSES",
    "DiscoveryProvider",
    "DuckDuckGoProvider",
    "GDELTProvider",
    "GoogleNewsProvider",
    "HackerNewsProvider",
    "RedditProvider",
    "WikipediaProvider",
]
