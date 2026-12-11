"""Ports for the authorized-API connector (Phase 14, §8.8 + FR-010/FR-014).

The application layer speaks THESE interfaces only — the concrete adapter is
the infrastructure ``WooCommerceClient``; tests inject fakes. Credential
crypto is a port too, so services never import the encryption library.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Protocol

from marketpulse.application.ports.web_collection import SourceSnapshot
from marketpulse.domain.webhooks import ApiFetchOutcome


class WooCommerceClient(Protocol):
    """The read-only store API (only GETs; ids validated; bodies bounded)."""

    def get_product(
        self, *, base_url: str, consumer_key: str, consumer_secret: str, product_id: str
    ) -> tuple[ApiFetchOutcome, dict[str, Any]]: ...

    def list_products(
        self,
        *,
        base_url: str,
        consumer_key: str,
        consumer_secret: str,
        page: int = 1,
        per_page: int = 50,
    ) -> tuple[ApiFetchOutcome, list[dict[str, Any]]]: ...


class SourceCredentialRepository(Protocol):
    """The encrypted secrets row (§7.4: never plaintext, never re-exposed)."""

    def upsert(self, credential: Any) -> None: ...  # noqa: ANN401 - domain entity

    def get_by_source(self, source_id: uuid.UUID, org_id: uuid.UUID) -> Any | None: ...  # noqa: ANN401

    def delete(self, source_id: uuid.UUID, org_id: uuid.UUID) -> bool: ...


class WebhookEventRepository(Protocol):
    """Delivery intake; ``add`` returns False on a duplicate delivery."""

    def add(self, event: Any) -> bool: ...  # noqa: ANN401 - domain entity

    def find(  # noqa: ANN401
        self, source_id: uuid.UUID, provider_event_id: str, org_id: uuid.UUID
    ) -> Any | None: ...

    def mark_processed(
        self, event_id: uuid.UUID, org_id: uuid.UUID, *, workflow_run_id: uuid.UUID, at: datetime
    ) -> None: ...

    def list_for_org(self, org_id: uuid.UUID, *, limit: int = 50) -> list[Any]: ...  # noqa: ANN401

    def list_for_source(
        self, org_id: uuid.UUID, source_id: uuid.UUID, *, limit: int = 20
    ) -> list[Any]: ...  # noqa: ANN401


class ApiCredentialCrypto(Protocol):
    """FR-014: secrets are encrypted at rest, never returned to browsers."""

    @property
    def configured(self) -> bool: ...

    def encrypt(self, plaintext: str) -> str: ...

    def decrypt(self, token: str) -> str: ...

    def generate_webhook_secret(self) -> str: ...


def api_snapshot(source: SourceSnapshot) -> SourceSnapshot:
    """A copy of the snapshot marked as an authorized-API source."""
    return SourceSnapshot(
        id=source.id,
        organization_id=source.organization_id,
        name=source.name,
        source_type="api",
        is_customer_owned=source.is_customer_owned,
        status=source.status,
        source_url=source.source_url,
        capability_report=source.capability_report,
        last_inspected_at=source.last_inspected_at,
        last_sync_at=source.last_sync_at,
        last_sync_ok_at=source.last_sync_ok_at,
        last_sync_error_code=source.last_sync_error_code,
        last_sync_error_message=source.last_sync_error_message,
        sync_failure_streak=source.sync_failure_streak,
        sync_cadence_seconds=source.sync_cadence_seconds,
        next_sync_at=source.next_sync_at,
        sync_category_slug=source.sync_category_slug,
        created_at=source.created_at,
        updated_at=source.updated_at,
        competitor_id=source.competitor_id,
    )
