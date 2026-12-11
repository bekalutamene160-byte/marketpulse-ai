"""Signed webhook intake (Phase 14, §14.1/§14.2 + §15.6 + FR-046).

The route has NO browser session by design — §14.2 allows that ONLY where
provider signature verification is enforced, which is exactly what this
service does, in the security-ordered pipeline:

1. resolve the connection PRE-TENANT (the reader runs on the direct/bypass
   role — a webhook has no session and no tenant context yet);
2. verify the WooCommerce signature with a constant-time compare BEFORE the
   body is parsed (a forged payload is never deserialized);
3. enforce the optional replay window (timestamp header when the provider
   sends one);
4. parse + validate (topic in the closed set, a recognizable product ref);
5. dedupe: persist the delivery under UNIQUE (source_id, provider_event_id)
   BEFORE any work — a redelivery returns ``duplicate`` and touches nothing;
6. enqueue ONE ``api.reconcile`` run (idempotency key
   ``webhook:{source_id}:{provider_event_id}``), then stamp the event row.

The webhook payload is never trusted as product state — it only NAMES the
product; the worker re-fetches through the authorized API (§15.6).
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from typing import Protocol

from marketpulse.application.ports.webhooks import ApiCredentialCrypto, WebhookEventRepository
from marketpulse.application.services.workflows import WorkflowService
from marketpulse.core.clock import Clock
from marketpulse.core.errors import AppError, ErrorCode
from marketpulse.core.ids import new_id
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.webhooks import (
    PROVIDER,
    SUPPORTED_TOPICS,
    TOPIC_PRODUCT_UPDATED,
    WEBHOOK_CREDENTIALS_UNCONFIGURED,
    WEBHOOK_EVENT_INVALID,
    WEBHOOK_REPLAY,
    WEBHOOK_SIGNATURE_INVALID,
    WEBHOOK_SOURCE_MISSING,
    WEBHOOK_TOPIC_UNSUPPORTED,
    WebhookConnection,
    WebhookEnvelope,
    WebhookEvent,
    extract_product_ref,
    timestamp_is_fresh,
    verify_woocommerce_signature,
)
from marketpulse.domain.workflows import RunKind


class WebhookConnectionReader(Protocol):
    """Pre-tenant source lookup backed by the dedicated column-limited role."""

    def find_connection(self, source_id: uuid.UUID) -> WebhookConnection | None: ...


@dataclass(frozen=True, slots=True)
class PreparedDelivery:
    """A verified delivery, ready for the tenant-scoped accept step."""

    ctx: TenantContext
    source_id: uuid.UUID
    topic: str
    provider_event_id: str
    product_ref: str
    body_sha256: str


@dataclass(frozen=True, slots=True)
class WebhookReceipt:
    """The response facts: accepted (with its run), duplicate, or rejected."""

    status: str  # accepted | duplicate
    duplicate: bool
    workflow_run_id: uuid.UUID | None
    event_id: uuid.UUID | None
    product_ref: str | None


class WebhookIntakeService:
    """Signature-first intake; persistence and enqueue happen under the tenant."""

    def __init__(
        self,
        *,
        connections: WebhookConnectionReader,
        crypto: ApiCredentialCrypto,
        clock: Clock,
        replay_window_seconds: int = 300,
        events: WebhookEventRepository | None = None,
        workflows: WorkflowService | None = None,
    ) -> None:
        self._connections = connections
        self._events = events
        self._workflows = workflows
        self._crypto = crypto
        self._clock = clock
        self._replay_window = replay_window_seconds

    # --- step 1-4: pre-tenant verification (no writes) ------------------------

    def prepare(
        self, *, source_id: uuid.UUID, envelope: WebhookEnvelope, body: bytes, time_now: float
    ) -> PreparedDelivery:
        """Verify everything that needs no database write; raise AppError on
        any rejection (the route turns it into the stable error envelope)."""
        connection = self._connections.find_connection(source_id)
        if connection is None or connection.source_type != "api" or connection.status != "approved":
            raise AppError(
                ErrorCode.NOT_FOUND,
                "No approved API connection for this webhook address.",
                status_code=404,
                diagnostic=f"{WEBHOOK_SOURCE_MISSING}: {source_id}",
            )
        if not self._crypto.configured or connection.encrypted_payload is None:
            raise AppError(
                ErrorCode.SERVICE_UNAVAILABLE,
                "Credential storage is not available; the delivery was rejected.",
                status_code=503,
                diagnostic=f"{WEBHOOK_CREDENTIALS_UNCONFIGURED}: {source_id}",
            )
        payload_json = json.loads(self._crypto.decrypt(connection.encrypted_payload))
        webhook_secret = payload_json.get("webhook_secret")
        if not webhook_secret:
            raise AppError(
                ErrorCode.SERVICE_UNAVAILABLE,
                "The connection has no webhook secret; the delivery was rejected.",
                status_code=503,
                diagnostic=f"{WEBHOOK_SIGNATURE_INVALID}: no secret for {source_id}",
            )
        # §15.6: constant-time signature verification BEFORE parsing the body.
        if not verify_woocommerce_signature(
            secret=str(webhook_secret), body=body, signature=envelope.signature
        ):
            raise AppError(
                ErrorCode.UNAUTHORIZED,
                "The webhook signature is invalid; the delivery was rejected.",
                status_code=401,
                diagnostic=f"{WEBHOOK_SIGNATURE_INVALID}: {source_id}",
            )
        freshness = timestamp_is_fresh(
            envelope.timestamp, now=time_now, window_seconds=self._replay_window
        )
        if freshness is False:  # None = provider sends no timestamps (real WooCommerce)
            raise AppError(
                ErrorCode.UNAUTHORIZED,
                "The delivery is outside the replay window; it was rejected.",
                status_code=401,
                diagnostic=f"{WEBHOOK_REPLAY}: {source_id}",
            )
        if envelope.topic not in SUPPORTED_TOPICS:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Unsupported webhook topic {envelope.topic!r}.",
                status_code=400,
                diagnostic=f"{WEBHOOK_TOPIC_UNSUPPORTED}: {envelope.topic}",
            )
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "The webhook body is not valid JSON.",
                status_code=400,
                diagnostic=f"{WEBHOOK_EVENT_INVALID}: body",
            ) from exc
        if not isinstance(payload, dict):
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "The webhook body is not a JSON object.",
                status_code=400,
                diagnostic=f"{WEBHOOK_EVENT_INVALID}: body",
            )
        product_ref = extract_product_ref(payload)
        if product_ref is None:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "The webhook payload does not name a product.",
                status_code=400,
                diagnostic=f"{WEBHOOK_EVENT_INVALID}: no product id",
            )
        provider_event_id = envelope.delivery_id or _derived_event_id(body)
        return PreparedDelivery(
            ctx=TenantContext(organization_id=connection.organization_id),
            source_id=source_id,
            topic=envelope.topic or TOPIC_PRODUCT_UPDATED,
            provider_event_id=provider_event_id,
            product_ref=product_ref,
            body_sha256=hashlib.sha256(body).hexdigest(),
        )

    # --- step 5-6: tenant-scoped dedupe + enqueue (caller's transaction) ------

    def accept(self, prepared: PreparedDelivery) -> WebhookReceipt:
        """Dedupe BEFORE work; enqueue exactly one reconcile run per delivery."""
        if self._events is None or self._workflows is None:
            raise AppError(
                ErrorCode.INTERNAL_ERROR,
                "The webhook intake was built without its tenant-scoped stores.",
                status_code=500,
            )
        now = self._clock.utcnow()
        event = WebhookEvent(
            id=new_id(),
            organization_id=prepared.ctx.organization_id,
            source_id=prepared.source_id,
            provider=PROVIDER,
            topic=prepared.topic,
            provider_event_id=prepared.provider_event_id,
            signature_valid=True,
            payload={
                "product_id": prepared.product_ref,
                "topic": prepared.topic,
                "body_sha256": prepared.body_sha256,
            },
            body_sha256=prepared.body_sha256,
            status="accepted",
            received_at=now,
        )
        inserted = self._events.add(event)
        if not inserted:
            # §15.6 dedupe BEFORE work: a redelivery never enqueues a second run.
            existing = self._events.find(
                prepared.source_id, prepared.provider_event_id, prepared.ctx.organization_id
            )
            return WebhookReceipt(
                status="duplicate",
                duplicate=True,
                workflow_run_id=existing.workflow_run_id if existing else None,
                event_id=existing.id if existing else None,
                product_ref=prepared.product_ref,
            )
        result = self._workflows.enqueue(
            prepared.ctx,
            run_kind=RunKind.API_RECONCILE.value,
            payload={
                "source_id": str(prepared.source_id),
                "product_ref": prepared.product_ref,
                "provider_event_id": prepared.provider_event_id,
            },
            idempotency_key=f"webhook:{prepared.source_id}:{prepared.provider_event_id}",
        )
        self._events.mark_processed(
            event.id,
            prepared.ctx.organization_id,
            workflow_run_id=result.run.id,
            at=now,
        )
        return WebhookReceipt(
            status="accepted",
            duplicate=False,
            workflow_run_id=result.run.id,
            event_id=event.id,
            product_ref=prepared.product_ref,
        )


def _derived_event_id(body: bytes) -> str:
    """Honest fallback when the provider sends no delivery id: the body's
    digest identifies THIS payload (same body → same id → dedupe holds)."""
    return f"sha:{hashlib.sha256(body).hexdigest()[:32]}"
