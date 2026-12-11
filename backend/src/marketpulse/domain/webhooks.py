"""Signed webhook intake contract (Phase 14, §14.1 + §15.6 + FR-046).

The WooCommerce webhook scheme is the provider contract:

- ``X-WC-Webhook-Signature`` = ``base64(HMAC-SHA256(raw body, secret))`` —
  verified with a CONSTANT-TIME compare BEFORE the body is parsed (§15.6),
  so a forged payload is never even deserialized.
- ``X-WC-Webhook-Topic`` — the event family (we accept ``product.updated``).
- ``X-WC-Webhook-Delivery-ID`` — the provider event id; persisted with a
  UNIQUE (source_id, provider_event_id) index so redelivery is deduplicated
  BEFORE any work (FR-046, §15.6: acknowledge only after durable accept).
- ``X-WC-Webhook-Timestamp`` — OUR extension (real WooCommerce sends none):
  when present, deliveries outside the replay window are rejected.

§15.6's core rule: the webhook payload is NEVER the canonical product state —
it only NAMES the product; the reconcile step re-fetches it through the
authorized API before anything is believed.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

PROVIDER = "woocommerce"

HEADER_TOPIC = "X-WC-Webhook-Topic"
HEADER_SIGNATURE = "X-WC-Webhook-Signature"
HEADER_DELIVERY_ID = "X-WC-Webhook-Delivery-ID"
HEADER_TIMESTAMP = "X-WC-Webhook-Timestamp"

TOPIC_PRODUCT_UPDATED = "product.updated"
#: topics we accept in v1 (closed set; unknown topics are rejected, not guessed)
SUPPORTED_TOPICS: frozenset[str] = frozenset({TOPIC_PRODUCT_UPDATED})

# --- stable error codes (18.1) -------------------------------------------------
WEBHOOK_SOURCE_MISSING = "WEBHOOK_SOURCE_MISSING"
WEBHOOK_SIGNATURE_INVALID = "WEBHOOK_SIGNATURE_INVALID"
WEBHOOK_REPLAY = "WEBHOOK_REPLAY"
WEBHOOK_TOPIC_UNSUPPORTED = "WEBHOOK_TOPIC_UNSUPPORTED"
WEBHOOK_EVENT_INVALID = "WEBHOOK_EVENT_INVALID"
WEBHOOK_CREDENTIALS_UNCONFIGURED = "WEBHOOK_CREDENTIALS_UNCONFIGURED"

# --- api-source stable codes (18.1; the reconcile step raises these) -----------
API_SOURCE_MISSING = "API_SOURCE_MISSING"
API_SOURCE_NOT_APPROVED = "API_SOURCE_NOT_APPROVED"
API_SOURCE_MISSING_URL = "API_SOURCE_MISSING_URL"
API_CATEGORY_MISSING = "API_CATEGORY_MISSING"
API_CREDENTIALS_DECRYPT_FAILED = "API_CREDENTIALS_DECRYPT_FAILED"
API_URL_INVALID = "API_URL_INVALID"
API_FETCH_FAILED = "API_FETCH_FAILED"
API_PRODUCT_NOT_FOUND = "API_PRODUCT_NOT_FOUND"
API_RESPONSE_INVALID = "API_RESPONSE_INVALID"
API_CONNECTION_UNCONFIGURED = "API_CONNECTION_UNCONFIGURED"


@dataclass(frozen=True, slots=True)
class WebhookEnvelope:
    """The provider's identity headers, read case-insensitively."""

    topic: str | None
    delivery_id: str | None
    signature: str | None
    timestamp: str | None


def envelope_from_headers(headers: Mapping[str, str]) -> WebhookEnvelope:
    """Case-INSENSITIVE header pick, so any Mapping works (Starlette Headers,
    plain dicts, email.message.Message-shaped adapter objects)."""

    def pick(name: str) -> str | None:
        wanted = name.lower()
        for key, value in headers.items():
            if key.lower() == wanted:
                stripped = value.strip()
                return stripped or None
        return None

    return WebhookEnvelope(
        topic=pick(HEADER_TOPIC),
        delivery_id=pick(HEADER_DELIVERY_ID),
        signature=pick(HEADER_SIGNATURE),
        timestamp=pick(HEADER_TIMESTAMP),
    )


def verify_woocommerce_signature(*, secret: str, body: bytes, signature: str | None) -> bool:
    """WooCommerce's exact scheme, constant-time (§15.6).

    Empty/missing signature verifies False — fail closed, never guess.
    """
    if not signature:
        return False
    expected = base64.b64encode(hmac.new(secret.encode(), body, hashlib.sha256).digest()).decode()
    return hmac.compare_digest(expected, signature)


def timestamp_is_fresh(
    timestamp_value: str | None, *, now: float, window_seconds: int
) -> bool | None:
    """True/False when the provider sent a timestamp; None when it sent none.

    ``None`` means "the provider does not support replay windows" — real
    WooCommerce — and the caller proceeds (signature + dedupe still guard it).
    """
    if timestamp_value is None:
        return None
    try:
        sent = float(timestamp_value)
    except ValueError:
        return False
    return abs(now - sent) <= window_seconds


def extract_product_ref(payload: dict[str, Any]) -> str | None:
    """The affected product's STORE id from a ``product.updated`` payload.

    WooCommerce webhooks carry the full resource; we only need WHICH product —
    the reconcile step fetches the truth itself (§15.6). Returns None when the
    payload shape is unrecognized (the event is then rejected, not guessed).
    """
    direct = payload.get("id")
    if isinstance(direct, (int, str)) and str(direct).strip():
        return str(direct).strip()
    nested = payload.get("product")
    if isinstance(nested, dict):
        nested_id = nested.get("id")
        if isinstance(nested_id, (int, str)) and str(nested_id).strip():
            return str(nested_id).strip()
    return None


@dataclass(frozen=True, slots=True)
class ApiFetchOutcome:
    """One bounded API GET: raw body + status (for evidence storage)."""

    url: str
    status: int
    body: bytes
    content_type: str | None


@dataclass(frozen=True, slots=True)
class WebhookConnection:
    """The pre-tenant facts a webhook needs (resolved OUTSIDE session auth).

    The reader runs on the direct/bypass role: a webhook has no session and no
    tenant context yet, so the route first learns WHICH organization owns the
    connection, then opens the tenant-scoped transaction for the writes.
    """

    organization_id: uuid.UUID
    source_id: uuid.UUID
    source_type: str
    status: str
    encrypted_payload: str | None


@dataclass(frozen=True, slots=True)
class WebhookEvent:
    """One received provider delivery (§7.4 ``webhook_events``)."""

    id: uuid.UUID
    organization_id: uuid.UUID
    source_id: uuid.UUID
    provider: str
    topic: str
    provider_event_id: str
    signature_valid: bool
    payload: dict[str, Any]
    body_sha256: str
    status: str  # accepted | duplicate | rejected
    workflow_run_id: uuid.UUID | None = None
    received_at: datetime | None = None
    processed_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class SourceCredential:
    """One connection's encrypted secrets (§7.4: never plaintext)."""

    id: uuid.UUID
    organization_id: uuid.UUID
    source_id: uuid.UUID
    provider: str
    encrypted_payload: str  # Fernet(JSON {consumer_key, consumer_secret, webhook_secret})
    key_version: int
    created_at: datetime | None = None
    updated_at: datetime | None = None


# --- the WooCommerce record contract (§8.8; transport lives in infrastructure) --

#: WooCommerce stock_status → the platform's availability vocabulary
WOOCOMMERCE_STOCK_STATUS: dict[str, str] = {
    "instock": "in_stock",
    "outofstock": "out_of_stock",
    "onbackorder": "backorder",
}


class ApiSourceError(Exception):
    """A permanent connector failure — never retried (18.2)."""

    def __init__(self, message: str, *, error_code: str) -> None:
        super().__init__(message)
        self.message = message
        self.error_code = error_code


class ApiFetchTransientError(Exception):
    """A transient connector failure (network/provider) — retryable (18.2)."""

    def __init__(self, message: str, *, error_code: str) -> None:
        super().__init__(message)
        self.message = message
        self.error_code = error_code


def _sku_or_none(value: Any) -> str | None:  # noqa: ANN401 - JSON
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _price_or_none(value: Any) -> str | None:  # noqa: ANN401 - JSON
    if value is None or value == "":
        return None
    try:
        return str(float(str(value)))
    except (TypeError, ValueError):
        return None


def product_to_record(product: dict[str, Any]) -> dict[str, Any]:
    """One WooCommerce product → the central import record shape.

    Same dict contract ``FixtureImportService.import_records`` consumes for
    every source kind: identity, price, currency, availability, attributes,
    listing URL/title. ``brand`` is the platform's IDENTITY field (FR-020),
    so a WooCommerce "Brand" attribute (or the brands plugin's ``brands``
    array) is promoted to the top level — it is never a category attribute.
    ``is_demo_data`` rides through metadata so demo labelling is DATA, never
    product logic (ADR-014).
    """
    brand: str | None = None
    attributes: dict[str, Any] = {}
    for attribute in product.get("attributes") or []:
        if isinstance(attribute, dict) and attribute.get("name") and attribute.get("options"):
            options = attribute["options"]
            value = options[0] if options else None
            name_lower = str(attribute["name"]).lower()
            if name_lower == "brand" and value:
                brand = str(value)
                continue
            attributes[name_lower] = value
    if brand is None:
        for brand_entry in product.get("brands") or []:
            if isinstance(brand_entry, dict) and brand_entry.get("name"):
                brand = str(brand_entry["name"])
                break

    currency: str | None = None
    demo = False
    for meta in product.get("meta_data") or []:
        if not isinstance(meta, dict):
            continue
        if meta.get("key") == "is_demo_data":
            demo = str(meta.get("value")).lower() in ("true", "1", "yes")
        elif meta.get("key") == "currency" and meta.get("value"):
            currency = str(meta["value"]).upper()

    stock_status = product.get("stock_status")
    price = product.get("price") or product.get("regular_price")
    return {
        "display_name": product.get("name"),
        "brand": brand,
        "canonical_model": _sku_or_none(product.get("sku")),
        "external_id": str(product.get("id")) if product.get("id") is not None else None,
        "price": _price_or_none(price),
        "currency": currency,  # store currency arrives via meta_data (v1 contract)
        "availability": (WOOCOMMERCE_STOCK_STATUS.get(str(stock_status)) if stock_status else None),
        "attributes": attributes,
        "source_url": product.get("permalink"),
        "listing_title": product.get("name"),
        "is_demo_data": demo,
    }
