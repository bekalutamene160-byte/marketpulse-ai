"""The public-website ``SourceConnector`` (Phase 6, blueprint 8.3 + 8.5).

Same contract as the CSV connector, obeyed the same way:

- ``fetch`` streams RAW page-derived records; it never persists.
- ``normalize`` turns one raw record into a validated-shape record via the
  SHARED normalization (price/currency); schema validation happens centrally,
  so missing required attributes are REJECTED with a reason, never guessed.
- ``inspect`` reports capabilities TRUTHFULLY (8.2): ``verified`` only where
  structured data was actually seen, ``not_verified`` for heuristic hints,
  ``unknown`` when the page showed nothing. Loading a homepage proves nothing.

The bounded crawl shape (all budgets come from ``WebCollectPolicy``):

1. Fetch the registered catalogue URL (SSRF-checked, robots-aware, paced).
2. Extract products from that page (JSON-LD first, meta fallback).
3. When the page yields none, fetch same-site catalogue-looking detail pages
   (up to the page budget, each paced) and extract there. Every fetched page
   is yielded as a :class:`FetchedPage` so the collection service can store
   its HTML as evidence (7.8) — records and evidence come from the same walk.

Page-fetch errors stop the crawl and propagate (the collection service turns
them into inspectable failures); records already yielded stay valid — partial
success is REPORTED, never hidden (exit gate: partial failure display).
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Iterator
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from urllib.parse import urlsplit

from marketpulse.application.ports.sources import (
    FetchRequest,
    InspectRequest,
    NormalizedRecord,
    RawRecord,
    SourceCapabilityReport,
    SourceHealth,
)
from marketpulse.application.ports.web_collection import FetchedPage
from marketpulse.domain.catalogue_schema import CategoryAttributeSchema
from marketpulse.domain.csv_import import coerce_typed_attributes
from marketpulse.domain.normalization import normalize_currency
from marketpulse.domain.web_collection import (
    CATALOGUE_PATH_HINTS,
    ExtractedPage,
    ExtractedProduct,
    WebCollectPolicy,
)
from marketpulse.infrastructure.connectors.html_extract import (
    EXTRACTOR_VERSION,
    extract_page,
    same_site,
)
from marketpulse.infrastructure.connectors.http_fetcher import PublicHttpFetcher

_MAX_EXTRACTED_ATTR_KEYS = 64


def _default_catalogue_hint(path: str) -> bool:
    lowered = path.lower()
    return any(hint in lowered for hint in CATALOGUE_PATH_HINTS)


def _no_pace(url: str) -> None:  # noqa: ARG001 - default when no limiter is wired
    return None


class WebsiteConnector:
    """Adapter: public catalogue pages → the shared raw/normalized contract."""

    def __init__(
        self,
        fetcher: PublicHttpFetcher,
        policy: WebCollectPolicy,
        *,
        pace: Callable[[str], None] = _no_pace,
        catalogue_hint: Callable[[str], bool] = _default_catalogue_hint,
    ) -> None:
        self._fetcher = fetcher
        self._policy = policy
        self._pace = pace
        self._catalogue_hint = catalogue_hint

    # --- inspection (bounded; the intake service persists the report) --------

    def inspect_detailed(self, request: InspectRequest) -> dict[str, Any]:
        """The full capability report (8.2 step 6): statuses + samples + robots.

        Returns a JSON-ready dict. Raises whatever the fetcher raises — a
        forbidden URL or an access denial is exactly what inspection must
        REPORT, and the intake service maps the codes onto HTTP + source status.
        """
        if request.source_url is None:
            raise ValueError("inspect needs a source_url")
        index = self._fetcher.fetch(request.source_url)
        page = extract_page(index.body.decode("utf-8", errors="replace"), base_url=index.final_url)
        parts = urlsplit(index.final_url)
        host = (parts.hostname or "").lower()
        robots = self._fetcher.fetch_robots(parts.scheme, host, parts.port or 80)

        products = list(page.products)
        pages_fetched = 1
        detail_fetched = 0
        if not products:
            for candidate in self._catalogue_candidates(page, max_items=self._policy.max_pages - 1):
                self._pace(candidate)
                detail = self._fetcher.fetch(candidate)
                pages_fetched += 1
                detail_fetched += 1
                detail_page = extract_page(
                    detail.body.decode("utf-8", errors="replace"), base_url=detail.final_url
                )
                products.extend(detail_page.products)
                if products:
                    break

        price_count = sum(1 for p in products if p.price is not None)
        availability_count = sum(1 for p in products if p.availability)
        capabilities = {
            "list_products": (
                "verified" if products else "not_verified",
                f"{len(products)} product record(s) extracted from {pages_fetched} page(s).",
            ),
            "read_prices": (
                "verified"
                if price_count and price_count == len(products)
                else ("not_verified" if price_count else "unknown"),
                f"{price_count} of {len(products)} record(s) carry a parseable price.",
            ),
            "read_availability": (
                "verified"
                if availability_count and availability_count == len(products)
                else ("not_verified" if availability_count else "unknown"),
                f"{availability_count} of {len(products)} record(s) state availability.",
            ),
            "pagination": (
                "unknown",
                "Pagination was not probed in this bounded inspection.",
            ),
        }
        return {
            "extractor_version": EXTRACTOR_VERSION,
            "start_url": request.source_url,
            "final_url": index.final_url,
            "title": page.title,
            "pages_fetched": pages_fetched,
            "detail_pages_fetched": detail_fetched,
            "robots": {
                "fetched": robots.fetched,
                "unreachable": robots.unreachable,
                "rules": len(robots.rules),
            },
            "capabilities": capabilities,
            "samples": [self._sample(p) for p in products[:5]],
            "price_hints": list(page.price_hints[:5]),
        }

    def inspect(self, request: InspectRequest) -> SourceCapabilityReport:
        """The port's honest summary of the detailed report."""
        detail = self.inspect_detailed(request)
        caps = detail["capabilities"]
        return SourceCapabilityReport(
            source_type="web",
            can_list_products=caps["list_products"][0] == "verified",
            can_read_prices=caps["read_prices"][0] == "verified",
            can_read_availability=caps["read_availability"][0] == "verified",
            supports_pagination=False,  # pagination is NOT probed in bounded inspection
            notes=str(caps["list_products"][1]),
        )

    # --- collection (bounded crawl; used by the collection service) ----------

    def iter_pages(self, request: FetchRequest) -> Iterator[FetchedPage]:
        """The collection walk, SYNCHRONOUS: every fetched page, in order.

        The FIRST page (the registered URL) is always yielded; detail pages
        follow only when the first page yielded no products (an index page
        that already IS the catalogue needs no detail crawl). Budgets:
        ``request.max_records`` caps records, ``policy.max_pages`` caps
        fetches. The worker runs synchronously by design (a Dramatiq step has
        no event loop); this generator is the real implementation and the
        async variants below wrap it for port parity.
        """
        if request.source_url is None:
            raise ValueError("fetch needs a source_url")
        index = self._fetcher.fetch(request.source_url)
        page = extract_page(index.body.decode("utf-8", errors="replace"), base_url=index.final_url)
        yield FetchedPage(outcome=index, page=page)
        collected = len(page.products)
        if page.products:
            return
        seen: set[str] = {index.final_url}
        for candidate in self._catalogue_candidates(page, max_items=self._policy.max_pages - 1):
            if collected >= request.max_records or len(seen) >= self._policy.max_pages:
                return
            if candidate in seen:
                continue
            seen.add(candidate)
            self._pace(candidate)
            detail = self._fetcher.fetch(candidate)
            detail_page = extract_page(
                detail.body.decode("utf-8", errors="replace"), base_url=detail.final_url
            )
            yield FetchedPage(outcome=detail, page=detail_page)
            collected += len(detail_page.products)

    async def fetch_pages(self, request: FetchRequest) -> AsyncIterator[FetchedPage]:
        """Async parity for ``iter_pages`` (for await-style consumers/tests)."""
        for fetched in self.iter_pages(request):
            yield fetched

    async def fetch(self, request: FetchRequest) -> AsyncIterator[RawRecord]:
        """The port shape: ``await fetch(...)`` once, then iterate raw records."""
        return self._record_stream(request)

    def _record_stream(self, request: FetchRequest) -> AsyncIterator[RawRecord]:
        async def _gen() -> AsyncIterator[RawRecord]:
            collected = 0
            for fetched in self.iter_pages(request):
                for product in fetched.page.products:
                    if collected >= request.max_records:
                        return
                    collected += 1
                    yield self.raw_record(product)

        return _gen()

    # --- normalize (the shared contract; central services persist) ------------

    def normalize(self, record: RawRecord, schema: CategoryAttributeSchema) -> NormalizedRecord:
        """One extracted product -> a normalized record per the category schema.

        ``schema`` TYPES the extracted attributes (pages are all text); missing
        required attributes are NOT filled in here, and keys the schema does
        not know flow through verbatim — the central validation rejects the
        record with the precise reason, which is exactly the honesty the
        capability report promises.
        """
        payload = record.payload
        price = payload.get("price")
        currency_raw = payload.get("currency")
        attributes_raw = payload.get("attributes") or {}
        attributes = dict(list(attributes_raw.items())[:_MAX_EXTRACTED_ATTR_KEYS])
        # Pages yield text; the category schema says what is numeric/boolean.
        # Coercion failures raise CsvImportError -> a rejected row with a reason.
        attributes = coerce_typed_attributes(attributes, schema)
        currency = normalize_currency(currency_raw) if currency_raw else None
        return NormalizedRecord(
            external_id=str(payload.get("external_id") or payload.get("url") or record.external_id),
            title=str(payload.get("title") or ""),
            brand=payload.get("brand"),
            model=payload.get("model"),
            price=price if isinstance(price, Decimal) else None,
            currency=currency,
            availability=payload.get("availability"),
            attributes=attributes,
            source_url=payload.get("url"),
            collected_at=record.collected_at or datetime.now(UTC),
        )

    def health_check(self) -> SourceHealth:
        """A pull-based source's health is per-run; see the last collection."""
        return SourceHealth(
            is_healthy=True,
            detail="Web source: collection health is per-run; see the last collection outcome.",
        )

    # --- helpers ---------------------------------------------------------------

    def _catalogue_candidates(self, page: ExtractedPage, *, max_items: int) -> list[str]:
        """Same-site catalogue-looking links, capped (never leave the site)."""
        host = urlsplit(page.url).hostname or ""
        candidates: list[str] = []
        seen: set[str] = set()
        for href in page.links:
            if len(candidates) >= max_items:
                break
            if not same_site(href, host):
                continue
            path = urlsplit(href).path or "/"
            if not self._catalogue_hint(path):
                continue
            if href in seen:
                continue
            seen.add(href)
            candidates.append(href)
        return candidates

    def raw_record(self, product: ExtractedProduct) -> RawRecord:
        """One extracted product → the raw-record payload (public: the
        collection service walks pages itself and reuses this conversion)."""
        return RawRecord(
            external_id=product.external_id or product.url or "page",
            payload={
                "title": product.title,
                "brand": product.brand,
                "model": product.model,
                "price": product.price,
                "price_text": product.price_text,
                "currency": product.currency,
                "availability": product.availability,
                "external_id": product.external_id,
                "url": product.url,
                "attributes": product.attributes,
                "extractor_version": EXTRACTOR_VERSION,
                "extraction_source": product.source,
            },
            source_url=product.url,
            collected_at=datetime.now(UTC),
        )

    def _sample(self, product: ExtractedProduct) -> dict[str, Any]:
        return {
            "title": product.title,
            "brand": product.brand,
            "model": product.model,
            "price": str(product.price) if product.price is not None else None,
            "price_text": product.price_text,
            "currency": product.currency,
            "availability": product.availability,
            "url": product.url,
            "attributes": product.attributes,
            "source": product.source,
        }
