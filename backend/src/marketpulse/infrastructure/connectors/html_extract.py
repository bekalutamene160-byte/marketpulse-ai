"""Static-HTML field extraction (Phase 6, blueprint 8.2 step 5 + 8.5).

Pure, deterministic, stdlib-only (``html.parser``): a parsed page in, honest
extracted fields out. This module NEVER fetches — the fetcher hands it bytes —
and NEVER persists — the connector normalizes through the shared contract and
the central services persist. Extraction is heuristic by nature, so the
capability report (8.2) decides what is ``verified`` (structured JSON-LD was
found) versus ``not_verified`` (fallback heuristics only) versus ``unknown``
(nothing found). Every record carries the extractor version so a later parser
improvement never retroactively changes old observations' provenance (7.3).

Priority order per field (most trustworthy first):

1. JSON-LD ``Product``/``Offer`` blocks (schema.org) — structured, typed data.
2. ``<meta property="product:price:amount" ...>`` / ``og:title`` hints.
3. Price-classed elements (``class``/``id`` containing "price") with a numeric
   first line, currency inferred from a symbol or ISO code in the text.
4. Nothing -> ``None``. Absence is reported, never guessed.
"""

from __future__ import annotations

import json
import re
from decimal import Decimal
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin, urlsplit

from marketpulse.domain.normalization import parse_price
from marketpulse.domain.web_collection import ExtractedPage, ExtractedProduct

#: Recorded on every extracted record (7.3: parser/extractor version).
EXTRACTOR_VERSION = "web-jsonld-v1"

#: schema.org ItemAvailability -> the controlled states of blueprint 9.3.
_AVAILABILITY_MAP = {
    "instock": "in_stock",
    "instoreonly": "in_stock",
    "limitedavailability": "limited",
    "preorder": "preorder",
    "outofstock": "out_of_stock",
    "soldout": "out_of_stock",
    "discontinued": "out_of_stock",
}

#: Currency symbol -> ISO 4217 (fallback when the page shows no code).
_SYMBOL_CURRENCY = {
    "$": "USD",
    "€": "EUR",
    "£": "GBP",
    "¥": "JPY",
    "₹": "INR",
    "₦": "NGN",
    "₱": "PHP",
    "₩": "KRW",
}

_ISO_CODE = re.compile(r"\b([A-Z]{3})\b")
_SCRIPT_LABEL = re.compile(r"[\w:.-]*script", re.IGNORECASE)
_NUMBER_START = re.compile(r"[\d]")


def extract_page(html: str, *, base_url: str) -> ExtractedPage:
    """Parse one HTML document into title/links/JSON-LD products/hints."""
    parser = _PageParser(base_url=base_url)
    try:
        parser.feed(html)
        parser.close()
    except Exception:  # noqa: S110 - best-effort by design (see comment above)
        pass
    products = _products_from_jsonld(parser.jsonld_blocks, base_url=base_url)
    if not products and parser.meta_price is not None:
        products = _products_from_meta(parser, base_url=base_url)
    return ExtractedPage(
        url=base_url,
        title=parser.title or parser.first_h1,
        links=tuple(parser.links),
        products=tuple(products),
        price_hints=tuple(parser.price_texts[:10]),
    )


# --- JSON-LD walk -----------------------------------------------------------


def _products_from_jsonld(blocks: list[str], *, base_url: str) -> list[ExtractedProduct]:
    found: list[ExtractedProduct] = []
    for block in blocks:
        try:
            data = json.loads(block)
        except (ValueError, TypeError):
            continue  # a broken block is skipped; other blocks still count
        for node in _walk_product_nodes(data):
            product = _product_from_node(node, base_url=base_url)
            if product is not None:
                found.append(product)
    return found


def _walk_product_nodes(data: Any) -> list[dict[str, Any]]:
    """Collect every dict node whose @type names a product (or product group)."""
    wanted = {"product", "productgroup", "individualproduct"}
    nodes: list[dict[str, Any]] = []
    if isinstance(data, dict):
        types = data.get("@type")
        type_names = {types} if isinstance(types, str) else set(types or [])
        if any(str(name).lower() in wanted for name in type_names):
            nodes.append(data)
        for value in data.values():
            nodes.extend(_walk_product_nodes(value))
    elif isinstance(data, list):
        for item in data:
            nodes.extend(_walk_product_nodes(item))
    return nodes


def _product_from_node(node: dict[str, Any], *, base_url: str) -> ExtractedProduct | None:
    """One schema.org Product dict -> ExtractedProduct (offers are read too)."""
    title = _as_text(node.get("name"))
    brand = _as_text(node.get("brand")) or _brand_name(node.get("brand"))
    model = _as_text(node.get("model")) or _as_text(node.get("mpn"))
    external = (
        _as_text(node.get("sku"))
        or _as_text(node.get("gtin13"))
        or _as_text(node.get("gtin"))
        or _as_text(node.get("mpn"))
    )
    url = _as_text(node.get("url")) or _as_text(node.get("@id"))
    if url:
        url = urljoin(base_url, url)
    offers = node.get("offers")
    price: Decimal | None = None
    price_text: str | None = None
    currency: str | None = None
    availability: str | None = None
    offer_url: str | None = None
    for offer in _iter_offers(offers):
        raw_price = offer.get("price")
        if price is None and raw_price is not None:
            price = parse_price(raw_price)
            price_text = str(raw_price)
            currency = _as_text(offer.get("priceCurrency")) or currency
        if availability is None:
            availability = _map_availability(offer.get("availability"))
        if offer_url is None:
            raw_offer_url = _as_text(offer.get("url"))
            if raw_offer_url:
                offer_url = urljoin(base_url, raw_offer_url)
    if price_text and currency is None:
        currency = infer_currency(price_text)
    if title is None and price is None:
        return None  # neither a name nor a price: not a usable record
    return ExtractedProduct(
        title=title,
        brand=brand,
        model=model,
        price=price,
        price_text=price_text,
        currency=(currency.upper() if currency and len(currency) == 3 else currency),
        availability=availability,
        external_id=external,
        url=url or offer_url,
        attributes=_additional_properties(node.get("additionalProperty")),
        source="jsonld",
    )


def _additional_properties(raw: Any) -> dict[str, Any]:
    """schema.org ``additionalProperty`` -> the category-attributes dict.

    ``PropertyValue`` nodes map ``name -> value``; plain dicts and lists are
    tolerated. Unknown page-specific properties flow through VERBATIM: the
    central schema validation decides whether each name is a known category
    attribute, so extraction never silently renames or drops data.
    """
    out: dict[str, Any] = {}
    if isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, list):
        return out
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        name = _as_text(entry.get("name"))
        value = entry.get("value")
        if name and value is not None:
            text = _as_text(value)
            if text is not None:
                out[name] = text
    return out


def _iter_offers(offers: Any) -> list[dict[str, Any]]:
    """Offers may be a dict, a list, or nested AggregateOffers; flatten safely."""
    out: list[dict[str, Any]] = []
    if isinstance(offers, dict):
        items = offers.get("offers")
        if isinstance(items, list):
            out.extend(o for o in items if isinstance(o, dict))
        else:
            out.append(offers)
    elif isinstance(offers, list):
        for entry in offers:
            out.extend(_iter_offers(entry))
    return out


def _brand_name(brand: Any) -> str | None:
    if isinstance(brand, dict):
        return _as_text(brand.get("name"))
    return None


def _map_availability(raw: Any) -> str | None:
    """schema.org availability URL/text -> the 9.3 controlled state, or None."""
    if not isinstance(raw, str):
        return None
    tail = raw.rstrip("/").rsplit("/", 1)[-1].lower()
    return _AVAILABILITY_MAP.get(tail)


def _as_text(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    if isinstance(value, (int, float, Decimal)) and not isinstance(value, bool):
        return str(value)
    return None


def _products_from_meta(parser: _PageParser, *, base_url: str) -> list[ExtractedProduct]:
    """Fallback: og:title + product:price meta hints (status ``meta``)."""
    price = parse_price(parser.meta_price or "")
    currency = parser.meta_currency
    if price is None and not (parser.meta_title or parser.title or parser.first_h1):
        return []
    return [
        ExtractedProduct(
            title=parser.meta_title or parser.title or parser.first_h1,
            price=price,
            price_text=parser.meta_price,
            currency=currency,
            external_id=None,
            url=base_url,
            source="meta",
        )
    ]


def infer_currency(text: str) -> str | None:
    """Currency from a symbol or an ISO code inside a price text, or None.

    Honest fallback only: an unrecognized locale convention stays ``None`` so
    downstream comparisons never silently assume the wrong currency (7.7).
    """
    for symbol, code in _SYMBOL_CURRENCY.items():
        if symbol in text:
            return str(code)
    for candidate in _ISO_CODE.findall(text):
        if candidate in {
            "USD",
            "EUR",
            "GBP",
            "JPY",
            "INR",
            "NGN",
            "PHP",
            "KRW",
            "AUD",
            "CAD",
            "CHF",
            "SEK",
            "NOK",
            "DKK",
            "ETB",
            "AED",
            "ZAR",
        }:
            return str(candidate)
    return None


# --- the HTMLParser ----------------------------------------------------------


class _PageParser(HTMLParser):
    """Collects title, links, JSON-LD script bodies, meta hints, price texts.

    Depth-tracked text collection keeps nested tags inside an interesting
    element (``<span class="price"><sup>$</sup>1,299</span>``) together, and
    stops cleanly at the matching end tag.
    """

    def __init__(self, *, base_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self._base = base_url
        self.title: str | None = None
        self.first_h1: str | None = None
        self.links: list[str] = []
        self.jsonld_blocks: list[str] = []
        self.price_texts: list[str] = []
        self.meta_price: str | None = None
        self.meta_currency: str | None = None
        self.meta_title: str | None = None
        self._host = (urlsplit(base_url).hostname or "").lower()
        self._in_title = False
        self._in_h1 = False
        self._in_script = False
        self._script_type: str | None = None
        self._script_chunks: list[str] = []
        self._price_depth = 0
        self._price_chunks: list[str] = []

    # -- start tags -----------------------------------------------------------
    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        attr_map = {key.lower(): (value or "") for key, value in attrs}
        if tag == "title":
            self._in_title = True
        elif tag == "h1" and self.first_h1 is None:
            self._in_h1 = True
        elif tag == "a":
            href = attr_map.get("href", "").strip()
            if href and not href.startswith(("javascript:", "mailto:", "tel:", "#")):
                absolute = urljoin(self._base, href)
                # Discovery scope is the collection host (and its www twin);
                # anything else is somebody else's site and never crawled.
                if same_site(absolute, self._host):
                    self.links.append(absolute)
        elif tag == "script":
            self._in_script = True
            self._script_type = (attr_map.get("type") or "").strip().lower()
            self._script_chunks = []
        elif tag == "meta":
            self._handle_meta(attr_map)
        else:
            self._maybe_start_price(tag, attr_map)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def _handle_meta(self, attr_map: dict[str, str]) -> None:
        prop = (attr_map.get("property") or attr_map.get("name") or "").lower()
        content = attr_map.get("content", "").strip()
        if not prop or not content:
            return
        if prop == "og:title" and self.meta_title is None:
            # og:title names the PRODUCT (used by the meta fallback record);
            # the document <title> stays the page's own title.
            self.meta_title = content
        elif prop in {"product:price:amount", "og:price:amount"} and self.meta_price is None:
            self.meta_price = content
        elif prop in {"product:price:currency", "og:price:currency"}:
            self.meta_currency = content.strip().upper() or None

    def _maybe_start_price(self, tag: str, attr_map: dict[str, str]) -> None:
        if self._price_depth or tag in {"script", "style"}:
            return
        markers = f"{attr_map.get('class', '')} {attr_map.get('id', '')}".lower()
        if "price" in markers:
            self._price_depth = 1

    # -- text and end tags ------------------------------------------------------
    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title = (self.title or "") + data if self.title is not None else data
        elif self._in_h1:
            self.first_h1 = (self.first_h1 or "") + data
        elif self._in_script:
            self._script_chunks.append(data)
        elif self._price_depth:
            self._price_chunks.append(data)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag == "title" and self._in_title:
            self._in_title = False
            self.title = self.title.strip() if self.title else None
        elif tag == "h1" and self._in_h1:
            self._in_h1 = False
            self.first_h1 = self.first_h1.strip() if self.first_h1 else None
        elif tag == "script" and self._in_script:
            self._in_script = False
            if self._script_type == "application/ld+json":
                self.jsonld_blocks.append("".join(self._script_chunks))
            self._script_chunks = []
        elif self._price_depth:
            self._price_depth = 0
            text = " ".join("".join(self._price_chunks).split())
            if text and _NUMBER_START.search(text):
                self.price_texts.append(text)
            self._price_chunks = []


def same_site(absolute_url: str, host: str) -> bool:
    """True when the URL stays on the collection host (discovery scope).

    Subdomain drift (www vs apex) is normalized by dropping a leading ``www.``;
    everything else that changes the host is OUT of scope for one source —
    following it would be an unbounded crawl of somebody else's site.
    """
    parts = urlsplit(absolute_url)
    if parts.scheme not in ("http", "https"):
        return False
    target = (parts.hostname or "").lower()
    base = (host or "").lower()
    if target.startswith("www."):
        target = target[4:]
    if base.startswith("www."):
        base = base[4:]
    return bool(target) and target == base


def looks_like_catalogue(url_path: str, text: str = "") -> bool:
    """Cheap discovery hint: the path or link text smells like a catalogue page."""
    path = url_path.lower()
    from marketpulse.domain.web_collection import CATALOGUE_PATH_HINTS

    if any(hint in path for hint in CATALOGUE_PATH_HINTS):
        return True
    lowered = text.lower()
    return any(word in lowered for word in ("catalogue", "catalog", "shop", "products"))
