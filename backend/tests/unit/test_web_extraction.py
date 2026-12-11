"""Extraction tests (Phase 6): pure HTML → fields on FIXTURE documents.

The fixtures are realistic enough to prove the priority order (JSON-LD first,
meta fallback, price-element hints) and the honesty rule (absence stays
absent). No network, no persistence.
"""

from __future__ import annotations

from marketpulse.infrastructure.connectors.html_extract import (
    extract_page,
    infer_currency,
    same_site,
)

INDEX_PAGE = """
<!doctype html>
<html lang="en">
<head>
  <title>Example Electronics — Laptops</title>
  <script type="application/ld+json">
  {"@context": "https://schema.org", "@graph": [
    {"@type": "Product", "name": "NexaBook Pro 15", "brand": {"@type": "Brand", "name": "Nexa"},
     "model": "NB15-2026", "sku": "NB15-001",
     "offers": {"@type": "Offer", "price": "1299.99", "priceCurrency": "USD",
                "availability": "https://schema.org/InStock", "url": "/p/nexabook-pro-15"},
     "additionalProperty": [
        {"@type": "PropertyValue", "name": "ram_gb", "value": "16"},
        {"@type": "PropertyValue", "name": "storage_gb", "value": "512"}
     ]},
    {"@type": "Product", "name": "NexaBook Air 13", "sku": "NB13-002",
     "offers": {"@type": "Offer", "price": "849.00", "priceCurrency": "EUR",
                "availability": "https://schema.org/OutOfStock"}}
  ]}
  </script>
  <script type="application/ld+json">{"broken": [}
  </script>
</head>
<body>
  <h1>Laptops</h1>
  <a href="/catalogue/laptops?page=2">Next page</a>
  <a href="/product/nexabook-pro-15">NexaBook Pro 15</a>
  <a href="https://other.example.com/somewhere">External</a>
  <a href="mailto:sales@example.com">Mail</a>
  <span class="price">$649.00</span>
</body>
</html>
"""

DETAIL_WITH_META = """
<html><head>
  <title>NexaTab 11 — Tablets</title>
  <meta property="og:title" content="NexaTab 11 tablet">
  <meta property="product:price:amount" content="429,90">
  <meta property="product:price:currency" content="eur">
</head><body><h1>NexaTab 11</h1></body></html>
"""

NO_PRODUCT_PAGE = """
<html><head><title>About us</title></head>
<body><p>We sell laptops.</p><a href="/contact">Contact</a></body></html>
"""


class TestIndexPage:
    def setup_method(self) -> None:
        self.page = extract_page(INDEX_PAGE, base_url="https://example.com/catalogue/laptops")

    def test_title_extracted(self) -> None:
        assert self.page.title == "Example Electronics — Laptops"

    def test_jsonld_products_found(self) -> None:
        assert len(self.page.products) == 2
        first = self.page.products[0]
        assert first.title == "NexaBook Pro 15"
        assert first.brand == "Nexa"
        assert first.model == "NB15-2026"
        assert first.external_id == "NB15-001"
        assert first.currency == "USD"
        assert first.availability == "in_stock"
        assert str(first.price) == "1299.99"
        assert first.attributes == {"ram_gb": "16", "storage_gb": "512"}
        assert first.source == "jsonld"

    def test_availability_mapped_to_controlled_states(self) -> None:
        assert self.page.products[1].availability == "out_of_stock"

    def test_relative_offer_url_absolutized(self) -> None:
        assert self.page.products[0].url == "https://example.com/p/nexabook-pro-15"

    def test_same_site_links_kept_and_resolved(self) -> None:
        assert "https://example.com/catalogue/laptops?page=2" in self.page.links
        assert "https://example.com/product/nexabook-pro-15" in self.page.links

    def test_offsite_and_non_http_links_dropped(self) -> None:
        assert all("other.example.com" not in link for link in self.page.links)
        assert all(not link.startswith("mailto:") for link in self.page.links)

    def test_broken_jsonld_block_does_not_kill_extraction(self) -> None:
        # The broken block is skipped; the valid one still produced 2 products.
        assert len(self.page.products) == 2

    def test_price_hint_collected(self) -> None:
        assert "$649.00" in self.page.price_hints


class TestMetaFallback:
    def test_meta_price_and_currency(self) -> None:
        page = extract_page(DETAIL_WITH_META, base_url="https://example.com/p/nexatab-11")
        assert len(page.products) == 1
        product = page.products[0]
        assert product.title == "NexaTab 11 tablet"
        assert str(product.price) == "429.90"  # European decimal comma parsed
        assert product.currency == "EUR"
        assert product.source == "meta"

    def test_empty_page_yields_nothing(self) -> None:
        page = extract_page(NO_PRODUCT_PAGE, base_url="https://example.com/about")
        assert page.products == ()
        assert page.title == "About us"


class TestInferCurrency:
    def test_symbols(self) -> None:
        assert infer_currency("$1,299") == "USD"
        assert infer_currency("€849,00") == "EUR"
        assert infer_currency("£699.00") == "GBP"

    def test_iso_codes(self) -> None:
        assert infer_currency("USD 1299") == "USD"
        assert infer_currency("ETB 24,000") == "ETB"

    def test_unknown_stays_none(self) -> None:
        assert infer_currency("1.299,00") is None


class TestSameSite:
    def test_apex_and_www_equivalent(self) -> None:
        assert same_site("https://www.example.com/a", "example.com")
        assert same_site("https://example.com/a", "www.example.com")

    def test_other_host_rejected(self) -> None:
        assert not same_site("https://cdn.example.net/x", "example.com")

    def test_non_http_rejected(self) -> None:
        assert not same_site("ftp://example.com/x", "example.com")
