"""SQL repositories for competitor intelligence (Phase 7, blueprint 7.4).

Every read and write is tenant-scoped by the explicit ``organization_id``
argument (RLS is the second layer, ADR-0022). Rows map to the port read shapes
(:class:`CompetitorSnapshot`, :class:`CoverageRow`,
:class:`DiscoveryRequestSnapshot`) — the application layer never sees an ORM.
Writes flush (read-your-own-writes) so a service can read its own writes in
the same transaction without a round-trip surprise.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from marketpulse.application.ports.competitors import (
    CompetitorSnapshot,
    CoverageRow,
    DiscoveryRequestSnapshot,
)
from marketpulse.infrastructure.db.models.competitor import (
    CompetitorCategoryCoverageORM,
    CompetitorORM,
    DiscoveryRequestORM,
)
from marketpulse.infrastructure.db.models.source import SourceORM


def _to_competitor(row: CompetitorORM) -> CompetitorSnapshot:
    return CompetitorSnapshot(
        id=row.id,
        organization_id=row.organization_id,
        name=row.name,
        canonical_url=row.canonical_url,
        market=row.market,
        notes=row.notes,
        lifecycle=row.lifecycle,
        classification=row.classification,
        origin=row.origin,
        verification=row.verification,
        verified_at=row.verified_at,
        decided_at=row.decided_at,
        discovery_request_id=row.discovery_request_id,
        discovery_evidence=row.discovery_evidence,
        unresolved_questions=tuple(row.unresolved_questions or []),
        discovered_at=row.discovered_at,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _to_coverage(row: CompetitorCategoryCoverageORM) -> CoverageRow:
    return CoverageRow(
        id=row.id,
        organization_id=row.organization_id,
        competitor_id=row.competitor_id,
        category_slug=row.category_slug,
        status=row.status,
        confidence=row.confidence,
        evidence=row.evidence,
        verified_at=row.verified_at,
    )


def _to_request(row: DiscoveryRequestORM) -> DiscoveryRequestSnapshot:
    slugs = row.category_slugs if isinstance(row.category_slugs, list) else []
    return DiscoveryRequestSnapshot(
        id=row.id,
        organization_id=row.organization_id,
        entry_path=row.entry_path,
        market=row.market,
        business_type=row.business_type,
        category_slugs=tuple(str(s) for s in slugs),
        query=row.query,
        status=row.status,
        provider=row.provider,
        error_code=row.error_code,
        error_message=row.error_message,
        candidates_found=row.candidates_found,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


class SqlAlchemyCompetitorRepository:
    """Lifecycle reads + targeted updates on ``competitors`` (tenant-scoped)."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def get_snapshot(
        self, competitor_id: uuid.UUID, org_id: uuid.UUID
    ) -> CompetitorSnapshot | None:
        row = self._session.execute(
            select(CompetitorORM).where(
                CompetitorORM.id == competitor_id,
                CompetitorORM.organization_id == org_id,
            )
        ).scalar_one_or_none()
        return _to_competitor(row) if row is not None else None

    def find_by_url(self, org_id: uuid.UUID, canonical_url: str) -> CompetitorSnapshot | None:
        row = self._session.execute(
            select(CompetitorORM).where(
                CompetitorORM.organization_id == org_id,
                CompetitorORM.canonical_url == canonical_url,
            )
        ).scalar_one_or_none()
        return _to_competitor(row) if row is not None else None

    def list_for_organization(
        self,
        org_id: uuid.UUID,
        *,
        lifecycle: str | None = None,
        search: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[CompetitorSnapshot]:
        stmt = select(CompetitorORM).where(CompetitorORM.organization_id == org_id)
        if lifecycle is not None:
            stmt = stmt.where(CompetitorORM.lifecycle == lifecycle)
        if search:
            pattern = f"%{search.lower()}%"
            stmt = stmt.where(CompetitorORM.name.ilike(pattern))
        stmt = stmt.order_by(CompetitorORM.created_at.desc()).limit(limit).offset(offset)
        rows = self._session.execute(stmt).scalars().all()
        return [_to_competitor(r) for r in rows]

    def list_for_request(
        self, request_id: uuid.UUID, org_id: uuid.UUID
    ) -> list[CompetitorSnapshot]:
        rows = (
            self._session.execute(
                select(CompetitorORM)
                .where(
                    CompetitorORM.organization_id == org_id,
                    CompetitorORM.discovery_request_id == request_id,
                )
                .order_by(CompetitorORM.created_at.asc())
            )
            .scalars()
            .all()
        )
        return [_to_competitor(r) for r in rows]

    def create(
        self,
        *,
        competitor_id: uuid.UUID,
        org_id: uuid.UUID,
        name: str,
        canonical_url: str | None,
        market: str | None,
        notes: str | None,
        lifecycle: str,
        classification: str,
        origin: str,
        verification: dict[str, Any] | None,
        verified_at: datetime | None,
        decided_at: datetime | None,
        discovery_request_id: uuid.UUID | None = None,
        discovery_evidence: dict[str, Any] | None = None,
        unresolved_questions: list[str] | None = None,
        discovered_at: datetime | None = None,
    ) -> None:
        self._session.add(
            CompetitorORM(
                id=competitor_id,
                organization_id=org_id,
                name=name,
                canonical_url=canonical_url,
                market=market,
                notes=notes,
                lifecycle=lifecycle,
                classification=classification,
                origin=origin,
                verification=verification,
                verified_at=verified_at,
                decided_at=decided_at,
                discovery_request_id=discovery_request_id,
                discovery_evidence=discovery_evidence,
                unresolved_questions=unresolved_questions,
                discovered_at=discovered_at,
            )
        )
        self._session.flush()  # read-your-own-writes

    def set_lifecycle(
        self,
        competitor_id: uuid.UUID,
        org_id: uuid.UUID,
        lifecycle: str,
        *,
        decided_at: datetime | None,
    ) -> None:
        row = self._require(competitor_id, org_id)
        row.lifecycle = lifecycle
        if decided_at is not None:
            row.decided_at = decided_at
        self._session.flush()

    def record_verification(
        self,
        competitor_id: uuid.UUID,
        org_id: uuid.UUID,
        *,
        verification: dict[str, Any],
        verified_at: datetime,
        lifecycle: str,
    ) -> None:
        row = self._require(competitor_id, org_id)
        row.verification = verification
        row.verified_at = verified_at
        row.lifecycle = lifecycle
        self._session.flush()

    def update_details(
        self,
        competitor_id: uuid.UUID,
        org_id: uuid.UUID,
        *,
        name: str | None,
        market: str | None,
        notes: str | None,
        classification: str | None,
    ) -> None:
        row = self._require(competitor_id, org_id)
        if name is not None:
            row.name = name
        if market is not None:
            row.market = market
        if notes is not None:
            row.notes = notes
        if classification is not None:
            row.classification = classification
        self._session.flush()

    def delete(self, competitor_id: uuid.UUID, org_id: uuid.UUID) -> None:
        row = self._require(competitor_id, org_id)
        self._session.delete(row)
        self._session.flush()

    def monitored_source_id(self, competitor_id: uuid.UUID, org_id: uuid.UUID) -> uuid.UUID | None:
        row = self._session.execute(
            select(SourceORM.id).where(
                SourceORM.organization_id == org_id,
                SourceORM.competitor_id == competitor_id,
            )
        ).first()
        return row[0] if row is not None else None

    def _require(self, competitor_id: uuid.UUID, org_id: uuid.UUID) -> CompetitorORM:
        row = self._session.execute(
            select(CompetitorORM).where(
                CompetitorORM.id == competitor_id,
                CompetitorORM.organization_id == org_id,
            )
        ).scalar_one_or_none()
        if row is None:
            raise ValueError(f"competitor {competitor_id} not visible to org {org_id}")
        return row


class SqlAlchemyCoverageRepository:
    """The per-category coverage facts (upsert = one row per competitor+slug)."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def list_for_competitor(self, org_id: uuid.UUID, competitor_id: uuid.UUID) -> list[CoverageRow]:
        rows = (
            self._session.execute(
                select(CompetitorCategoryCoverageORM)
                .where(
                    CompetitorCategoryCoverageORM.organization_id == org_id,
                    CompetitorCategoryCoverageORM.competitor_id == competitor_id,
                )
                .order_by(CompetitorCategoryCoverageORM.category_slug.asc())
            )
            .scalars()
            .all()
        )
        return [_to_coverage(r) for r in rows]

    def upsert(
        self,
        *,
        row_id: uuid.UUID,
        org_id: uuid.UUID,
        competitor_id: uuid.UUID,
        category_slug: str,
        status: str,
        confidence: str | None,
        evidence: dict[str, Any] | None,
        verified_at: datetime | None,
    ) -> None:
        row = self._session.execute(
            select(CompetitorCategoryCoverageORM).where(
                CompetitorCategoryCoverageORM.organization_id == org_id,
                CompetitorCategoryCoverageORM.competitor_id == competitor_id,
                CompetitorCategoryCoverageORM.category_slug == category_slug,
            )
        ).scalar_one_or_none()
        if row is None:
            self._session.add(
                CompetitorCategoryCoverageORM(
                    id=row_id,
                    organization_id=org_id,
                    competitor_id=competitor_id,
                    category_slug=category_slug,
                    status=status,
                    confidence=confidence,
                    evidence=evidence,
                    verified_at=verified_at,
                )
            )
        else:
            row.status = status
            row.confidence = confidence
            row.evidence = evidence
            row.verified_at = verified_at
        self._session.flush()


class SqlAlchemyDiscoveryRequestRepository:
    """The §8.6 workflow rows."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def get_snapshot(
        self, request_id: uuid.UUID, org_id: uuid.UUID
    ) -> DiscoveryRequestSnapshot | None:
        row = self._session.execute(
            select(DiscoveryRequestORM).where(
                DiscoveryRequestORM.id == request_id,
                DiscoveryRequestORM.organization_id == org_id,
            )
        ).scalar_one_or_none()
        return _to_request(row) if row is not None else None

    def list_recent(self, org_id: uuid.UUID, *, limit: int = 20) -> list[DiscoveryRequestSnapshot]:
        rows = (
            self._session.execute(
                select(DiscoveryRequestORM)
                .where(DiscoveryRequestORM.organization_id == org_id)
                .order_by(DiscoveryRequestORM.created_at.desc(), DiscoveryRequestORM.id.desc())
                .limit(max(1, min(int(limit), 100)))
            )
            .scalars()
            .all()
        )
        return [_to_request(row) for row in rows]

    def create(
        self,
        *,
        request_id: uuid.UUID,
        org_id: uuid.UUID,
        entry_path: str,
        market: str | None,
        business_type: str | None,
        category_slugs: Sequence[str],
        query: str | None,
        provider: str | None,
    ) -> None:
        self._session.add(
            DiscoveryRequestORM(
                id=request_id,
                organization_id=org_id,
                entry_path=entry_path,
                market=market,
                business_type=business_type,
                category_slugs=list(category_slugs),
                query=query,
                provider=provider,
                status="requested",
            )
        )
        self._session.flush()

    def set_status(
        self,
        request_id: uuid.UUID,
        org_id: uuid.UUID,
        status: str,
        *,
        error_code: str | None = None,
        error_message: str | None = None,
        candidates_found: int | None = None,
    ) -> None:
        row = self._session.execute(
            select(DiscoveryRequestORM).where(
                DiscoveryRequestORM.id == request_id,
                DiscoveryRequestORM.organization_id == org_id,
            )
        ).scalar_one_or_none()
        if row is None:
            raise ValueError(f"discovery request {request_id} not visible to org {org_id}")
        row.status = status
        if error_code is not None:
            row.error_code = error_code
        if error_message is not None:
            row.error_message = error_message
        if candidates_found is not None:
            row.candidates_found = candidates_found
        self._session.flush()
