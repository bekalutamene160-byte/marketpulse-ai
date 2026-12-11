"""Web-source lifecycle repositories (Phase 6): statuses, capabilities, schedule.

Same discipline as every repository here (see ``import_repositories.py``): the
tenant id is on every query AND the tenant GUC filters again underneath (the
repository filter is for correct results, RLS is for isolation), and every
write flushes so read-your-own-writes holds inside one unit of work.

The one deliberate exception is :meth:`SqlAlchemyWebSourceRepository.
list_organizations_with_due` — the dispatcher sweep's cross-tenant DISCOVERY
(ids only). It runs without a tenant GUC and relies on the narrow migration-
0006 read policy (``sources_sync_discovery``: approved + due rows only), the
exact pattern migration 0005 established for the outbox. Every real read and
every write still happens per-org under that org's GUC.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from marketpulse.application.ports.web_collection import (
    SourceCapabilityRow,
    SourceSnapshot,
)
from marketpulse.core.errors import AppError, ErrorCode
from marketpulse.infrastructure.db.models.source import SourceORM
from marketpulse.infrastructure.db.models.source_capability import SourceCapabilityORM


def _to_snapshot(row: SourceORM) -> SourceSnapshot:
    return SourceSnapshot(
        id=row.id,
        organization_id=row.organization_id,
        name=row.name,
        source_type=row.source_type,
        is_customer_owned=row.is_customer_owned,
        status=row.status,
        source_url=row.source_url,
        capability_report=row.capability_report,
        last_inspected_at=row.last_inspected_at,
        last_sync_at=row.last_sync_at,
        last_sync_ok_at=row.last_sync_ok_at,
        last_sync_error_code=row.last_sync_error_code,
        last_sync_error_message=row.last_sync_error_message,
        sync_failure_streak=row.sync_failure_streak,
        sync_cadence_seconds=row.sync_cadence_seconds,
        next_sync_at=row.next_sync_at,
        sync_category_slug=row.sync_category_slug,
        created_at=row.created_at,
        updated_at=row.updated_at,
        competitor_id=row.competitor_id,
    )


def _require_web_row(session: Session, source_id: uuid.UUID, org_id: uuid.UUID) -> SourceORM:
    row = session.execute(
        select(SourceORM).where(
            SourceORM.id == source_id,
            SourceORM.organization_id == org_id,
        )
    ).scalar_one_or_none()
    if row is None:
        raise ValueError(f"source {source_id} not visible to org {org_id}")
    return row


class SqlAlchemyWebSourceRepository:
    """Lifecycle reads + targeted updates on ``sources`` (tenant-scoped)."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def get_snapshot(self, source_id: uuid.UUID, org_id: uuid.UUID) -> SourceSnapshot | None:
        row = self._session.execute(
            select(SourceORM).where(
                SourceORM.id == source_id,
                SourceORM.organization_id == org_id,
            )
        ).scalar_one_or_none()
        return _to_snapshot(row) if row is not None else None

    def find_by_org_and_url(self, org_id: uuid.UUID, source_url: str) -> SourceSnapshot | None:
        row = self._session.execute(
            select(SourceORM).where(
                SourceORM.organization_id == org_id,
                SourceORM.source_url == source_url,
            )
        ).scalar_one_or_none()
        return _to_snapshot(row) if row is not None else None

    def _flush_new_source(self) -> None:
        """Flush the pending insert; a duplicate store URL is a 409, never a 500.

        ``uq_sources_org_url`` (migration 0002) guarantees one store URL per org.
        The service pre-checks and raises the friendly CONFLICT first; this
        catch is the race fallback (two connects at the same instant). The
        transaction rollback stays with the request's session dependency, which
        already rolls back on ANY exception leaving the handler.
        """
        try:
            self._session.flush()  # read-your-own-writes
        except IntegrityError as exc:
            raise AppError(
                ErrorCode.CONFLICT,
                "A store at this URL is already connected in this workspace.",
                status_code=409,
                diagnostic="uq_sources_org_url violated on source insert",
            ) from exc

    def register_web(
        self,
        source: SourceSnapshot,
        *,
        cadence_seconds: int | None,
        next_sync_at: datetime | None,
    ) -> None:
        self._session.add(
            SourceORM(
                id=source.id,
                organization_id=source.organization_id,
                name=source.name,
                source_type="web",
                is_customer_owned=source.is_customer_owned,
                status=source.status,
                source_url=source.source_url,
                capability_report=source.capability_report,
                sync_category_slug=source.sync_category_slug,
                sync_cadence_seconds=cadence_seconds,
                next_sync_at=next_sync_at,
                competitor_id=source.competitor_id,
            )
        )
        self._flush_new_source()

    def register_api(
        self,
        source: SourceSnapshot,
        *,
        next_sync_at: datetime | None,
    ) -> None:
        """Insert an authorized-API source row (Phase 14, FR-010).

        Same table, same lifecycle columns; v1 API sources are webhook-driven
        plus manual sync — ``next_sync_at`` stays NULL so the dispatcher's WEB
        sweep (which filters source_type='web') never picks them up.
        """
        self._session.add(
            SourceORM(
                id=source.id,
                organization_id=source.organization_id,
                name=source.name,
                source_type="api",
                is_customer_owned=source.is_customer_owned,
                status=source.status,
                source_url=source.source_url,
                capability_report=source.capability_report,
                sync_category_slug=source.sync_category_slug,
                sync_cadence_seconds=None,
                next_sync_at=next_sync_at,
                competitor_id=source.competitor_id,
            )
        )
        self._flush_new_source()

    def set_status(self, source_id: uuid.UUID, org_id: uuid.UUID, status: str) -> None:
        row = _require_web_row(self._session, source_id, org_id)
        row.status = status
        self._session.flush()

    def delete_source(self, source_id: uuid.UUID, org_id: uuid.UUID) -> bool:
        """Disconnect: the row goes away; credentials/events cascade (FR-015)."""
        row = _require_web_row(self._session, source_id, org_id)
        self._session.delete(row)
        self._session.flush()
        return True

    def record_inspection(
        self,
        source_id: uuid.UUID,
        org_id: uuid.UUID,
        *,
        report: dict[str, Any],
        status: str,
        inspected_at: datetime,
    ) -> None:
        row = _require_web_row(self._session, source_id, org_id)
        row.capability_report = report
        row.status = status
        row.last_inspected_at = inspected_at
        self._session.flush()

    def set_schedule(
        self,
        source_id: uuid.UUID,
        org_id: uuid.UUID,
        *,
        cadence_seconds: int | None,
        next_sync_at: datetime | None,
        category_slug: str | None,
    ) -> None:
        row = _require_web_row(self._session, source_id, org_id)
        row.sync_cadence_seconds = cadence_seconds
        row.next_sync_at = next_sync_at
        row.sync_category_slug = category_slug
        self._session.flush()

    def record_sync_outcome(
        self,
        source_id: uuid.UUID,
        org_id: uuid.UUID,
        *,
        ok: bool,
        at: datetime,
        error_code: str | None,
        error_message: str | None,
        failure_streak: int,
        next_sync_at: datetime | None,
    ) -> None:
        row = _require_web_row(self._session, source_id, org_id)
        row.last_sync_at = at
        if ok:
            row.last_sync_ok_at = at
            row.last_sync_error_code = None
            row.last_sync_error_message = None
        else:
            row.last_sync_error_code = error_code
            row.last_sync_error_message = error_message
        row.sync_failure_streak = failure_streak
        row.next_sync_at = next_sync_at
        self._session.flush()

    def list_due(self, org_id: uuid.UUID, *, now: datetime, limit: int) -> list[SourceSnapshot]:
        stmt = (
            select(SourceORM)
            .where(
                SourceORM.organization_id == org_id,
                SourceORM.source_type == "web",
                SourceORM.status == "approved",
                SourceORM.next_sync_at.is_not(None),
                SourceORM.next_sync_at <= now,
            )
            .order_by(SourceORM.next_sync_at)
            .limit(limit)
        )
        return [_to_snapshot(r) for r in self._session.execute(stmt).scalars().all()]

    def list_organizations_with_due(self, *, now: datetime, limit: int) -> list[uuid.UUID]:
        """Dispatcher DISCOVERY: ids only, through the 0006 narrow read policy."""
        stmt = (
            select(SourceORM.organization_id)
            .where(
                SourceORM.source_type == "web",
                SourceORM.status == "approved",
                SourceORM.next_sync_at.is_not(None),
                SourceORM.next_sync_at <= now,
            )
            .distinct()
            .limit(limit)
        )
        return list(self._session.execute(stmt).scalars().all())


class SqlAlchemySourceCapabilityRepository:
    """The per-ability CURRENT state, replaced atomically per inspection."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def replace_for_source(
        self, org_id: uuid.UUID, source_id: uuid.UUID, rows: list[SourceCapabilityRow]
    ) -> None:
        self._session.execute(
            delete(SourceCapabilityORM).where(
                SourceCapabilityORM.organization_id == org_id,
                SourceCapabilityORM.source_id == source_id,
            )
        )
        self._session.add_all(
            SourceCapabilityORM(
                id=uuid.uuid4(),
                organization_id=org_id,
                source_id=source_id,
                capability=row.capability,
                status=row.status,
                detail=row.detail,
                verified_at=row.verified_at,
            )
            for row in rows
        )
        self._session.flush()

    def list_for_source(self, org_id: uuid.UUID, source_id: uuid.UUID) -> list[SourceCapabilityRow]:
        rows = (
            self._session.execute(
                select(SourceCapabilityORM).where(
                    SourceCapabilityORM.organization_id == org_id,
                    SourceCapabilityORM.source_id == source_id,
                )
            )
            .scalars()
            .all()
        )
        return [
            SourceCapabilityRow(
                source_id=row.source_id,
                capability=row.capability,
                status=row.status,
                detail=row.detail,
                verified_at=row.verified_at,
            )
            for row in rows
        ]
