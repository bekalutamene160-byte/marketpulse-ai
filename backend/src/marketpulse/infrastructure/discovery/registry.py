"""The discovery registry: env-driven, multi-source evidence aggregation.

The configured chains are queried in bounded parallel calls, not used as
first-success fallbacks:

- web        (competitor discovery):  ``duckduckgo,google_news,wikipedia``
- complaints (customer voice):        ``google_news,reddit,duckduckgo,hackernews``
- trends:                             ``gdelt,google_news``

Each provider contributes independently. Failures and empty results are
reported per provider; a successful DuckDuckGo response no longer suppresses
Google News evidence (and vice versa).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from marketpulse.infrastructure.discovery.scraper import PageSnapshot

import concurrent.futures
import dataclasses
import re
import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from urllib.parse import urlsplit

from marketpulse.application.ports.competitors import CandidateProposal
from marketpulse.config import Settings

from .base import DiscoveryItem, DiscoveryKind, DiscoveryRun, ProviderUnavailable
from .providers import (
    DuckDuckGoProvider,
    GDELTProvider,
    GoogleNewsProvider,
    HackerNewsProvider,
    RedditProvider,
    WikipediaProvider,
)

#: Default chains per kind (also documented in .env.example and PHASE15_GUIDE).
DEFAULT_CHAINS: dict[DiscoveryKind, tuple[str, ...]] = {
    # v9.4.3: wikipedia joined the web chain — neutral reference articles sit
    # next to search-engine hits, so a market query returns stable background
    # knowledge, not only news-of-the-day.
    "web": ("duckduckgo", "google_news", "wikipedia"),
    # v9.2: ddgs joined the complaints chain — Reddit is frequently 403 from
    # whole networks (observed live on the owner's), which left Hacker News
    # alone and made customer voice read as generic global tech chatter. The
    # relevance floor below still filters every provider's items.
    # v9.7.2: google_news moved to the FRONT of the complaints chain. The
    # 01:09 live session hit the exact collapse the chain feared: reddit 403
    # + ddgs opaque failure left hackernews serving Customer Voice ALONE,
    # and global tech-forum chatter is not professional complaint evidence.
    # Google News RSS is keyless and network-reliable, so it now leads and
    # guarantees press-level coverage; HN stays last as the tech-audience
    # resort it actually is.
    "complaints": ("google_news", "reddit", "duckduckgo", "hackernews"),
    "trends": ("gdelt", "google_news"),
}

_SETTINGS_ATTR: dict[DiscoveryKind, str] = {
    "web": "discovery_web_providers",
    "complaints": "discovery_complaints_providers",
    "trends": "discovery_trend_providers",
}

_PROVIDER_CLASSES: dict[str, type] = {
    "duckduckgo": DuckDuckGoProvider,
    "google_news": GoogleNewsProvider,
    "gdelt": GDELTProvider,
    "reddit": RedditProvider,
    "hackernews": HackerNewsProvider,
    "wikipedia": WikipediaProvider,
}

# In-process TTL cache: identical queries within the window hit the cache, not
# the free APIs. Small, keyed, and thread-safe — the demo tab-switch cadence
# should not turn into an API hammering pattern.
_CACHE_LOCK = threading.Lock()
_CACHE: dict[tuple[str, str, str, int], tuple[float, DiscoveryRun]] = {}


# --- Provider health ledger (final directive §8.3) ---------------------------
# Every provider outcome — success, failure (with category), or skip — is
# recorded here with its wall-clock timestamp. The ledger is in-process (the
# API serves discovery synchronously; there is one registry per process), and
# the /api/v1/ops/provider-health endpoint exposes it read-only. Failures are
# classified so the UI can show "blocked/timeout/parse error" instead of a
# generic red dot, and the last_success/last_failure pair shows recency.
_HEALTH_LOCK = threading.Lock()
_HEALTH: dict[str, dict[str, Any]] = {}
_HEALTH_SEQ = 0

#: (category, markers) — checked in order; needles are matched as substrings
#: of the lowered message. Order matters: timeout before blocked before
#: unreachable before parse_error (a message can legitimately match several).
_HEALTH_CATEGORIES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("timeout", ("timeout", "timed out", "timedout")),
    ("blocked", ("403", "429", "blocked", "forbidden", "captcha")),
    ("unreachable", ("connection", "unreachable", "dns", "refused", "reset")),
    (
        "parse_error",
        (
            "unparseable",
            "parse",
            "json",
            "empty timeline",
            "no results",
            "no matching",
            "no usable",
        ),
    ),
)


def _classify_failure(message: str) -> str:
    lowered = message.lower()
    for category, needles in _HEALTH_CATEGORIES:
        if any(needle in lowered for needle in needles):
            return category
    return "error"


def _record_health(
    provider: str,
    kind: str,
    outcome: str,
    detail: str = "",
    *,
    items: int = 0,
    kept: int = 0,
) -> None:
    entry = _HEALTH.setdefault(
        provider,
        {
            "provider": provider,
            "kinds": set(),
            "attempts": 0,
            "successes": 0,
            "failures": 0,
            "skips": 0,
            "last_success_at": None,
            "last_failure_at": None,
            "last_success_seq": 0,
            "last_failure_seq": 0,
            "last_error_category": None,
            "last_error_detail": None,
            "last_items_kept": 0,
        },
    )
    global _HEALTH_SEQ
    with _HEALTH_LOCK:
        _HEALTH_SEQ += 1
        seq = _HEALTH_SEQ
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        entry["kinds"].add(kind)
        if outcome == "ok":
            entry["attempts"] = int(entry["attempts"]) + 1
            entry["successes"] = int(entry["successes"]) + 1
            entry["last_success_at"] = now
            entry["last_success_seq"] = seq
            entry["last_items_kept"] = kept
        elif outcome == "skipped":
            # A skip is a policy decision, not a provider attempt: it must not
            # count against the success rate or imply the provider is failing.
            entry["skips"] = int(entry["skips"]) + 1
        else:
            entry["attempts"] = int(entry["attempts"]) + 1
            entry["failures"] = int(entry["failures"]) + 1
            entry["last_failure_at"] = now
            entry["last_failure_seq"] = seq
            entry["last_error_category"] = _classify_failure(detail)
            entry["last_error_detail"] = detail[:300]


def provider_health_snapshot() -> list[dict[str, Any]]:
    """Read-only copy of the ledger, sorted by provider name."""
    with _HEALTH_LOCK:
        rows = []
        for provider in sorted(_HEALTH):
            entry = _HEALTH[provider]
            attempts = int(entry["attempts"])
            successes = int(entry["successes"])
            if attempts == 0:
                state = "unknown"
            elif successes == 0:
                state = "failing"
            elif int(entry["last_failure_seq"]) > int(entry["last_success_seq"]):
                state = "degraded"
            else:
                state = "ok"
            rows.append(
                {
                    "provider": entry["provider"],
                    "kinds": sorted(entry["kinds"]),
                    "attempts": attempts,
                    "successes": successes,
                    "failures": int(entry["failures"]),
                    "skips": int(entry["skips"]),
                    "success_rate": round(successes / attempts, 3) if attempts else None,
                    "state": state,
                    "last_success_at": entry["last_success_at"],
                    "last_failure_at": entry["last_failure_at"],
                    "last_error_category": entry["last_error_category"],
                    "last_error_detail": entry["last_error_detail"],
                    "last_items_kept": int(entry["last_items_kept"]),
                }
            )
        return rows


def _chain_for(settings: Settings, kind: DiscoveryKind) -> tuple[str, ...]:
    raw = getattr(settings, _SETTINGS_ATTR[kind])
    names = tuple(part.strip() for part in raw.split(",") if part.strip())
    return names or DEFAULT_CHAINS[kind]


def _build_providers(settings: Settings, kind: DiscoveryKind) -> list[tuple[str, Any]]:
    chain = _chain_for(settings, kind)
    timeout = settings.discovery_timeout_seconds
    built: list[tuple[str, Any]] = []
    for position, name in enumerate(chain):
        cls = _PROVIDER_CLASSES.get(name)
        if cls is None:
            continue  # unknown name in config: skip, note the honesty at run time
        # The first configured provider runs fail-fast (no internal retries)
        # to bound its latency; other providers get one retry. All are still
        # queried concurrently and merged by run_discovery.
        # GDELT also gets a tighter timeout — its SSL handshakes were observed
        # hanging the full window while 429ing shared IPs.
        fail_fast = position == 0
        retries = 0 if fail_fast else 1
        if name == "google_news":
            built.append(
                (name, GoogleNewsProvider(kind=kind, timeout_seconds=timeout, retries=retries))
            )
        elif name == "gdelt":
            built.append((name, GDELTProvider(timeout_seconds=min(timeout, 8.0), retries=retries)))
        elif name == "reddit":
            built.append((name, RedditProvider(timeout_seconds=timeout, retries=retries)))
        elif name == "hackernews":
            built.append((name, HackerNewsProvider(timeout_seconds=timeout, retries=retries)))
        elif name == "wikipedia":
            built.append((name, WikipediaProvider(timeout_seconds=timeout, retries=retries)))
        elif name == "duckduckgo":
            built.append(
                (
                    name,
                    DuckDuckGoProvider(
                        engines=settings.discovery_ddgs_engines,
                        region=settings.discovery_region,
                        timeout_seconds=timeout,
                        retries=retries,
                    ),
                )
            )
        else:
            built.append((name, cls()))
    return built


#: Words shorter than this carry no topical signal for relevance filtering.
_MIN_TERM_LEN = 3
_STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "near",
        "from",
        "into",
        "find",
        "who",
        "are",
        "best",
        "cheap",
        "prices",
        "price",
        "in",
        "on",
        "of",
        "at",
        "to",
        "a",
        "an",
        "is",
        "was",
        "what",
        "which",
        "how",
        "does",
        "do",
        "sellers",
        "seller",
        "shops",
        "shop",
        "stores",
        "store",
        "sell",
        "selling",
    }
)


#: v9.7.5: greetings/tests/one-character input are NOT search topics. The
#: owner's 13:59 session showed "hello" being dutifully searched across five
#: engines and the news feed — unprofessional and a waste of the free APIs'
#: rate budgets. Such queries are refused BEFORE any provider call, with an
#: honest note telling the user what discover expects instead.
_TRIVIAL_QUERY = re.compile(
    r"^(?:"
    r"hello+|hi+|hey+|yo|sup|hola|greetings|salut|ciao"
    r"|good\s*(?:morning|afternoon|evening|day)"
    r"|thanks?(?:\s*you)?|thank\s*you|pls|please|ok(?:ay)?+|yes|no+"
    r"|tests?(?:ing)?|asdf+|qwerty+|lol+|\?{2,}"
    r")[!.?,\s]*$",
    re.IGNORECASE,
)


def _is_trivial_query(query: str) -> bool:
    """True when the query cannot identify any topic worth searching."""
    stripped = query.strip()
    if len(stripped) < 2 or not re.search(r"[a-zA-Z0-9\u00c0-\u024f\u0400-\u04ff]", stripped):
        return True
    return _TRIVIAL_QUERY.match(stripped) is not None


def _significant_terms(query: str) -> tuple[str, ...]:
    """The query words that actually identify the topic (len>2, no stopwords)."""
    return tuple(
        dict.fromkeys(
            word.lower()
            for word in re.findall(r"[a-zA-Z][a-zA-Z\-']{2,}", query)
            if word.lower() not in _STOPWORDS
        )
    )


def _relevance_floor(
    items: list[DiscoveryItem], query: str, kind: DiscoveryKind
) -> list[DiscoveryItem]:
    """v8.3 relevance guard for web/complaints results (trends are buckets).

    The owner's complaint: complaint/web search answered "find phone sellers
    in addis ababa" with unrelated tech stories (the HN fallback). A result
    must share at least one significant query term (title or snippet); when
    NOTHING passes, keep the provider's top 3 anyway but note it honestly —
    an empty-looking panel teaches the owner less than a labeled weak result.
    """
    if kind == "trends":
        return items
    terms = _significant_terms(query)
    if not terms:
        return items

    def _has_overlap(item: DiscoveryItem) -> bool:
        haystack = f"{item.title} {item.snippet}".lower()
        return any(term in haystack for term in terms)

    passing = [item for item in items if _has_overlap(item)]
    if passing:
        return passing
    return items[:3]


def _scrape_top_pages(
    settings: Settings,
    items: list[DiscoveryItem],
    *,
    fetcher: Callable[[str], Any] | None = None,
    wall_budget_seconds: float = 8.0,
) -> tuple[list[DiscoveryItem], tuple[str, ...]]:
    """v8.3: fetch the top N web results' REAL pages (title/prices/JSON-LD).

    The owner asked for actual website scraping, not just search snippets.
    Bounded: ``MP_DISCOVERY_SCRAPE_TOP`` pages, per-page timeout, per-page
    honest error lines. Failures degrade the item's scraped block, never the
    discovery route.

    v9.5: the fetches run in PARALLEL (bounded pool, one worker per page).
    The old sequential loop stacked per-page timeouts (3 pages x 12 s worst
    case = 36 s of wall clock on the request path); parallel fetches collapse
    that to roughly one page's timeout. Result order stays stable (results
    are zipped back onto the items by index, not completion order).
    """
    top = settings.discovery_scrape_top
    if top <= 0:
        return items, ()
    if fetcher is None:

        def fetcher(url: str) -> Any:  # noqa: ANN001 — closure over settings
            from marketpulse.infrastructure.discovery.scraper import fetch_page_smart

            return fetch_page_smart(url, renderer=settings.discovery_renderer)

    # Pick the first `top` URL-bearing items ONCE (stable order), fetch them
    # concurrently, and merge the snapshots back by identity.
    to_scrape: list[DiscoveryItem] = []
    for item in items:
        if len(to_scrape) >= top:
            break
        if item.url and item.url.startswith("http"):
            to_scrape.append(item)
    if not to_scrape:
        return items, ()

    scraped_notes: list[str] = []
    enriched: list[DiscoveryItem] = []

    # v9.7.6: NOT a context manager — same reason as the provider pool above:
    # `with ThreadPoolExecutor` JOINS hung fetch threads on exit and silently
    # re-added their full timeouts after the deadline had already fired.
    pool = ThreadPoolExecutor(max_workers=min(len(to_scrape), 6))
    future_to_item = {pool.submit(fetcher, item.url): item for item in to_scrape if item.url}
    # Outcomes: the fetched PageSnapshot, or the exception that replaced it
    # (wall-budget TimeoutError / any per-page failure). Typed explicitly so
    # the consumer branches below type-check on their real shapes.
    snapshot_by_id: dict[int, Exception | PageSnapshot] = {}
    try:
        # even parallel fetches are bounded — a page that hangs past the
        # scrape budget is skipped (item keeps its snippet; the run keeps moving)
        scrape_deadline = time.monotonic() + wall_budget_seconds
        for future, item in future_to_item.items():
            remaining = scrape_deadline - time.monotonic()
            if remaining <= 0:
                snapshot_by_id[id(item)] = TimeoutError("scrape wall budget exceeded")
                continue
            try:
                snapshot_by_id[id(item)] = future.result(timeout=remaining)
            except Exception as exc:  # noqa: BLE001 — a bad page must never 500
                snapshot_by_id[id(item)] = exc
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    for item in items:
        outcome = snapshot_by_id.get(id(item))
        if outcome is None:
            enriched.append(item)
        elif isinstance(outcome, Exception):
            scraped_notes.append(f"scrape {item.url}: {type(outcome).__name__}")
            enriched.append(item)
        else:
            snapshot = outcome
            extra = {**item.extra, "scraped": snapshot.to_dict()}
            enriched.append(dataclasses.replace(item, extra=extra))
            if snapshot.error:
                scraped_notes.append(f"scrape {item.url}: {snapshot.error}")
            else:
                prices = f", prices {list(snapshot.prices)[:3]}" if snapshot.prices else ""
                scraped_notes.append(f"scraped {item.url}: '{snapshot.title[:60]}'{prices}")
    return enriched, tuple(scraped_notes)


def _cache_get(key: tuple[str, str, str, int], now: float, ttl: float) -> DiscoveryRun | None:
    with _CACHE_LOCK:
        hit = _CACHE.get(key)
        if hit is not None and (now - hit[0]) < ttl:
            return hit[1]
        if hit is not None:
            _CACHE.pop(key, None)
    return None


def _cache_put(key: tuple[str, str, str, int], run: DiscoveryRun, now: float, ttl: float) -> None:
    with _CACHE_LOCK:
        if len(_CACHE) > 256:  # bounded: drop the oldest half
            for stale_key in sorted(_CACHE, key=lambda k: _CACHE[k][0])[:128]:
                _CACHE.pop(stale_key, None)
        _CACHE[key] = (now, run)


def _has_citable_url(item: DiscoveryItem) -> bool:
    """A discovery record without a public HTTP(S) source cannot be evidence."""
    if not item.url:
        return False
    try:
        parsed = urlsplit(item.url)
    except ValueError:
        return False
    return (
        parsed.scheme in {"http", "https"}
        and bool(parsed.hostname)
        and parsed.username is None
        and parsed.password is None
    )


def _deduplicate(items: Sequence[DiscoveryItem], *, limit: int) -> list[DiscoveryItem]:
    """Keep the first grounded copy of each URL/title without losing provider order."""
    seen: set[str] = set()
    unique: list[DiscoveryItem] = []
    for item in items:
        url_key = (item.url or "").strip().rstrip("/").casefold()
        title_key = re.sub(r"\s+", " ", item.title).strip().casefold()
        key = f"url:{url_key}" if url_key else f"title:{title_key}"
        if not key.removeprefix("url:").removeprefix("title:") or key in seen:
            continue
        seen.add(key)
        unique.append(item)
        if len(unique) >= limit:
            break
    return unique


def run_discovery(
    settings: Settings,
    kind: DiscoveryKind,
    query: str,
    *,
    limit: int = 10,
    geography: str = "US",
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    wall_budget_seconds: float | None = None,
) -> DiscoveryRun:
    """Query every configured provider and merge independently successful results.

    Provider outcomes and merged results are cached per (kind, query, geography,
    limit) for the configured TTL so tab-switching does not re-hit the free APIs.

    v9.7.6: the run is bounded by ``wall_budget_seconds`` (default: the
    ``discovery_wall_budget_seconds`` setting, 8 s). Providers that have not
    answered when the budget ends are skipped for this request with an honest
    note — the evidence that DID arrive is returned instead of the whole run
    timing out at the client.
    """
    # v9.7.5: refuse greetings/tests BEFORE any provider call or caching —
    # searching "hello" across five engines serves noise and burns rate budget.
    if _is_trivial_query(query):
        for name in _chain_for(settings, kind):
            _record_health(
                name, kind, "skipped", f"query '{query.strip()[:60]}' is not a searchable topic"
            )
        return DiscoveryRun(
            query=query,
            kind=kind,
            items=(),
            served_by=None,
            attempted=(),
            notes=(
                f"'{query.strip()[:60]}' is not a searchable topic. Enter a product, "
                "category, competitor, or market question — for example "
                "'laptop battery complaints' or 'gaming laptops in Addis Ababa'.",
            ),
        )
    ttl = settings.discovery_cache_seconds
    key = (kind, query.strip().lower(), geography.upper(), limit)
    cached = _cache_get(key, clock(), ttl)
    if cached is not None:
        return cached
    if not settings.discovery_enabled:
        for name in _chain_for(settings, kind):
            _record_health(name, kind, "skipped", "discovery disabled by configuration")
        return DiscoveryRun(
            query=query,
            kind=kind,
            items=(),
            served_by=None,
            attempted=(),
            notes=("discovery is disabled by configuration (MP_DISCOVERY_ENABLED=false)",),
        )

    providers = _build_providers(settings, kind)
    attempted = [name for name, _ in providers]
    notes: list[str] = []
    successful: list[str] = []
    collected: list[DiscoveryItem] = []
    # v9.7.6: per-provider buckets, merged in CONFIGURED order at the end —
    # preferred providers keep precedence even when a slower one finishes first.
    bucket_by_name: dict[str, list[DiscoveryItem]] = {}
    wall_budget = max(
        1.0,
        float(
            settings.discovery_wall_budget_seconds
            if wall_budget_seconds is None
            else wall_budget_seconds
        ),
    )

    def fetch_one(provider: Any) -> list[DiscoveryItem]:
        items: list[DiscoveryItem] = provider.fetch(query, limit=limit, geography=geography)
        return items

    if providers:
        # v9.5: every configured provider gets its own worker (capped at 8).
        # The old min(4, ...) cap serialized a 3-provider web chain onto fewer
        # threads than engines; with the per-provider rate limiter now
        # per-provider (providers.py), all engines genuinely fan out.
        #
        # v9.7.6: the old loop consumed futures in configured order with NO
        # deadline — the whole run waited for the SLOWEST provider × retries
        # (the owner's frontend aborted at 10 s and showed "API failure" while
        # Google News had already answered in ~1-2 s). Now: consume futures as
        # they COMPLETE under a hard wall budget; when the budget ends, cancel
        # what is still pending and note it honestly. Fast providers' evidence
        # is never hostage to a hanging one.
        started_at = clock()
        deadline = started_at + wall_budget
        # v9.7.6: NOT a context manager — `with ThreadPoolExecutor` JOINS the
        # worker threads on exit, so the run waited for hung providers even
        # after the deadline fired (measured live: 24.1 s against an 8 s
        # budget). shutdown(wait=False, cancel_futures=True) abandons the
        # stragglers instead; each one is still bounded by its own provider
        # timeouts and its result is simply discarded.
        pool = ThreadPoolExecutor(max_workers=min(8, len(providers)))
        future_by_provider = {
            pool.submit(fetch_one, provider): (name, provider) for name, provider in providers
        }
        try:
            pending = set(future_by_provider)
            while pending:
                remaining = deadline - clock()
                if remaining <= 0:
                    break
                done, pending = concurrent.futures.wait(
                    pending, timeout=remaining, return_when=concurrent.futures.FIRST_COMPLETED
                )
                for future in done:
                    name, _provider = future_by_provider[future]
                    try:
                        raw_items = future.result()
                    except ProviderUnavailable as exc:
                        notes.append(f"{name} (query '{query}'): {exc}")
                        _record_health(name, kind, "failed", str(exc))
                        continue
                    except Exception as exc:  # a provider bug must never 500 the route
                        notes.append(f"{name} (query '{query}'): unexpected {type(exc).__name__}")
                        _record_health(
                            name, kind, "failed", f"unexpected {type(exc).__name__}: {exc}"
                        )
                        continue

                    if not raw_items:
                        notes.append(f"{name}: returned no results for this query")
                        _record_health(name, kind, "failed", "returned no results")
                        continue

                    relevant = _relevance_floor(list(raw_items), query, kind)
                    if len(relevant) != len(raw_items):
                        dropped = len(raw_items) - len(relevant)
                        notes.append(
                            f"{name}: dropped {dropped} result(s) that share no "
                            "significant term with the query (relevance floor)"
                        )
                    kept = [item for item in relevant if _has_citable_url(item)]
                    if len(kept) != len(relevant):
                        notes.append(
                            f"{name}: excluded {len(relevant) - len(kept)} result(s) without a "
                            "usable public HTTP(S) citation URL"
                        )
                    if kept:
                        successful.append(name)
                        bucket_by_name[name] = kept
                    _record_health(
                        name,
                        kind,
                        "ok" if kept else "failed",
                        "" if kept else "all results filtered (relevance/URL floor)",
                        items=len(raw_items),
                        kept=len(kept),
                    )
                    notes.append(
                        f"{name} (query '{query}'): {len(raw_items)} raw result(s), "
                        f"{len(kept)} citable result(s) retained"
                    )
            if pending:
                # v9.7.6: honest partial-result note — the still-running providers
                # are named; their worker threads are abandoned (bounded by each
                # provider's own timeouts) but the caller already gets the
                # evidence that arrived.
                still_pending = [future_by_provider[f][0] for f in pending]
                waited = round(clock() - started_at, 1)
                notes.append(
                    f"partial results returned after {waited}s time budget: "
                    + ", ".join(still_pending)
                    + " did not answer in time and were skipped for this request"
                )
                for name in still_pending:
                    _record_health(
                        name, kind, "failed", f"did not answer within {wall_budget}s wall budget"
                    )
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    for name in attempted:  # configured order: preferred providers keep precedence
        collected.extend(bucket_by_name.get(name, []))

    merged = _deduplicate(collected, limit=limit)
    scrape_notes: tuple[str, ...] = ()
    if kind == "web" and merged:
        # v9.7.6: scraping is ENRICHMENT, not core evidence — a fixed 4 s
        # parallel budget keeps the whole web run ~12 s worst case, far under
        # the frontend's 30 s discovery deadline.
        merged, scrape_notes = _scrape_top_pages(settings, merged, wall_budget_seconds=4.0)
        notes.extend(scrape_notes)

    run = DiscoveryRun(
        query=query,
        kind=kind,
        items=tuple(merged),
        served_by=", ".join(successful) if successful else None,
        attempted=tuple(attempted),
        notes=tuple(notes) or ("no providers configured",),
    )
    # Cache successful merged evidence for the normal TTL; degraded runs only
    # briefly, so a temporary outage does not stick in the UI.
    _cache_put(key, run, clock(), ttl if merged else min(ttl, 30.0))
    return run


class DiscoverySearchProviderAdapter:
    """Maps the free discovery chain onto §8.6's ``SearchProvider`` port.

    The competitor-discovery workflow (Phase 7) asks for candidate businesses;
    a web search answers with pages. The adapter builds a market-shaped query
    from the guided request fields, runs the chain, and packages each result as
    a proposal with its evidence — the workflow's verification stage does the
    rest (SSRF/robots-checked inspection, dedupe, owner approval).
    """

    name = "discovery_chain"

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def search(
        self,
        *,
        market: str | None,
        business_type: str | None,
        category_slugs: Sequence[str],
        query: str | None,
        limit: int,
    ) -> list[CandidateProposal]:
        parts = [query or ""]
        if business_type:
            parts.append(business_type)
        if category_slugs:
            parts.append(" ".join(category_slugs))
        if market:
            parts.append(f"in {market}")
        search_query = " ".join(part for part in parts if part).strip()
        run = run_discovery(self._settings, "web", search_query or "competitors", limit=limit)
        proposals: list[CandidateProposal] = []
        for item in run.items:
            evidence: dict[str, Any] = {
                "source": item.source_name,
                "snippet": item.snippet,
                "discovery_query": search_query,
                "evidence_url": item.url,
                "result_title": item.title,
                "published_at": item.published_at.isoformat() if item.published_at else None,
                # v9.6: which engines contributed to this run (multi-engine
                # transparency: the owner asked to SEE tools working together).
                "served_by": run.served_by,
                "engines_attempted": list(run.attempted),
            }
            # v8.3: the REAL-PAGE snapshot (title/site/prices) rides with the
            # candidate so the owner sees what the site actually says.
            if item.extra.get("scraped"):
                evidence["scraped"] = item.extra["scraped"]
            proposals.append(
                CandidateProposal(
                    name=item.title[:120],
                    url=item.url,
                    market=market,
                    category_slug=category_slugs[0] if category_slugs else None,
                    evidence=evidence,
                    unresolved_questions=(
                        "Is this actually a competitor business "
                        "(search results can be articles or reviews)?",
                    ),
                )
            )
        return proposals


__all__ = [
    "DEFAULT_CHAINS",
    "DiscoveryItem",
    "DiscoveryRun",
    "DiscoverySearchProviderAdapter",
    "run_discovery",
]
