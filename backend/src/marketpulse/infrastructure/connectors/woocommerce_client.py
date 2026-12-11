"""Read-only WooCommerce REST client (Phase 14, §8.8 + FR-010/FR-042).

The connector for the owner's OWN store API. It is deliberately NOT the
SSRF-strict :class:`PublicHttpFetcher`: that policy guards PUBLIC website
inspection of arbitrary user-supplied URLs (§8.2), while an authorized API
connection is the customer's own infrastructure (ERP/ecommerce APIs commonly
live on private networks — FR-010 "custom API"). Policy here is still strict,
just different:

- http/https only; no redirects followed; no credentials ever placed in URLs.
- bounded reads: socket timeout + hard byte cap (1 MiB default).
- product ids are validated as integers BEFORE entering any URL path.
- only GET — the connector is read-only (§8.8's first integration step).

Errors and the response→record mapping live in the DOMAIN
(:mod:`marketpulse.domain.webhooks`): this module is transport only.
"""

from __future__ import annotations

import base64
import contextlib
import http.client
import json
import socket
from typing import Any
from urllib.parse import urlencode, urlparse

from marketpulse.domain.webhooks import (
    API_FETCH_FAILED,
    API_PRODUCT_NOT_FOUND,
    API_RESPONSE_INVALID,
    API_URL_INVALID,
    ApiFetchOutcome,
    ApiFetchTransientError,
    ApiSourceError,
)

MAX_BYTES = 1_048_576  # §8.5's bound: a response can never grow past this
DEFAULT_TIMEOUT_SECONDS = 10.0
DEFAULT_PER_PAGE = 50
MAX_PER_PAGE = 100


class WooCommerceClient:
    """Bounded read-only GETs against one store's WooCommerce REST API."""

    def __init__(
        self,
        *,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        max_bytes: int = MAX_BYTES,
    ) -> None:
        self._timeout = timeout_seconds
        self._max_bytes = max_bytes

    # --- the raw transport ---------------------------------------------------

    def _get(self, url: str, consumer_key: str, consumer_secret: str) -> ApiFetchOutcome:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https"):
            raise ApiSourceError(
                "The store URL must use http or https.", error_code=API_URL_INVALID
            )
        if parsed.username or parsed.password:
            raise ApiSourceError(
                "Credentials belong in the connection form, never in the URL.",
                error_code=API_URL_INVALID,
            )
        host = parsed.hostname
        if not host:
            raise ApiSourceError("The store URL has no host.", error_code=API_URL_INVALID)
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"
        auth = base64.b64encode(f"{consumer_key}:{consumer_secret}".encode()).decode()
        headers = {
            "Authorization": f"Basic {auth}",
            "Accept": "application/json",
            "User-Agent": "MarketPulseAI/0.7 (+authorized-api-connector)",
        }
        try:
            if parsed.scheme == "https":
                conn: http.client.HTTPConnection = http.client.HTTPSConnection(
                    host, port=port, timeout=self._timeout
                )
            else:
                conn = http.client.HTTPConnection(host, port=port, timeout=self._timeout)
        except (socket.gaierror, OSError) as exc:
            raise ApiFetchTransientError(
                f"Could not resolve or reach the store host: {host}",
                error_code=API_FETCH_FAILED,
            ) from exc
        try:
            conn.request("GET", path, headers=headers)
            response = conn.getresponse()
            body = response.read(self._max_bytes + 1)
            if len(body) > self._max_bytes:
                raise ApiSourceError(
                    "The store response exceeds the 1 MiB safety cap.",
                    error_code=API_RESPONSE_INVALID,
                )
            outcome = ApiFetchOutcome(
                url=url,
                status=response.status,
                body=body,
                content_type=response.getheader("Content-Type"),
            )
        except (http.client.HTTPException, TimeoutError, OSError) as exc:
            raise ApiFetchTransientError(
                f"The store API did not answer in time: {exc.__class__.__name__}",
                error_code=API_FETCH_FAILED,
            ) from exc
        finally:
            with contextlib.suppress(OSError):
                conn.close()

        if outcome.status in (401, 403):
            raise ApiSourceError(
                "The store rejected the API credentials (check the consumer key/secret).",
                error_code=API_FETCH_FAILED,
            )
        if outcome.status == 404:
            raise ApiSourceError(
                "The store API path does not exist (is it a WooCommerce store?).",
                error_code=API_PRODUCT_NOT_FOUND,
            )
        if outcome.status >= 500:
            raise ApiFetchTransientError(
                f"The store API returned {outcome.status}.",
                error_code=API_FETCH_FAILED,
            )
        if outcome.status != 200:
            raise ApiSourceError(
                f"The store API returned an unexpected status {outcome.status}.",
                error_code=API_RESPONSE_INVALID,
            )
        return outcome

    @staticmethod
    def _parse_json(outcome: ApiFetchOutcome) -> Any:  # noqa: ANN401 - validated below
        try:
            return json.loads(outcome.body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ApiSourceError(
                "The store response is not valid JSON (is the URL a WooCommerce store?).",
                error_code=API_RESPONSE_INVALID,
            ) from exc

    # --- the WooCommerce product endpoints (read-only) ------------------------

    def get_product(
        self, *, base_url: str, consumer_key: str, consumer_secret: str, product_id: str
    ) -> tuple[ApiFetchOutcome, dict[str, Any]]:
        """One product by its STORE id; returns (raw outcome, parsed dict).

        The raw outcome rides along so the caller stores the response as
        evidence (7.8) — observations never reference unverifiable data.
        """
        clean = _validated_product_id(product_id)
        root = _store_root(base_url)
        url = f"{root}/wp-json/wc/v3/products/{clean}"
        outcome = self._get(url, consumer_key, consumer_secret)
        payload = self._parse_json(outcome)
        if not isinstance(payload, dict) or "id" not in payload:
            raise ApiSourceError(
                "The store returned a non-product payload.",
                error_code=API_RESPONSE_INVALID,
            )
        return outcome, payload

    def list_products(
        self,
        *,
        base_url: str,
        consumer_key: str,
        consumer_secret: str,
        page: int = 1,
        per_page: int = DEFAULT_PER_PAGE,
    ) -> tuple[ApiFetchOutcome, list[dict[str, Any]]]:
        """One bounded page of products (the caller walks pages until empty)."""
        if page < 1 or page > 10_000:
            raise ApiSourceError("Page is out of bounds.", error_code=API_URL_INVALID)
        per_page = max(1, min(int(per_page), MAX_PER_PAGE))
        root = _store_root(base_url)
        query = urlencode({"per_page": per_page, "page": page, "status": "publish"})
        url = f"{root}/wp-json/wc/v3/products?{query}"
        outcome = self._get(url, consumer_key, consumer_secret)
        payload = self._parse_json(outcome)
        if not isinstance(payload, list):
            raise ApiSourceError(
                "The store catalogue response is not a list.",
                error_code=API_RESPONSE_INVALID,
            )
        return outcome, [item for item in payload if isinstance(item, dict)]


def _validated_product_id(product_id: str) -> str:
    """Only integer store ids enter a URL path (no path traversal, ever)."""
    text = str(product_id).strip()
    if not text.isdigit():
        raise ApiSourceError(
            "The product reference from the webhook is not a store product id.",
            error_code=API_RESPONSE_INVALID,
        )
    return text


def _store_root(base_url: str) -> str:
    """Scheme://host[:port] only — any configured path prefix is dropped so
    webhook-named product ids can never change the request path."""
    parsed = urlparse(base_url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ApiSourceError(
            "The connection's store URL is not a valid http(s) URL.",
            error_code=API_URL_INVALID,
        )
    if parsed.username or parsed.password:
        raise ApiSourceError(
            "Credentials belong in the connection form, never in the URL.",
            error_code=API_URL_INVALID,
        )
    root = f"{parsed.scheme}://{parsed.hostname}"
    if parsed.port:
        root = f"{root}:{parsed.port}"
    return root
