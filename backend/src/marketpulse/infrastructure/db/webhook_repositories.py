"""SQLAlchemy repositories for the authorized-API tables (Phase 14).

- :class:`SqlAlchemySourceCredentialRepository` — one encrypted row per
  connection (upsert = connect/reconnect; delete = disconnect).
- :class:`SqlAlchemyWebhookEventRepository` — delivery intake with the
  §7.5 idempotency guarantee: ``add`` uses a SAVEPOINT and returns False on
  the unique (source_id, provider_event_id) violation, so a redelivered
  webhook can never poison the caller's transaction nor enqueue a second
  reconciliation (§15.6: dedupe BEFORE work).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from marketpulse.domain.webhooks import (
    SourceCredential,
    WebhookConnection,
    WebhookEvent,
)
from marketpulse.infrastructure.db.models.source import SourceORM
from marketpulse.infrastructure.db.models.webhooks import SourceCredentialORM, WebhookEventORM


class SqlAlchemySourceCredentialRepository:
    def __init__(self, session: Any) -> None:  # noqa: ANN401 - Session under RLS
        self._session = session

    def upsert(self, credential: SourceCredential) -> None:
        """Insert or replace the row for this source (reconnect = replace)."""
        existing = self.get_by_source(credential.source_id, credential.organization_id)
        if existing is None:
            self._session.add(
                SourceCredentialORM(
                    id=credential.id,
                    organization_id=credential.organization_id,
                    source_id=credential.source_id,
                    provider=credential.provider,
                    encrypted_payload=credential.encrypted_payload,
                    key_version=credential.key_version,
                )
            )
            self._session.flush()
            return
        self._session.execute(
            update(SourceCredentialORM)
            .where(
                SourceCredentialORM.source_id == credential.source_id,
                SourceCredentialORM.organization_id == credential.organization_id,
            )
            .values(
                provider=credential.provider,
                encrypted_payload=credential.encrypted_payload,
                key_version=credential.key_version,
                updated_at=credential.updated_at,
            )
        )

    def get_by_source(self, source_id: uuid.UUID, org_id: uuid.UUID) -> SourceCredential | None:
        row = self._session.execute(
            select(SourceCredentialORM).where(
                SourceCredentialORM.source_id == source_id,
                SourceCredentialORM.organization_id == org_id,
            )
        ).scalar_one_or_none()
        if row is None:
            return None
        return SourceCredential(
            id=row.id,
            organization_id=row.organization_id,
            source_id=row.source_id,
            provider=row.provider,
            encrypted_payload=row.encrypted_payload,
            key_version=row.key_version,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )

    def delete(self, source_id: uuid.UUID, org_id: uuid.UUID) -> bool:
        row = self._session.execute(
            select(SourceCredentialORM).where(
                SourceCredentialORM.source_id == source_id,
                SourceCredentialORM.organization_id == org_id,
            )
        ).scalar_one_or_none()
        if row is None:
            return False
        self._session.delete(row)
        self._session.flush()
        return True


class SqlAlchemyWebhookConnectionReader:
    """Pre-tenant webhook lookup through the column-limited webhook role.

    It reads only source ids, organization, type, status and encrypted secret
    ciphertext. The dedicated role is NOBYPASSRLS and receives a narrow policy;
    every write happens later under the resolved tenant and normal app role.
    """

    def __init__(self, session: Any) -> None:  # noqa: ANN401 - narrow webhook-role Session
        self._session = session

    def find_connection(self, source_id: uuid.UUID) -> WebhookConnection | None:
        row = self._session.execute(
            select(
                SourceORM.id,
                SourceORM.organization_id,
                SourceORM.source_type,
                SourceORM.status,
            ).where(SourceORM.id == source_id)
        ).first()
        if row is None:
            return None
        encrypted = self._session.execute(
            select(SourceCredentialORM.encrypted_payload).where(
                SourceCredentialORM.source_id == source_id
            )
        ).scalar_one_or_none()
        return WebhookConnection(
            organization_id=row.organization_id,
            source_id=row.id,
            source_type=row.source_type,
            status=row.status,
            encrypted_payload=encrypted,
        )


class SqlAlchemyWebhookEventRepository:
    def __init__(self, session: Any) -> None:  # noqa: ANN401 - Session under RLS
        self._session = session

    def add(self, event: WebhookEvent) -> bool:
        """Insert one delivery; False when (source_id, provider_event_id)
        already exists — the §15.6 dedupe is the DATABASE's decision.

        ONE ``INSERT ... ON CONFLICT DO NOTHING RETURNING id`` statement: a
        duplicate is a successful no-op the transaction survives, so the
        caller can keep reading on the same session (a failed-savepoint
        recovery would poison it under psycopg).
        """
        stmt = (
            pg_insert(WebhookEventORM)
            .values(
                id=event.id,
                organization_id=event.organization_id,
                source_id=event.source_id,
                provider=event.provider,
                topic=event.topic,
                provider_event_id=event.provider_event_id,
                signature_valid=event.signature_valid,
                payload=dict(event.payload),
                body_sha256=event.body_sha256,
                status=event.status,
                workflow_run_id=event.workflow_run_id,
                received_at=event.received_at,
            )
            .on_conflict_do_nothing(index_elements=["source_id", "provider_event_id"])
            .returning(WebhookEventORM.id)
        )
        inserted = self._session.execute(stmt).scalar_one_or_none()
        return inserted is not None

    def find(
        self, source_id: uuid.UUID, provider_event_id: str, org_id: uuid.UUID
    ) -> WebhookEvent | None:
        row = self._session.execute(
            select(WebhookEventORM).where(
                WebhookEventORM.source_id == source_id,
                WebhookEventORM.provider_event_id == provider_event_id,
                WebhookEventORM.organization_id == org_id,
            )
        ).scalar_one_or_none()
        if row is None:
            return None
        return self._to_domain(row)

    def mark_processed(
        self,
        event_id: uuid.UUID,
        org_id: uuid.UUID,
        *,
        workflow_run_id: uuid.UUID,
        at: datetime,
    ) -> None:
        self._session.execute(
            update(WebhookEventORM)
            .where(
                WebhookEventORM.id == event_id,
                WebhookEventORM.organization_id == org_id,
            )
            .values(workflow_run_id=workflow_run_id, status="accepted", processed_at=at)
        )

    def list_for_org(self, org_id: uuid.UUID, *, limit: int = 50) -> list[WebhookEvent]:
        rows = (
            self._session.execute(
                select(WebhookEventORM)
                .where(WebhookEventORM.organization_id == org_id)
                .order_by(WebhookEventORM.received_at.desc())
                .limit(limit)
            )
            .scalars()
            .all()
        )
        return [self._to_domain(row) for row in rows]

    def list_for_source(
        self, org_id: uuid.UUID, source_id: uuid.UUID, *, limit: int = 20
    ) -> list[WebhookEvent]:
        rows = (
            self._session.execute(
                select(WebhookEventORM)
                .where(
                    WebhookEventORM.organization_id == org_id,
                    WebhookEventORM.source_id == source_id,
                )
                .order_by(WebhookEventORM.received_at.desc())
                .limit(limit)
            )
            .scalars()
            .all()
        )
        return [self._to_domain(row) for row in rows]

    def _to_domain(self, row: WebhookEventORM) -> WebhookEvent:
        return WebhookEvent(
            id=row.id,
            organization_id=row.organization_id,
            source_id=row.source_id,
            provider=row.provider,
            topic=row.topic,
            provider_event_id=row.provider_event_id,
            signature_valid=row.signature_valid,
            payload=dict(row.payload or {}),
            body_sha256=row.body_sha256,
            status=row.status,
            workflow_run_id=row.workflow_run_id,
            received_at=row.received_at,
            processed_at=row.processed_at,
        )
