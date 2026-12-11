"""Secure real-page scraper for competitor discovery.

Search-result URLs are untrusted input. This module extracts titles, metadata,
JSON-LD product data and candidate prices only after fetching through the shared
PublicHttpFetcher policy (SSRF checks, pinned DNS, redirect revalidation, robots,
content-type and response budgets). Browser rendering is disabled until a
network-isolated egress boundary is available.
"""

from __future__ import annotations

import contextlib
import json
import re
from dataclasses import dataclass, field
from functools import lru_cache
from html.parser import HTMLParser
from typing import Any

from marketpulse.domain.web_collection import WebCollectPolicy
from marketpulse.infrastructure.connectors.http_fetcher import PublicHttpFetcher

#: Price candidates: symbol-first or code-first, flexible thousands/decimals.
_PRICE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?:[$€£₦₹]|R\$|ETB|USD|EUR|GBP|KES|NGN|ZAR|BRL|AED|SAR|TRY)"
        r"\s?\d[\d.,]*(?:\.\d{1,2})?",
        re.IGNORECASE,
    ),
    re.compile(r"\d[\d.,]*\s?(?:ETB|USD|EUR|GBP|KES|NGN|ZAR|BRL|AED|SAR|TRY|birr)", re.IGNORECASE),
    re.compile(r"\b(?:price|now|from)[:\s]{1,6}\d[\d.,]*(?:\.\d{1,2})?", re.IGNORECASE),
)

_TEXT_SKIP = {"script", "style", "noscript", "svg", "head"}
_META_WANTED = {
    "og:title": "og_title",
    "og:site_name": "site_name",
    "og:description": "og_description",
    "description": "description",
}
_MAX_EXCERPT = 1500
_MAX_TEXT = 60_000


@dataclass(frozen=True, slots=True)
class PageSnapshot:
    """What a real competitor page looks like when we actually fetch it."""

    url: str
    status: int
    title: str = ""
    site_name: str = ""
    description: str = ""
    prices: tuple[str, ...] = field(default_factory=tuple)
    json_ld_products: tuple[dict[str, Any], ...] = field(default_factory=tuple)
    excerpt: str = ""
    renderer: str = "http"
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "status": self.status,
            "title": self.title,
            "site_name": self.site_name,
            "description": self.description,
            "prices": list(self.prices),
            "json_ld_products": list(self.json_ld_products),
            "excerpt": self.excerpt,
            "renderer": self.renderer,
            "error": self.error,
        }


class _PageParser(HTMLParser):
    """Collect title/meta/text/JSON-LD with the stdlib parser (no new deps)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title_parts: list[str] = []
        self.in_title = 0
        self.meta: dict[str, str] = {}
        self.json_ld_blocks: list[str] = []
        self.in_json_ld = 0
        self._skip_depth = 0
        self.text_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag == "script":
            entry = dict(attrs)
            if (entry.get("type") or "").lower() == "application/ld+json":
                self.in_json_ld += 1
            else:
                self._skip_depth += 1
            return
        if tag in _TEXT_SKIP:
            self._skip_depth += 1
            return
        if tag == "title":
            self.in_title += 1
        elif tag == "meta":
            entry = dict(attrs)
            key = entry.get("property") or entry.get("name") or ""
            content = entry.get("content") or ""
            if key.lower() in _META_WANTED and content:
                self.meta.setdefault(_META_WANTED[key.lower()], content.strip()[:400])

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag == "script":
            if self.in_json_ld:
                self.in_json_ld -= 1
            elif self._skip_depth:
                self._skip_depth -= 1
        elif tag in _TEXT_SKIP and self._skip_depth:
            self._skip_depth -= 1
        elif tag == "title" and self.in_title:
            self.in_title -= 1

    def handle_data(self, data: str) -> None:
        if self.in_title:
            self.title_parts.append(data)
        elif self.in_json_ld:
            self.json_ld_blocks.append(data)
        elif not self._skip_depth:
            stripped = data.strip()
            if stripped:
                self.text_parts.append(stripped)
                if sum(len(t) for t in self.text_parts) > _MAX_TEXT:
                    self.text_parts = self.text_parts[:400]


def _walk_json_ld(node: Any, products: list[dict[str, Any]]) -> None:
    """Depth-first walk for Product/Offer shapes (list-tolerant, @graph too)."""
    if isinstance(node, list):
        for child in node:
            _walk_json_ld(child, products)
        return
    if not isinstance(node, dict):
        return
    types = node.get("@type")
    types = [types] if isinstance(types, str) else (types or [])
    if any(t in ("Product", "Offer", "OfferCatalog", "ItemList") for t in types):
        offers_node = node.get("offers")
        offers: dict[str, Any] = offers_node if isinstance(offers_node, dict) else {}
        products.append(
            {
                "name": node.get("name"),
                "price": node.get("price") or node.get("lowPrice") or offers.get("price"),
                "priceCurrency": node.get("priceCurrency") or offers.get("priceCurrency"),
                "availability": node.get("availability"),
            }
        )
    for key in ("@graph", "itemListElement", "offers", "about"):
        if key in node:
            _walk_json_ld(node[key], products)


def extract_snapshot(
    url: str, html: str, *, status: int = 200, renderer: str = "http"
) -> PageSnapshot:
    """Parse fetched HTML into a PageSnapshot (pure, unit-testable)."""
    parser = _PageParser()
    with contextlib.suppress(Exception):  # malformed HTML must not kill the scrape
        parser.feed(html)
    title = ("".join(parser.title_parts)).strip() or parser.meta.get("og_title", "")
    text = " ".join(parser.text_parts)
    prices: list[str] = []
    for match in _PRICE_PATTERNS[0].finditer(text):
        prices.append(match.group(0).strip())
    for pattern in _PRICE_PATTERNS[1:]:
        for match in pattern.finditer(text):
            prices.append(match.group(0).strip())
    # de-duplicate, keep order, cap at 8
    seen: set[str] = set()
    unique_prices: list[str] = []
    for price in prices:
        if price not in seen:
            seen.add(price)
            unique_prices.append(price)
    products: list[dict[str, Any]] = []
    for block in parser.json_ld_blocks:
        try:
            _walk_json_ld(json.loads(block), products)
        except (json.JSONDecodeError, ValueError):
            continue
    products = [p for p in products if p.get("price") or p.get("name")][:5]
    return PageSnapshot(
        url=url,
        status=status,
        title=title[:300],
        site_name=parser.meta.get("site_name", ""),
        description=(parser.meta.get("og_description") or parser.meta.get("description") or "")[
            :400
        ],
        prices=tuple(unique_prices[:8]),
        json_ld_products=tuple(products),
        excerpt=text[:_MAX_EXCERPT],
        renderer=renderer,
    )


def _decode(payload: bytes) -> str:
    for charset in ("utf-8", "windows-1252"):
        try:
            return payload.decode(charset)
        except UnicodeDecodeError:
            continue
    return payload.decode("utf-8", "ignore")


@lru_cache(maxsize=4)
def _discovery_fetcher(timeout_seconds: float) -> PublicHttpFetcher:
    """Reuse robots and per-domain pacing state across discovery page requests."""
    policy = WebCollectPolicy(
        max_pages=1,
        max_bytes_per_page=10 * 1024 * 1024,
        timeout_seconds=timeout_seconds,
        max_redirects=3,
        user_agent="MarketPulseAI/1.0 (+public market research; respects robots.txt)",
    )
    return PublicHttpFetcher(policy)


def fetch_page_snapshot(url: str, *, timeout_seconds: float = 12.0) -> PageSnapshot:
    """Fetch one public page through the shared SSRF/robots enforcement boundary.

    Discovery results are untrusted URLs. They must use the same DNS pinning,
    per-redirect destination validation, robots policy, content-type gate and
    byte/timeout budgets as owner-approved website collection.
    """
    try:
        outcome = _discovery_fetcher(timeout_seconds).fetch(url)
    except Exception as exc:  # noqa: BLE001 - report each failed result honestly
        return PageSnapshot(
            url=url,
            status=0,
            renderer="http-secure",
            error=f"{type(exc).__name__}: {str(exc)[:160]}",
        )
    return extract_snapshot(
        outcome.final_url, _decode(outcome.body), status=outcome.status, renderer="http-secure"
    )


def fetch_page_smart(
    url: str, *, renderer: str = "http", timeout_seconds: float = 12.0
) -> PageSnapshot:
    """Fetch discovery results with the shared public-URL security policy.

    Browser rendering is intentionally disabled here. The former optional
    Playwright renderer did not enforce the same DNS, redirect, robots and
    subresource restrictions as PublicHttpFetcher. It must not be re-enabled
    until it runs behind an enforced egress boundary.
    """
    _ = renderer  # retained for configuration/API compatibility
    return fetch_page_snapshot(url, timeout_seconds=timeout_seconds)
