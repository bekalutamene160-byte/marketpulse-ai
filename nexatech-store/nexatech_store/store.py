"""NexaTech demo store — state, signing, and webhook delivery.

A tiny WooCommerce-shaped storefront used by the MarketPulse AI Phase 14
demo. It is NOT a real shop: every product carries ``is_demo_data = true``
meta and the storefront says so in plain text.

The parts that matter for the integration are faithful to WooCommerce:

- ``GET /wp-json/wc/v3/products[/{id}]`` with HTTP Basic auth
  (``Authorization: Basic base64(consumer_key:consumer_secret)``);
- signed webhooks: ``X-WC-Webhook-Topic``, ``X-WC-Webhook-Delivery-ID``,
  ``X-WC-Webhook-Signature = base64(HMAC-SHA256(raw_body, secret))`` and the
  MarketPulse replay-window extension ``X-WC-Webhook-Timestamp``;
- the ``product.updated`` payload is the FULL product object (id included),
  exactly like WooCommerce sends it.

State lives in ONE JSON file (atomic writes); the seed is written on first
run. The webhook secret is stored in the state file because this is a local
demo store — the README says never to reuse these credentials anywhere real.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import os
import re
import tempfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit
from typing import Any

#: The store's fixed demo consumer credentials (Basic auth for the WC API).
CONSUMER_KEY = "ck_nexatech_demo"
CONSUMER_SECRET = "cs_nexatech_demo"

#: Only these topics may be registered (mirrors MarketPulse's closed set).
ALLOWED_TOPICS = ("product.updated", "product.created", "product.deleted")

_PRICE_RE = re.compile(r"^\d{1,10}(\.\d{1,2})?$")

SEED_PRODUCTS: list[dict[str, Any]] = [
    {
        "id": 42,
        "name": "NexaBook Pro 15",
        "sku": "NX-BOOK-15",
        "price": "1200.00",
        "regular_price": "1200.00",
        "stock_status": "instock",
        "permalink": "/p/nexabook-pro-15",
        "description": "Synthetic 15-inch demo laptop. Not a real product.",
        "attributes": [{"name": "Brand", "options": ["NexaTech"], "visible": True, "variation": False}],
        "meta_data": [
            {"key": "is_demo_data", "value": "true"},
            {"key": "currency", "value": "USD"},
        ],
    },
    {
        "id": 43,
        "name": "NexaPhone X",
        "sku": "NX-PHONE-X",
        "price": "899.00",
        "regular_price": "899.00",
        "stock_status": "instock",
        "permalink": "/p/nexaphone-x",
        "description": "Synthetic demo phone. Not a real product.",
        "attributes": [{"name": "Brand", "options": ["NexaTech"], "visible": True, "variation": False}],
        "meta_data": [
            {"key": "is_demo_data", "value": "true"},
            {"key": "currency", "value": "USD"},
        ],
    },
    {
        "id": 44,
        "name": "NexaWatch S",
        "sku": "NX-WATCH-S",
        "price": "249.00",
        "regular_price": "249.00",
        "stock_status": "instock",
        "permalink": "/p/nexawatch-s",
        "description": "Synthetic demo watch. Not a real product.",
        "attributes": [{"name": "Brand", "options": ["NexaTech"], "visible": True, "variation": False}],
        "meta_data": [
            {"key": "is_demo_data", "value": "true"},
            {"key": "currency", "value": "USD"},
        ],
    },
]

MAX_DELIVERY_LOG = 100


def default_state_path() -> Path:
    override = os.environ.get("NEXATECH_DATA_FILE")
    if override:
        return Path(override)
    return Path(__file__).resolve().parents[1] / "data" / "store_state.json"


def is_valid_price(price: str) -> bool:
    return _PRICE_RE.match(price) is not None


def is_allowed_webhook_destination(url: str) -> bool:
    """Allow only explicitly configured loopback webhook receivers.

    NexaTech is a local integration fixture, not a general-purpose webhook
    relay. Public destinations are deliberately unsupported so an exposed demo
    admin cannot be turned into an SSRF primitive. Production demo deployments
    should leave admin disabled entirely.
    """
    try:
        parts = urlsplit(url.strip())
        host = (parts.hostname or "").lower().rstrip(".")
        if (
            parts.scheme != "http"
            or not host
            or parts.username is not None
            or parts.password is not None
            or parts.fragment
        ):
            return False
        allowed = {
            value.strip().lower().rstrip(".")
            for value in os.environ.get("NEXATECH_WEBHOOK_ALLOWED_HOSTS", "").split(",")
            if value.strip()
        }
        if host not in allowed:
            return False
        if os.environ.get("NEXATECH_ADMIN_ALLOW_LOCAL_WEBHOOKS", "false").lower() != "true":
            return False
        if host == "localhost":
            return True
        return ipaddress.ip_address(host).is_loopback
    except (ValueError, TypeError):
        return False


def sign_payload(secret: str, body: bytes) -> str:
    """The WooCommerce webhook signature: base64(HMAC-SHA256(raw body, secret))."""
    return base64.b64encode(hmac.new(secret.encode(), body, hashlib.sha256).digest()).decode()


@dataclass
class DeliveryResult:
    delivery_id: str
    webhook_id: str
    url: str
    topic: str
    ok: bool
    response_status: int | None
    error: str | None


class Store:
    """Products + registered webhooks + the delivery log, in one JSON file."""

    def __init__(self, state_path: Path | None = None) -> None:
        self.path = state_path if state_path is not None else default_state_path()
        self.state: dict[str, Any] = self._load()

    # --- persistence ---------------------------------------------------------

    def _load(self) -> dict[str, Any]:
        if self.path.exists():
            return json.loads(self.path.read_text(encoding="utf-8"))
        state: dict[str, Any] = {
            "products": [dict(p) for p in SEED_PRODUCTS],
            "webhooks": [],
            "deliveries": [],
        }
        self._atomic_write(state)
        return state

    def _atomic_write(self, state: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=self.path.parent, delete=False, suffix=".tmp"
        )
        try:
            with handle:
                json.dump(state, handle, indent=2, sort_keys=True)
            os.replace(handle.name, self.path)
        finally:
            if os.path.exists(handle.name):
                os.unlink(handle.name)

    def save(self) -> None:
        self._atomic_write(self.state)

    # --- products ------------------------------------------------------------

    def products(self) -> list[dict[str, Any]]:
        return list(self.state["products"])

    def product(self, product_id: int) -> dict[str, Any] | None:
        for product in self.state["products"]:
            if int(product["id"]) == product_id:
                return product
        return None

    def set_price(self, product_id: int, price: str) -> dict[str, Any] | None:
        """Set price AND regular_price (WooCommerce keeps them in step here)."""
        product = self.product(product_id)
        if product is None or not is_valid_price(price):
            return None
        product["price"] = price
        product["regular_price"] = price
        self.save()
        return product

    # --- webhooks ------------------------------------------------------------

    def register_webhook(self, url: str, secret: str, topic: str) -> dict[str, Any] | None:
        if topic not in ALLOWED_TOPICS or not is_allowed_webhook_destination(url):
            return None
        if len(secret) < 8:
            return None
        hook = {
            "id": uuid.uuid4().hex[:12],
            "url": url,
            "secret": secret,
            "topic": topic,
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        self.state["webhooks"].append(hook)
        self.save()
        return hook

    def webhooks(self) -> list[dict[str, Any]]:
        return list(self.state["webhooks"])

    def delete_webhook(self, hook_id: str) -> bool:
        before = len(self.state["webhooks"])
        self.state["webhooks"] = [h for h in self.state["webhooks"] if h["id"] != hook_id]
        changed = len(self.state["webhooks"]) != before
        if changed:
            self.save()
        return changed

    # --- delivery ------------------------------------------------------------

    def deliver_product_update(self, product: dict[str, Any], post: Any) -> list[DeliveryResult]:
        """Deliver ``product.updated`` for ``product`` to every registered hook.

        ``post`` is the HTTP POST callable (``httpx.post``-shaped:
        ``(url, content=..., headers=..., timeout=...) -> response``) so tests
        can inject a receiver. The signature is computed over the EXACT bytes
        on the wire — the same bytes the receiver verifies.
        """
        body = json.dumps(product).encode()
        results: list[DeliveryResult] = []
        for hook in self.state["webhooks"]:
            if hook["topic"] != "product.updated":
                continue
            delivery_id = f"d-{uuid.uuid4().hex[:12]}"
            headers = {
                "Content-Type": "application/json",
                "X-WC-Webhook-Topic": hook["topic"],
                "X-WC-Webhook-Delivery-ID": delivery_id,
                "X-WC-Webhook-Signature": sign_payload(hook["secret"], body),
                "X-WC-Webhook-Timestamp": str(int(time.time())),
            }
            ok, status_code, error = False, None, None
            try:
                if not is_allowed_webhook_destination(hook["url"]):
                    raise ValueError("stored webhook destination is no longer allowed")
                response = post(hook["url"], content=body, headers=headers, timeout=10.0)
                status_code = response.status_code
                ok = 200 <= response.status_code < 300
                if not ok:
                    error = f"receiver answered HTTP {response.status_code}"
            except Exception as exc:  # noqa: BLE001 - any transport failure is logged honestly
                error = f"{type(exc).__name__}: {exc}"
            results.append(
                DeliveryResult(
                    delivery_id=delivery_id,
                    webhook_id=hook["id"],
                    url=hook["url"],
                    topic=hook["topic"],
                    ok=ok,
                    response_status=status_code,
                    error=error,
                )
            )
            self.state["deliveries"].insert(
                0,
                {
                    "delivery_id": delivery_id,
                    "webhook_id": hook["id"],
                    "url": hook["url"],
                    "topic": hook["topic"],
                    "ok": ok,
                    "response_status": status_code,
                    "error": error,
                    "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                },
            )
        del self.state["deliveries"][MAX_DELIVERY_LOG:]
        self.save()
        return results

    def deliveries(self) -> list[dict[str, Any]]:
        return list(self.state["deliveries"])
