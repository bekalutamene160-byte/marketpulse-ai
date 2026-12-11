"""NexaTech demo store tests: the WooCommerce-compatible surface and the
signed-webhook delivery path — the two things MarketPulse actually consumes.

The webhook delivery test uses a REAL local HTTP receiver and verifies the
signature over the exact bytes on the wire, the same way MarketPulse's
receiver does (§15.6): base64(HMAC-SHA256(raw_body, secret)).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from nexatech_store import main
from nexatech_store.store import CONSUMER_KEY, CONSUMER_SECRET, Store, sign_payload

AUTH = "Basic " + base64.b64encode(f"{CONSUMER_KEY}:{CONSUMER_SECRET}".encode()).decode()
ADMIN_PASSWORD = "test-only-demo-admin-password-123"
ADMIN_AUTH = "Basic " + base64.b64encode(f"admin:{ADMIN_PASSWORD}".encode()).decode()
ADMIN_HEADERS = {"Authorization": ADMIN_AUTH, "Origin": "http://testserver"}


class Receiver(BaseHTTPRequestHandler):
    """Records deliveries; verifies the signature before answering 200."""

    deliveries: list[dict[str, object]] = []
    answer_status = 200

    def log_message(self, *args: object) -> None:
        return

    def do_POST(self) -> None:  # noqa: N802 - http.server API
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        signature = self.headers.get("X-WC-Webhook-Signature") or ""
        expected = sign_payload(RECEIVER_SECRET[0], body)
        Receiver.deliveries.append(
            {
                "body": body,
                "topic": self.headers.get("X-WC-Webhook-Topic"),
                "delivery_id": self.headers.get("X-WC-Webhook-Delivery-ID"),
                "signature_ok": hmac.compare_digest(signature, expected),
                "timestamp": self.headers.get("X-WC-Webhook-Timestamp"),
            }
        )
        self.send_response(Receiver.answer_status)
        self.end_headers()


RECEIVER_SECRET = ["test-webhook-secret-1"]


@pytest.fixture
def receiver_url() -> str:
    Receiver.deliveries = []
    Receiver.answer_status = 200
    server = ThreadingHTTPServer(("127.0.0.1", 0), Receiver)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/wc-webhook"
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("NEXATECH_ADMIN_ENABLED", "true")
    monkeypatch.setenv("NEXATECH_ADMIN_PASSWORD", ADMIN_PASSWORD)
    monkeypatch.setenv("NEXATECH_ADMIN_ALLOW_LOCAL_WEBHOOKS", "true")
    monkeypatch.setenv("NEXATECH_WEBHOOK_ALLOWED_HOSTS", "127.0.0.1,localhost,::1")
    monkeypatch.setattr(main, "store", Store(tmp_path / "state.json"))
    return TestClient(main.app)


def test_wc_api_requires_basic_auth(client: TestClient) -> None:
    assert client.get("/wp-json/wc/v3/products").status_code == 401
    wrong = "Basic " + base64.b64encode(b"ck_wrong:cs_wrong").decode()
    assert (
        client.get("/wp-json/wc/v3/products", headers={"Authorization": wrong}).status_code == 401
    )


def test_products_carry_the_demo_label_and_brand(client: TestClient) -> None:
    response = client.get("/wp-json/wc/v3/products", headers={"Authorization": AUTH})
    assert response.status_code == 200
    products = response.json()
    assert len(products) >= 3
    for product in products:
        meta = {m["key"]: m["value"] for m in product["meta_data"]}
        assert meta["is_demo_data"] == "true"  # FR-086: demo data is LABELLED
        assert meta["currency"] == "USD"
        assert product["attributes"][0]["name"] == "Brand"
        assert product["attributes"][0]["options"] == ["NexaTech"]
    detail = client.get("/wp-json/wc/v3/products/42", headers={"Authorization": AUTH})
    assert detail.status_code == 200 and detail.json()["sku"] == "NX-BOOK-15"
    assert client.get("/wp-json/wc/v3/products/99999", headers={"Authorization": AUTH}).status_code == 404


def test_price_change_delivers_a_verifiable_signed_webhook(
    client: TestClient, receiver_url: str
) -> None:
    registered = client.post(
        "/admin/webhooks",
        data={"url": receiver_url, "secret": RECEIVER_SECRET[0], "topic": "product.updated"},
        headers=ADMIN_HEADERS,
        follow_redirects=False,
    )
    assert registered.status_code == 303

    changed = client.post("/admin/price-change", data={"product_id": "42", "price": "1080.00"}, headers=ADMIN_HEADERS)
    assert changed.status_code == 200 and "1080.00" in changed.text

    assert len(Receiver.deliveries) == 1
    delivery = Receiver.deliveries[0]
    assert delivery["signature_ok"] is True  # verified over the raw wire bytes
    assert delivery["topic"] == "product.updated"
    assert delivery["timestamp"] is not None
    payload = json.loads(delivery["body"])  # type: ignore[arg-type]  # raw wire bytes
    assert payload["id"] == 42 and payload["price"] == "1080.00"

    stored = client.get("/wp-json/wc/v3/products/42", headers={"Authorization": AUTH})
    assert stored.json()["price"] == "1080.00"
    # the delivery log shows the success
    assert "HTTP 200" in client.get("/admin", headers=ADMIN_HEADERS).text


def test_failed_delivery_is_logged_honestly(client: TestClient, receiver_url: str) -> None:
    client.post(
        "/admin/webhooks",
        data={"url": receiver_url, "secret": RECEIVER_SECRET[0], "topic": "product.updated"},
        headers=ADMIN_HEADERS,
    )
    Receiver.answer_status = 500
    changed = client.post("/admin/price-change", data={"product_id": "43", "price": "950.00"}, headers=ADMIN_HEADERS)
    assert "FAILED" in changed.text
    assert "HTTP 200" not in client.get("/admin", headers=ADMIN_HEADERS).text


def test_webhook_registration_validation(client: TestClient, receiver_url: str) -> None:
    bad_url = client.post(
        "/admin/webhooks",
        data={"url": "ftp://nope", "secret": "long-enough-secret", "topic": "product.updated"},
        headers=ADMIN_HEADERS,
    )
    assert "Rejected" in bad_url.text
    bad_secret = client.post(
        "/admin/webhooks", data={"url": receiver_url, "secret": "short", "topic": "product.updated"},
        headers=ADMIN_HEADERS,
    )
    assert "Rejected" in bad_secret.text
    bad_topic = client.post(
        "/admin/webhooks",
        data={"url": receiver_url, "secret": "long-enough-secret", "topic": "order.refunded"},
        headers=ADMIN_HEADERS,
    )
    assert "Rejected" in bad_topic.text


def test_store_state_persists_across_instances(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NEXATECH_ADMIN_ALLOW_LOCAL_WEBHOOKS", "true")
    monkeypatch.setenv("NEXATECH_WEBHOOK_ALLOWED_HOSTS", "localhost")
    path = tmp_path / "state.json"
    first = Store(path)
    assert first.register_webhook("http://localhost:8000/hook", "secret-123456", "product.updated")
    first.set_price(42, "777.00")
    second = Store(path)
    assert [h["url"] for h in second.webhooks()] == ["http://localhost:8000/hook"]
    assert second.product(42)["price"] == "777.00"


def test_storefront_labels_the_synthetic_data(client: TestClient) -> None:
    page = client.get("/").text
    assert "SYNTHETIC DATA" in page and "Not a real store" in page


def test_demo_admin_is_hidden_when_not_explicitly_enabled(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NEXATECH_ADMIN_ENABLED", "false")
    assert client.get("/admin", headers=ADMIN_HEADERS).status_code == 404
    assert client.post(
        "/admin/price-change", data={"product_id": "42", "price": "1.00"},
        headers=ADMIN_HEADERS,
    ).status_code == 404


def test_demo_admin_requires_authentication(client: TestClient) -> None:
    assert client.get("/admin").status_code == 401
    assert client.post(
        "/admin/price-change", data={"product_id": "42", "price": "1.00"},
        headers={"Origin": "http://testserver"},
    ).status_code == 401


def test_demo_admin_rejects_cross_origin_mutations(client: TestClient) -> None:
    response = client.post(
        "/admin/price-change", data={"product_id": "42", "price": "1.00"},
        headers={"Authorization": ADMIN_AUTH, "Origin": "https://attacker.example"},
    )
    assert response.status_code == 403
    assert client.get("/wp-json/wc/v3/products/42", headers={"Authorization": AUTH}).json()["price"] == "1200.00"


def test_webhook_registration_rejects_non_loopback_destinations(
    client: TestClient,
) -> None:
    for url in (
        "http://169.254.169.254/latest/meta-data",
        "http://127.0.0.1.evil.example/hook",
        "https://attacker.example/hook",
    ):
        response = client.post(
            "/admin/webhooks",
            data={"url": url, "secret": "long-enough-secret", "topic": "product.updated"},
            headers=ADMIN_HEADERS,
        )
        assert "Rejected" in response.text


def test_legacy_persisted_webhook_is_revalidated_before_delivery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "legacy.json"
    path.write_text(
        json.dumps(
            {
                "products": [dict(p) for p in Store(tmp_path / "seed.json").products()],
                "webhooks": [
                    {
                        "id": "legacy-hook",
                        "url": "http://169.254.169.254/latest/meta-data",
                        "secret": "legacy-secret-value",
                        "topic": "product.updated",
                    }
                ],
                "deliveries": [],
            }
        ),
        encoding="utf-8",
    )
    store = Store(path)
    called = False

    def should_not_post(*args, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("unsafe persisted destination must never be called")

    monkeypatch.setenv("NEXATECH_ADMIN_ALLOW_LOCAL_WEBHOOKS", "true")
    monkeypatch.setenv("NEXATECH_WEBHOOK_ALLOWED_HOSTS", "127.0.0.1,localhost,::1")
    result = store.deliver_product_update(store.product(42), should_not_post)
    assert len(result) == 1 and result[0].ok is False
    assert "no longer allowed" in (result[0].error or "")
    assert called is False
