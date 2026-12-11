"""Authorized-API connection lifecycle (Phase 14, FR-010/FR-011/FR-014).

The owner connects their OWN store (the demo's NexaTech): read-only catalogue
access, server-side ENCRYPTED credentials (FR-014 — never exposed back to
browser code), and a MarketPulse-generated webhook secret shown EXACTLY ONCE
(the owner pastes it into the store's webhook settings; MarketPulse keeps only
the ciphertext). Inspect-then-approve mirrors the website lifecycle (FR-011):
a bounded capability probe reports what CAN be imported before activation.

The connection is data, not product logic: nothing here hardcodes a store,
tenant, or provider beyond the WooCommerce REST contract the owner chose.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from marketpulse.application.ports.web_collection import (
    SourceCapabilityRow,
    SourceSnapshot,
    WebSourceRepository,
)
from marketpulse.application.ports.webhooks import (
    ApiCredentialCrypto,
    SourceCredentialRepository,
    WebhookEventRepository,
    WooCommerceClient,
)
from marketpulse.application.services.audit import AuditService
from marketpulse.core.clock import Clock
from marketpulse.core.errors import AppError, ErrorCode
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.audit import AuditAction
from marketpulse.domain.webhooks import (
    PROVIDER,
    SourceCredential,
    product_to_record,
)

_API_CONNECT_ERROR = "API_CONNECTION_INVALID"
_API_SOURCE_MISSING = "API_SOURCE_MISSING"
_API_SOURCE_NOT_INSPECTED = "API_SOURCE_NOT_INSPECTED"
_API_SOURCE_NOT_APPROVED = "API_SOURCE_NOT_APPROVED"

_MAX_NAME_LENGTH = 120


def validate_store_url(base_url: str) -> str:
    """http(s) + host only; credentials in URLs are rejected (FR-014)."""
    text = (base_url or "").strip().rstrip("/")
    parsed = urlparse(text)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "The store URL must be a valid http(s) URL like https://store.example or http://localhost:8001.",
            status_code=422,
            diagnostic=f"{_API_CONNECT_ERROR}: unparseable store URL",
        )
    if parsed.username or parsed.password:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Credentials belong in the connection form, never in the URL.",
            status_code=422,
            diagnostic=f"{_API_CONNECT_ERROR}: credentials in URL",
        )
    return f"{parsed.scheme}://{parsed.hostname}" + (f":{parsed.port}" if parsed.port else "")


@dataclass(frozen=True, slots=True)
class ConnectionCreated:
    """The one-time setup response: the webhook secret appears HERE only."""

    source: SourceSnapshot
    webhook_url: str
    webhook_secret: str  # shown once; only the ciphertext is stored (FR-014)
    consumer_key_hint: str


class ApiSourceConnectionService:
    """Connect → inspect → approve → rotate/disconnect for API stores."""

    def __init__(
        self,
        *,
        web_sources: WebSourceRepository,
        credentials: SourceCredentialRepository,
        crypto: ApiCredentialCrypto,
        audit: AuditService,
        clock: Clock,
        client: WooCommerceClient,
        receipts: WebhookEventRepository | None = None,
        capabilities: Any | None = None,  # noqa: ANN401 - optional capability rows
        webhook_base_path: str = "/api/v1/webhooks/woocommerce",
    ) -> None:
        self._web_sources = web_sources
        self._credentials = credentials
        self._crypto = crypto
        self._audit = audit
        self._clock = clock
        self._client = client
        self._receipts = receipts
        self._capabilities = capabilities
        self._webhook_base_path = webhook_base_path

    # --- connect (creates the source + the encrypted secrets) ----------------

    def connect(
        self,
        ctx: TenantContext,
        *,
        name: str,
        base_url: str,
        consumer_key: str,
        consumer_secret: str,
    ) -> ConnectionCreated:
        if not self._crypto.configured:
            raise AppError(
                ErrorCode.SERVICE_UNAVAILABLE,
                "Credential storage is not configured on the server (set MP_CREDENTIALS_KEY); "
                "the connection was NOT created and nothing was stored in plaintext.",
                status_code=503,
                diagnostic="credentials_key unset",
            )
        clean_name = (name or "").strip()
        if not clean_name or len(clean_name) > _MAX_NAME_LENGTH:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "Give the connection a name (1-120 characters).",
                status_code=422,
                diagnostic=f"{_API_CONNECT_ERROR}: invalid name",
            )
        clean_key = (consumer_key or "").strip()
        clean_secret = (consumer_secret or "").strip()
        if not clean_key or not clean_secret:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "The store's API consumer key and secret are required (read-only).",
                status_code=422,
                diagnostic=f"{_API_CONNECT_ERROR}: missing credentials",
            )
        clean_url = validate_store_url(base_url)
        # v7: one store URL per organization, surfaced as a friendly 409. The
        # unique index uq_sources_org_url is the hard guarantee (its IntegrityError
        # race fallback is translated in the repository); this pre-check is what
        # gives the owner a message that names the existing connection instead of
        # a raw 500 traceback (observed live: a retried connect crashed the API).
        existing = self._web_sources.find_by_org_and_url(ctx.organization_id, clean_url)
        if existing is not None:
            raise AppError(
                ErrorCode.CONFLICT,
                f"A store at {clean_url} is already connected as '{existing.name}'."
                " Open Sources to use it, or disconnect it there before connecting again.",
                status_code=409,
                diagnostic=(
                    f"{_API_CONNECT_ERROR}: duplicate store url org={ctx.organization_id}"
                    f" url={clean_url} existing={existing.id}"
                ),
            )
        now = self._clock.utcnow()
        snapshot = SourceSnapshot(
            id=uuid.uuid4(),
            organization_id=ctx.organization_id,
            name=clean_name,
            source_type="api",
            is_customer_owned=True,
            status="pending",
            source_url=clean_url,
            capability_report=None,
            last_inspected_at=None,
            last_sync_at=None,
            last_sync_ok_at=None,
            last_sync_error_code=None,
            last_sync_error_message=None,
            sync_failure_streak=0,
            sync_cadence_seconds=None,
            next_sync_at=None,
            sync_category_slug=None,
            created_at=now,
            updated_at=now,
        )
        webhook_secret = self._crypto.generate_webhook_secret()
        encrypted = self._crypto.encrypt(
            json.dumps(
                {
                    "consumer_key": clean_key,
                    "consumer_secret": clean_secret,
                    "webhook_secret": webhook_secret,
                }
            )
        )
        self._web_sources.register_api(snapshot, next_sync_at=None)
        self._credentials.upsert(
            SourceCredential(
                id=uuid.uuid4(),
                organization_id=ctx.organization_id,
                source_id=snapshot.id,
                provider=PROVIDER,
                encrypted_payload=encrypted,
                key_version=1,
                created_at=now,
                updated_at=now,
            )
        )
        self._audit.record(
            ctx=ctx,
            action=AuditAction.SOURCE_CONNECTED,
            entity_type="source",
            entity_id=snapshot.id,
            metadata={
                "name": clean_name,
                "base_url": clean_url,
                "consumer_key_hint": _masked_hint(clean_key),
                "provider": PROVIDER,
            },
        )
        return ConnectionCreated(
            source=snapshot,
            webhook_url=f"{self._webhook_base_path}/{snapshot.id}",
            webhook_secret=webhook_secret,
            consumer_key_hint=_masked_hint(clean_key),
        )

    # --- inspect (FR-011: what can and cannot be imported) --------------------

    def inspect(self, ctx: TenantContext, source_id: uuid.UUID) -> dict[str, Any]:
        snapshot = self._require_api_source(ctx, source_id)
        credential = self._require_credential(ctx, source_id)
        payload = json.loads(self._crypto.decrypt(credential.encrypted_payload))
        base_url = snapshot.source_url or ""
        report: dict[str, Any]
        try:
            outcome, products = self._client.list_products(
                base_url=base_url,
                consumer_key=str(payload["consumer_key"]),
                consumer_secret=str(payload["consumer_secret"]),
                page=1,
                per_page=5,
            )
        except Exception as exc:  # noqa: BLE001 - the probe reports, never crashes
            report = {
                "connector": PROVIDER,
                "inspected_at": self._clock.utcnow().isoformat(),
                "reachable": False,
                "capabilities": {
                    "catalogue": ["not_verified", f"the store probe failed: {exc}"],
                    "read_prices": ["not_verified", "catalogue not reachable"],
                },
                "is_demo_data": False,
            }
        else:
            # parse through the SAME record parser the collection uses, so the
            # probe reports exactly what an import would see (demo flag, prices)
            records = [product_to_record(record) for record in products if isinstance(record, dict)]
            demo = any(bool(record.get("is_demo_data")) for record in records)
            priced = sum(1 for record in records if record.get("price"))
            report = {
                "connector": PROVIDER,
                "inspected_at": self._clock.utcnow().isoformat(),
                "reachable": True,
                "probe_status": outcome.status,
                "capabilities": {
                    "catalogue": [
                        "verified" if products else "not_verified",
                        f"{len(records)} product(s) returned by the bounded probe "
                        "(page 1, 5 records).",
                    ],
                    "read_prices": [
                        "verified" if priced else "not_verified",
                        f"{priced} of {len(records)} probed record(s) carry a parseable price.",
                    ],
                },
                "is_demo_data": demo,
                "note": (
                    "Demo store: this connection serves clearly-labelled synthetic data "
                    "(every product carries is_demo_data=true)."
                    if demo
                    else None
                ),
            }
        now = self._clock.utcnow()
        self._web_sources.record_inspection(
            source_id,
            ctx.organization_id,
            report=report,
            status="inspected",
            inspected_at=now,
        )
        if self._capabilities is not None and report.get("reachable"):
            rows = [
                SourceCapabilityRow(
                    source_id=source_id,
                    capability=ability,
                    status=status,
                    detail=detail,
                    verified_at=now,
                )
                for ability, (status, detail) in report["capabilities"].items()
            ]
            self._capabilities.replace_for_source(ctx.organization_id, source_id, rows)
        self._audit.record(
            ctx=ctx,
            action=AuditAction.SOURCE_INSPECTED,
            entity_type="source",
            entity_id=source_id,
            metadata={"connector": PROVIDER, "reachable": bool(report.get("reachable"))},
        )
        return report

    # --- approve (the gate; binds the category) -------------------------------

    def approve(
        self, ctx: TenantContext, source_id: uuid.UUID, *, category_slug: str
    ) -> SourceSnapshot:
        snapshot = self._require_api_source(ctx, source_id)
        if snapshot.capability_report is None:
            raise AppError(
                ErrorCode.CONFLICT,
                "Inspect the connection first: capabilities must be reported before activation.",
                status_code=409,
                diagnostic=f"{_API_SOURCE_NOT_INSPECTED}: {source_id}",
            )
        self._web_sources.set_status(source_id, ctx.organization_id, "approved")
        # v1 API sources are webhook-driven + manual sync: no scheduled sweep.
        self._web_sources.set_schedule(
            source_id,
            ctx.organization_id,
            cadence_seconds=None,
            next_sync_at=None,
            category_slug=category_slug,
        )
        self._audit.record(
            ctx=ctx,
            action=AuditAction.SOURCE_APPROVED,
            entity_type="source",
            entity_id=source_id,
            metadata={"category_slug": category_slug, "connector": PROVIDER},
        )
        approved = self._web_sources.get_snapshot(source_id, ctx.organization_id)
        if approved is None:  # unrepresentable
            raise AppError(
                ErrorCode.INTERNAL_ERROR, "The source vanished mid-approval.", status_code=500
            )
        return approved

    # --- webhook secret rotation (§15.6: rotate + revoke) ----------------------

    def rotate_webhook_secret(self, ctx: TenantContext, source_id: uuid.UUID) -> str:
        """Replaces the shared secret; the new one is shown exactly once."""
        snapshot = self._require_api_source(ctx, source_id)
        credential = self._require_credential(ctx, source_id)
        payload = json.loads(self._crypto.decrypt(credential.encrypted_payload))
        webhook_secret = str(self._crypto.generate_webhook_secret())
        payload["webhook_secret"] = webhook_secret
        now = self._clock.utcnow()
        self._credentials.upsert(
            type(credential)(
                id=credential.id,
                organization_id=credential.organization_id,
                source_id=credential.source_id,
                provider=credential.provider,
                encrypted_payload=self._crypto.encrypt(json.dumps(payload)),
                key_version=credential.key_version,
                created_at=credential.created_at,
                updated_at=now,
            )
        )
        self._audit.record(
            ctx=ctx,
            action=AuditAction.SOURCE_CREDENTIALS_ROTATED,
            entity_type="source",
            entity_id=source_id,
            metadata={"name": snapshot.name, "rotated": "webhook_secret"},
        )
        return webhook_secret

    # --- reads (secrets NEVER return; FR-014) ----------------------------------

    def detail(self, ctx: TenantContext, source_id: uuid.UUID) -> dict[str, Any]:
        snapshot = self._require_api_source(ctx, source_id)
        credential = self._credentials.get_by_source(source_id, ctx.organization_id)
        key_hint = None
        if credential is not None:
            try:
                payload = json.loads(self._crypto.decrypt(credential.encrypted_payload))
                key_hint = _masked_hint(str(payload.get("consumer_key", "")))
            except Exception:  # noqa: BLE001 - a hint must never break a read
                key_hint = None
        return {
            "source": snapshot,
            "webhook_url": f"{self._webhook_base_path}/{snapshot.id}",
            "consumer_key_hint": key_hint,
            "credentials_stored": credential is not None,
            "is_demo_data": bool(
                isinstance(snapshot.capability_report, dict)
                and snapshot.capability_report.get("is_demo_data")
            ),
        }

    def receipts(
        self, ctx: TenantContext, source_id: uuid.UUID, *, limit: int = 20
    ) -> list[dict[str, Any]]:
        self._require_api_source(ctx, source_id)
        if self._receipts is None:
            return []
        events = self._receipts.list_for_source(ctx.organization_id, source_id, limit=limit)
        return [
            {
                "id": str(event.id),
                "topic": event.topic,
                "provider_event_id": event.provider_event_id,
                "status": event.status,
                "payload": event.payload,
                "received_at": event.received_at.isoformat() if event.received_at else None,
                "processed_at": event.processed_at.isoformat() if event.processed_at else None,
                "workflow_run_id": str(event.workflow_run_id) if event.workflow_run_id else None,
            }
            for event in events
        ]

    # --- disconnect ------------------------------------------------------------

    def disconnect(self, ctx: TenantContext, source_id: uuid.UUID) -> None:
        snapshot = self._require_api_source(ctx, source_id)
        self._credentials.delete(source_id, ctx.organization_id)
        self._web_sources.delete_source(source_id, ctx.organization_id)
        self._audit.record(
            ctx=ctx,
            action=AuditAction.SOURCE_DISCONNECTED,
            entity_type="source",
            entity_id=source_id,
            metadata={"name": snapshot.name, "provider": PROVIDER},
        )

    # --- helpers ---------------------------------------------------------------

    def validate_sync_ready(self, ctx: TenantContext, source_id: uuid.UUID) -> SourceSnapshot:
        """sync-now precondition: approved + inspected + credentials stored."""
        snapshot = self._require_api_source(ctx, source_id)
        if snapshot.status != "approved":
            raise AppError(
                ErrorCode.CONFLICT,
                f"The source is {snapshot.status}; only approved sources sync.",
                status_code=409,
                diagnostic=f"{_API_SOURCE_NOT_APPROVED}: {source_id}",
            )
        self._require_credential(ctx, source_id)
        return snapshot

    def decrypted_credentials(self, ctx: TenantContext, source_id: uuid.UUID) -> tuple[str, str]:
        """(consumer_key, consumer_secret) for a worker-side collection."""
        credential = self._require_credential(ctx, source_id)
        payload = json.loads(self._crypto.decrypt(credential.encrypted_payload))
        return str(payload["consumer_key"]), str(payload["consumer_secret"])

    def webhook_secret_for(self, ctx: TenantContext, source_id: uuid.UUID) -> str:
        """The current shared secret (signature verification; server-side only)."""
        credential = self._require_credential(ctx, source_id)
        payload = json.loads(self._crypto.decrypt(credential.encrypted_payload))
        webhook_secret = payload.get("webhook_secret")
        if not webhook_secret:
            raise AppError(
                ErrorCode.CONFLICT,
                "The connection has no webhook secret yet — rotate one to set it.",
                status_code=409,
                diagnostic=f"{_API_SOURCE_MISSING}: no webhook secret for {source_id}",
            )
        return str(webhook_secret)

    def _require_api_source(self, ctx: TenantContext, source_id: uuid.UUID) -> SourceSnapshot:
        snapshot = self._web_sources.get_snapshot(source_id, ctx.organization_id)
        if snapshot is None or snapshot.source_type != "api":
            raise AppError(
                ErrorCode.NOT_FOUND,
                "The API connection does not exist for this organization.",
                status_code=404,
                diagnostic=f"{_API_SOURCE_MISSING}: {source_id}",
            )
        return snapshot

    def _require_credential(self, ctx: TenantContext, source_id: uuid.UUID) -> Any:  # noqa: ANN401
        credential = self._credentials.get_by_source(source_id, ctx.organization_id)
        if credential is None:
            raise AppError(
                ErrorCode.CONFLICT,
                "The connection has no stored credentials.",
                status_code=409,
                diagnostic=f"{_API_SOURCE_MISSING}: no credentials for {source_id}",
            )
        return credential


def _masked_hint(secret: str) -> str:
    """A display hint that reveals nothing usable (FR-014)."""
    if len(secret) <= 8:
        return "••••"
    return f"{secret[:3]}…{secret[-4:]}"
