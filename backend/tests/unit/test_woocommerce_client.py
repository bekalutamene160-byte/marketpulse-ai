"""WooCommerce client tests (Phase 14): the bounded read-only transport and
the response→record parsing, against a REAL local HTTP server (no DB, no
broker) plus pure parsing checks for the demo store's payload shapes."""

from __future__ import annotations

import base64
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from marketpulse.domain.webhooks import ApiFetchTransientError, ApiSourceError, product_to_record
from marketpulse.infrastructure.connectors.woocommerce_client import WooCommerceClient

STORE_KEY = "ck_test"
STORE_SECRET = "cs_test"


class _FakeStore(BaseHTTPRequestHandler):
    def log_message(self, *args: object) -> None:  # silence the test runner
        return

    def _check_auth(self) -> bool:
        header = self.headers.get("Authorization") or ""
        expected = "Basic " + base64.b64encode(f"{STORE_KEY}:{STORE_SECRET}".encode()).decode()
        return header == expected

    def do_GET(self) -> None:  # noqa: N802 - http.server API
        if not self._check_auth():
            self.send_response(401)
            self.end_headers()
            self.wfile.write(b'{"code":"invalid_credentials"}')
            return
        if self.path.startswith("/wp-json/wc/v3/products/") and self.path.endswith("/404"):
            self.send_response(404)
            self.end_headers()
            return
        if self.path.startswith("/wp-json/wc/v3/products/500"):
            self.send_response(500)
            self.end_headers()
            return
        if self.path.startswith("/wp-json/wc/v3/products/"):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(
                json.dumps(
                    {
                        "id": 42,
                        "name": "NexaBook Pro 15",
                        "sku": "NX-BOOK-15",
                        "price": "1200.00",
                        "regular_price": "1200.00",
                        "stock_status": "instock",
                        "permalink": "https://store.test/p/nexabook-15",
                        "attributes": [
                            {"name": "Brand", "options": ["NexaTech"]},
                            {"name": "RAM", "options": ["16 GB"]},
                        ],
                        "meta_data": [
                            {"key": "is_demo_data", "value": "true"},
                            {"key": "currency", "value": "usd"},
                        ],
                    }
                ).encode()
            )
            return
        if self.path.startswith("/wp-json/wc/v3/products"):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps([{"id": 1, "name": "A"}, {"id": 2, "name": "B"}]).encode())
            return
        self.send_response(404)
        self.end_headers()


@pytest.fixture
def store_url() -> str:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeStore)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


def test_get_product_parses_the_woocommerce_shape(store_url: str) -> None:
    client = WooCommerceClient(timeout_seconds=5.0)
    outcome, product = client.get_product(
        base_url=store_url, consumer_key=STORE_KEY, consumer_secret=STORE_SECRET, product_id="42"
    )
    assert outcome.status == 200
    assert product["name"] == "NexaBook Pro 15"
    record = product_to_record(product)
    assert record["external_id"] == "42"
    assert record["price"] == "1200.0"
    assert record["currency"] == "USD"  # from meta_data, normalized upper
    assert record["availability"] == "in_stock"
    assert record["is_demo_data"] is True
    assert record["brand"] == "NexaTech"  # identity field, promoted from the Brand attribute
    assert record["attributes"] == {"ram": "16 GB"}
    assert record["canonical_model"] == "NX-BOOK-15"


def test_list_products_returns_the_page(store_url: str) -> None:
    client = WooCommerceClient(timeout_seconds=5.0)
    outcome, products = client.list_products(
        base_url=store_url, consumer_key=STORE_KEY, consumer_secret=STORE_SECRET, page=1
    )
    assert outcome.status == 200
    assert [p["id"] for p in products] == [1, 2]


def test_bad_credentials_are_permanent(store_url: str) -> None:
    client = WooCommerceClient(timeout_seconds=5.0)
    with pytest.raises(ApiSourceError):
        client.list_products(
            base_url=store_url, consumer_key="ck_wrong", consumer_secret="cs_wrong"
        )


def test_missing_product_is_permanent(store_url: str) -> None:
    client = WooCommerceClient(timeout_seconds=5.0)
    with pytest.raises(ApiSourceError):
        client.get_product(
            base_url=store_url,
            consumer_key=STORE_KEY,
            consumer_secret=STORE_SECRET,
            product_id="404",
        )


def test_server_errors_are_transient(store_url: str) -> None:
    client = WooCommerceClient(timeout_seconds=5.0)
    with pytest.raises(ApiFetchTransientError):
        client.get_product(
            base_url=store_url,
            consumer_key=STORE_KEY,
            consumer_secret=STORE_SECRET,
            product_id="500",
        )


def test_product_id_must_be_an_integer() -> None:
    with pytest.raises(ApiSourceError):
        WooCommerceClient().get_product(
            base_url="http://localhost:8001",
            consumer_key="k",
            consumer_secret="s",
            product_id="../../etc/passwd",
        )


def test_credentials_in_the_url_are_rejected() -> None:
    with pytest.raises(ApiSourceError):
        WooCommerceClient().get_product(
            base_url="http://user:pass@localhost:8001",
            consumer_key="k",
            consumer_secret="s",
            product_id="1",
        )


def test_record_parsing_is_honest_about_missing_data() -> None:
    record = product_to_record({"id": 7, "name": "No price", "stock_status": "weird"})
    assert record["price"] is None
    assert record["currency"] is None
    assert record["availability"] is None
    assert record["is_demo_data"] is False
    assert record["external_id"] == "7"
