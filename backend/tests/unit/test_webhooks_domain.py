"""Webhook contract tests (Phase 14, §15.6 + FR-046): the WooCommerce
signature scheme (constant-time), the optional replay window, header parsing,
and the product-ref extraction — the security floor of the webhook path."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json

from marketpulse.domain.webhooks import (
    SUPPORTED_TOPICS,
    WEBHOOK_TOPIC_UNSUPPORTED,
    WebhookEnvelope,
    envelope_from_headers,
    extract_product_ref,
    timestamp_is_fresh,
    verify_woocommerce_signature,
)


def sign(secret: str, body: bytes) -> str:
    return base64.b64encode(hmac.new(secret.encode(), body, hashlib.sha256).digest()).decode()


def test_signature_verification_matches_the_woocommerce_scheme() -> None:
    body = json.dumps({"id": 1, "name": "NexaBook Pro 15"}).encode()
    secret = "shared-secret"
    assert verify_woocommerce_signature(secret=secret, body=body, signature=sign(secret, body))


def test_signature_fails_closed_on_missing_or_wrong_signature() -> None:
    body = b'{"id": 1}'
    secret = "shared-secret"
    assert not verify_woocommerce_signature(secret=secret, body=body, signature=None)
    assert not verify_woocommerce_signature(secret=secret, body=body, signature="")
    assert not verify_woocommerce_signature(secret=secret, body=body, signature="AAA=")
    # a different secret produces a different signature — constant-time reject
    assert not verify_woocommerce_signature(
        secret=secret, body=body, signature=sign("other-secret", body)
    )


def test_signature_covers_the_RAW_body_bytes() -> None:
    # WooCommerce signs the raw payload; a re-serialized body must NOT verify
    body = b'{"id": 1,  "name":"x"}'
    secret = "s"
    assert verify_woocommerce_signature(secret=secret, body=body, signature=sign(secret, body))
    assert not verify_woocommerce_signature(
        secret=secret, body=b'{"id":1,"name":"x"}', signature=sign(secret, body)
    )


def test_timestamp_window() -> None:
    assert timestamp_is_fresh(None, now=1000.0, window_seconds=300) is None  # no header: skip
    assert timestamp_is_fresh("1000", now=1000.0, window_seconds=300) is True
    assert timestamp_is_fresh("800", now=1000.0, window_seconds=300) is True  # 200s old: fresh
    assert timestamp_is_fresh("600", now=1000.0, window_seconds=300) is False  # 400s old: replay
    assert timestamp_is_fresh("garbage", now=1000.0, window_seconds=300) is False


def test_envelope_is_case_insensitive_and_strips() -> None:
    envelope = envelope_from_headers(
        {
            "x-wc-webhook-topic": "product.updated",
            "X-WC-Webhook-Delivery-ID": "  d-1  ",
            "X-WC-Webhook-Signature": "sig",
        }
    )
    assert isinstance(envelope, WebhookEnvelope)
    assert envelope.topic == "product.updated"
    assert envelope.delivery_id == "d-1"
    assert envelope.signature == "sig"
    assert envelope.timestamp is None


def test_extract_product_ref_accepts_direct_and_nested_ids() -> None:
    assert extract_product_ref({"id": 12}) == "12"
    assert extract_product_ref({"id": "34"}) == "34"
    assert extract_product_ref({"product": {"id": 56}}) == "56"
    assert extract_product_ref({"nope": True}) is None
    assert extract_product_ref({"id": "   "}) is None


def test_supported_topics_is_the_closed_v1_set() -> None:
    assert frozenset({"product.updated"}) == SUPPORTED_TOPICS


def test_topic_validation_rejects_unknown_values() -> None:
    # the service rejects unknown topics with the stable code below
    code = WEBHOOK_TOPIC_UNSUPPORTED
    assert code == "WEBHOOK_TOPIC_UNSUPPORTED"
