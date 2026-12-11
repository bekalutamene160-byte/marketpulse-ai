"""v8.3 discovery tests: relevance floor, real-page scraping, exact queries.

The owner's live complaint had three parts, all reproduced and pinned here:
1. web/complaints chains answered market questions with irrelevant fallback
   results (HN stories for "phone sellers in addis ababa") — the relevance
   floor now drops results that share no significant query term;
2. the UI never showed WHAT was searched — every note now carries the exact
   query string per provider;
3. competitor research returned snippets only — the web chain now scrapes the
   top N results' real pages (title/prices/JSON-LD) into item.extra["scraped"],
   with per-page honest errors.
"""

from __future__ import annotations

import pytest

from marketpulse.config import Settings
from marketpulse.infrastructure.discovery.base import DiscoveryItem
from marketpulse.infrastructure.discovery.registry import (
    _relevance_floor,
    _scrape_top_pages,
    _significant_terms,
    run_discovery,
)
from marketpulse.infrastructure.discovery.scraper import PageSnapshot, extract_snapshot


@pytest.fixture()
def scrape_settings() -> Settings:
    return Settings(_env_file=None, discovery_cache_seconds=1, discovery_scrape_top=2)


def test_significant_terms_drop_stopwords() -> None:
    terms = _significant_terms("Find phone sellers in Addis Ababa")
    assert "phone" in terms and "ababa" in terms and "addis" in terms
    assert "find" not in terms and "sellers" not in terms


def test_relevance_floor_drops_off_topic() -> None:
    query = "phone sellers in addis ababa"
    items = [
        DiscoveryItem(
            title="Mobile Phones in Addis Ababa for sale",
            url="https://jiji.example/a",
            snippet="phones",
            source_name="DuckDuckGo",
        ),
        DiscoveryItem(
            title="Why dark mode matters",
            url="https://hn.example/b",
            snippet="dev ergonomics",
            source_name="Hacker News",
        ),
        DiscoveryItem(
            title="Addis phone market guide", url=None, snippet="shopping", source_name="DuckDuckGo"
        ),
    ]
    kept = _relevance_floor(items, query, "web")
    assert [i.title for i in kept] == [items[0].title, items[2].title]


def test_relevance_floor_keeps_weak_results_labeled() -> None:
    """A healthy provider with zero overlap keeps its top 3, never empties."""
    items = [
        DiscoveryItem(title=f"Unrelated {i}", url=None, snippet="nothing", source_name="HN")
        for i in range(5)
    ]
    kept = _relevance_floor(items, "phone sellers in addis ababa", "complaints")
    assert len(kept) == 3


def test_relevance_floor_spares_trend_buckets() -> None:
    items = [
        DiscoveryItem(
            title="News coverage week",
            url=None,
            snippet="3 articles",
            source_name="Google News",
            extra={"value": 3},
        )
    ]
    assert _relevance_floor(items, "laptop price trends", "trends") == items


def _fake_fetcher(url: str) -> PageSnapshot:
    return PageSnapshot(
        url=url,
        status=200,
        title=f"Real page of {url}",
        site_name="example",
        prices=("ETB 12,999",),
        excerpt="real competitor content",
    )


def test_scrape_top_pages_attaches_real_snapshots(scrape_settings: Settings) -> None:
    items = [
        DiscoveryItem(
            title=f"Shop {i}",
            url=f"https://shop{i}.example/page",
            snippet="",
            source_name="DuckDuckGo",
        )
        for i in range(4)
    ]
    enriched, notes = _scrape_top_pages(scrape_settings, items, fetcher=_fake_fetcher)
    assert len(notes) == 2  # bounded by discovery_scrape_top
    scraped_first = enriched[0].extra["scraped"]
    assert scraped_first["title"] == "Real page of https://shop0.example/page"
    assert scraped_first["prices"] == ["ETB 12,999"]
    assert enriched[3].extra == {}  # beyond the cap: untouched


def test_scrape_failure_is_honest_not_fatal(scrape_settings: Settings) -> None:
    def failing_fetcher(url: str) -> PageSnapshot:
        raise RuntimeError("boom")

    items = [DiscoveryItem(title="Shop", url="https://shop.example/p", snippet="", source_name="D")]
    enriched, notes = _scrape_top_pages(scrape_settings, items, fetcher=failing_fetcher)
    assert "scraped" not in enriched[0].extra
    assert "RuntimeError" in notes[0]


def test_zero_scrape_config_leaves_items_untouched() -> None:
    settings = Settings(_env_file=None, discovery_cache_seconds=1, discovery_scrape_top=0)
    items = [DiscoveryItem(title="S", url="https://x.example", snippet="", source_name="D")]
    called = []

    def fetcher(url: str) -> PageSnapshot:
        called.append(url)
        return PageSnapshot(url=url, status=200)

    enriched, notes = _scrape_top_pages(settings, items, fetcher=fetcher)
    assert called == [] and notes == tuple() and enriched[0].extra == {}


def test_extract_snapshot_pulls_prices_and_json_ld() -> None:
    html = """
    <html><head><title>Phone Shop</title>
    <meta property="og:site_name" content="Zemed">
    <script type="application/ld+json">{"@type":"Product","name":"NexaBook","price":"999.00","priceCurrency":"ETB"}</script>
    </head><body><p>Our flagship phone now ETB 34,500 only. Old price USD 45.</p></body></html>
    """
    snap = extract_snapshot("https://shop.example", html)
    assert snap.title == "Phone Shop"
    assert snap.site_name == "Zemed"
    assert any("ETB 34,500" in p for p in snap.prices)
    assert any("999.00" in str(p.get("price")) for p in snap.json_ld_products)


def test_run_notes_carry_the_exact_query(monkeypatch: pytest.MonkeyPatch) -> None:
    import marketpulse.infrastructure.discovery.registry as reg

    class _P:
        name = "fake"
        kind = "web"

        def fetch(self, query, *, limit, geography):
            return [
                DiscoveryItem(
                    title="A phone shop",
                    url="https://phone-shop.example",
                    snippet="phones in addis ababa",
                    source_name="Fake",
                )
            ]

    monkeypatch.setattr(reg, "_build_providers", lambda settings, kind: [("fake", _P())])
    reg._CACHE.clear()
    settings = Settings(_env_file=None, discovery_cache_seconds=1, discovery_scrape_top=0)
    run = run_discovery(settings, "web", "phone sellers in addis ababa", limit=5)
    assert any(
        "query 'phone sellers in addis ababa'): 1 raw result(s), 1 citable result(s) retained"
        in note
        for note in run.notes
    )


def test_discovery_scraper_uses_shared_public_http_fetcher(monkeypatch: pytest.MonkeyPatch) -> None:
    import marketpulse.infrastructure.discovery.scraper as scraper

    calls: list[tuple[str, object]] = []

    class _Fetcher:
        def __init__(self, policy):
            calls.append(("policy", policy))

        def fetch(self, url: str):
            calls.append(("fetch", url))
            return type(
                "Outcome",
                (),
                {
                    "final_url": "https://shop.example/final",
                    "status": 200,
                    "body": b"<html><head><title>Secure Shop</title></head><body>ETB 100</body></html>",
                },
            )()

    scraper._discovery_fetcher.cache_clear()
    monkeypatch.setattr(scraper, "PublicHttpFetcher", _Fetcher)
    snapshot = scraper.fetch_page_smart(
        "https://search-result.example/redirect", renderer="playwright"
    )

    assert calls[0][0] == "policy"
    assert calls[1] == ("fetch", "https://search-result.example/redirect")
    assert snapshot.url == "https://shop.example/final"
    assert snapshot.renderer == "http-secure"
    assert snapshot.title == "Secure Shop"
    scraper._discovery_fetcher.cache_clear()


def test_discovery_scraper_reports_policy_denial_without_fetching(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import marketpulse.infrastructure.discovery.scraper as scraper

    class _Fetcher:
        def __init__(self, policy):
            pass

        def fetch(self, url: str):
            raise ValueError("private destination blocked")

    scraper._discovery_fetcher.cache_clear()
    monkeypatch.setattr(scraper, "PublicHttpFetcher", _Fetcher)
    snapshot = scraper.fetch_page_snapshot("http://127.0.0.1/admin")
    scraper._discovery_fetcher.cache_clear()
    assert snapshot.status == 0
    assert "private destination blocked" in (snapshot.error or "")


def test_competitor_proposal_preserves_public_result_citation_and_date(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import date

    import marketpulse.infrastructure.discovery.registry as registry
    from marketpulse.infrastructure.discovery.base import DiscoveryRun

    item = DiscoveryItem(
        title="Addis Laptop Retailer",
        url="https://retailer.example/about",
        snippet="Public page describing a laptop retailer in Addis Ababa.",
        source_name="DuckDuckGo",
        published_at=date(2026, 11, 20),
    )
    run = DiscoveryRun(
        query="laptop retailers in Addis Ababa",
        kind="web",
        items=(item,),
        served_by="DuckDuckGo",
        attempted=("DuckDuckGo",),
        notes=(),
    )
    monkeypatch.setattr(registry, "run_discovery", lambda *args, **kwargs: run)
    adapter = registry.DiscoverySearchProviderAdapter(Settings(_env_file=None))
    proposals = adapter.search(
        market="Addis Ababa",
        business_type=None,
        category_slugs=("laptops",),
        query="laptop retailers",
        limit=5,
    )
    assert len(proposals) == 1
    assert proposals[0].evidence["evidence_url"] == item.url
    assert proposals[0].evidence["result_title"] == item.title
    assert proposals[0].evidence["published_at"] == "2026-11-20"
