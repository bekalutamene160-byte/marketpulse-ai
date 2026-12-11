"""Import-batch repositories: evidence metadata and collection runs (Phase 4).

Same discipline as the catalogue repositories: tenant id on every query, entities
in and out, and ``session.flush()`` after every write so read-your-own-writes
holds inside one unit of work (``autoflush=False`` — the live catalogue test
proved a plain ``add`` is invisible to a same-transaction SELECT). Flush emits
pending SQL inside the CURRENT transaction and never commits, so unit-of-work
and rollback semantics are unchanged.

RLS note (ADR-0022): every query filters ``organization_id`` explicitly AND the
session's tenant GUC filters rows again underneath — the repository filter is
for correct results, the policy is for isolation.
"""

from __future__ import annotations

import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from marketpulse.domain.entities import CollectionRun, CollectionRunItem, EvidenceItem
from marketpulse.infrastructure.db.models.collection_run import CollectionRunORM
from marketpulse.infrastructure.db.models.collection_run_item import CollectionRunItemORM
from marketpulse.infrastructure.db.models.evidence_item import EvidenceItemORM


def _to_evidence(row: EvidenceItemORM) -> EvidenceItem:
    return EvidenceItem(
        id=row.id,
        organization_id=row.organization_id,
        source_id=row.source_id,
        kind=row.kind,
        original_filename=row.original_filename,
        content_type=row.content_type,
        size_bytes=row.size_bytes,
        checksum_sha256=row.checksum_sha256,
        storage_key=row.storage_key,
        created_by=row.created_by,
        created_at=row.created_at,
    )


def _to_run(row: CollectionRunORM) -> CollectionRun:
    return CollectionRun(
        id=row.id,
        organization_id=row.organization_id,
        source_id=row.source_id,
        run_type=row.run_type,
        status=row.status,
        attempt=row.attempt,
        records_seen=row.records_seen,
        records_accepted=row.records_accepted,
        records_rejected=row.records_rejected,
        error_classification=row.error_classification,
        evidence_id=row.evidence_id,
        mapping_fingerprint=row.mapping_fingerprint,
        started_at=row.started_at,
        finished_at=row.finished_at,
    )


def _to_item(row: CollectionRunItemORM) -> CollectionRunItem:
    return CollectionRunItem(
        id=row.id,
        organization_id=row.organization_id,
        run_id=row.run_id,
        row_index=row.row_index,
        status=row.status,
        error_code=row.error_code,
        error_reason=row.error_reason,
        external_id=row.external_id,
        product_id=row.product_id,
    )


class SqlAlchemyEvidenceRepository:
    """Metadata rows for stored raw artifacts (bytes live in EvidenceStorage)."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def add(self, item: EvidenceItem) -> None:
        self._session.add(
            EvidenceItemORM(
                id=item.id,
                organization_id=item.organization_id,
                source_id=item.source_id,
                kind=item.kind,
                original_filename=item.original_filename,
                content_type=item.content_type,
                size_bytes=item.size_bytes,
                checksum_sha256=item.checksum_sha256,
                storage_key=item.storage_key,
                created_by=item.created_by,
                created_at=item.created_at,
            )
        )
        self._session.flush()  # read-your-own-writes: see module docstring

    def get(self, evidence_id: uuid.UUID, org_id: uuid.UUID) -> EvidenceItem | None:
        row = self._session.execute(
            select(EvidenceItemORM).where(
                EvidenceItemORM.id == evidence_id,
                EvidenceItemORM.organization_id == org_id,
            )
        ).scalar_one_or_none()
        return _to_evidence(row) if row is not None else None


class SqlAlchemyCollectionRunRepository:
    """Import/collection batch history with per-row outcomes (blueprint 7.4)."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def add(self, run: CollectionRun) -> None:
        self._session.add(self._to_orm(run))
        self._session.flush()  # read-your-own-writes: see module docstring

    def update(self, run: CollectionRun) -> None:
        row = self._session.execute(
            select(CollectionRunORM).where(
                CollectionRunORM.id == run.id,
                CollectionRunORM.organization_id == run.organization_id,
            )
        ).scalar_one_or_none()
        if row is None:
            raise ValueError(f"collection run {run.id} disappeared mid-transaction")
        row.run_type = run.run_type
        row.status = run.status
        row.attempt = run.attempt
        row.records_seen = run.records_seen
        row.records_accepted = run.records_accepted
        row.records_rejected = run.records_rejected
        row.error_classification = run.error_classification
        row.evidence_id = run.evidence_id
        row.mapping_fingerprint = run.mapping_fingerprint
        row.started_at = run.started_at
        row.finished_at = run.finished_at
        self._session.flush()

    def add_items(self, items: list[CollectionRunItem]) -> None:
        if not items:
            return
        self._session.add_all(
            CollectionRunItemORM(
                id=item.id,
                organization_id=item.organization_id,
                run_id=item.run_id,
                row_index=item.row_index,
                status=item.status,
                error_code=item.error_code,
                error_reason=item.error_reason,
                external_id=item.external_id,
                product_id=item.product_id,
            )
            for item in items
        )
        self._session.flush()

    def get(self, run_id: uuid.UUID, org_id: uuid.UUID) -> CollectionRun | None:
        row = self._session.execute(
            select(CollectionRunORM).where(
                CollectionRunORM.id == run_id,
                CollectionRunORM.organization_id == org_id,
            )
        ).scalar_one_or_none()
        return _to_run(row) if row is not None else None

    def list_for_organization(
        self,
        org_id: uuid.UUID,
        *,
        source_id: uuid.UUID | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> list[CollectionRun]:
        stmt = select(CollectionRunORM).where(CollectionRunORM.organization_id == org_id)
        if source_id is not None:
            stmt = stmt.where(CollectionRunORM.source_id == source_id)
        stmt = stmt.order_by(CollectionRunORM.started_at.desc(), CollectionRunORM.id)
        stmt = stmt.limit(limit).offset(offset)
        return [_to_run(r) for r in self._session.execute(stmt).scalars().all()]

    def list_items(
        self,
        run_id: uuid.UUID,
        org_id: uuid.UUID,
        *,
        status: str | None = None,
        limit: int = 500,
        offset: int = 0,
    ) -> list[CollectionRunItem]:
        stmt = select(CollectionRunItemORM).where(
            CollectionRunItemORM.run_id == run_id,
            CollectionRunItemORM.organization_id == org_id,
        )
        if status is not None:
            stmt = stmt.where(CollectionRunItemORM.status == status)
        stmt = stmt.order_by(CollectionRunItemORM.row_index).limit(limit).offset(offset)
        return [_to_item(r) for r in self._session.execute(stmt).scalars().all()]

    def count_for_source(self, org_id: uuid.UUID, *, source_id: uuid.UUID, run_type: str) -> int:
        """Attempts so far for one source and run type (per-attempt history)."""
        stmt = (
            select(func.count())
            .select_from(CollectionRunORM)
            .where(
                CollectionRunORM.organization_id == org_id,
                CollectionRunORM.source_id == source_id,
                CollectionRunORM.run_type == run_type,
            )
        )
        return int(self._session.execute(stmt).scalar_one())

    def find_completed(
        self, org_id: uuid.UUID, *, source_id: uuid.UUID, fingerprint: str
    ) -> CollectionRun | None:
        """The idempotency lookup (blueprint 8.4): latest finished run, same key."""
        row = self._session.execute(
            select(CollectionRunORM)
            .where(
                CollectionRunORM.organization_id == org_id,
                CollectionRunORM.source_id == source_id,
                CollectionRunORM.mapping_fingerprint == fingerprint,
                CollectionRunORM.status == "completed",
            )
            .order_by(CollectionRunORM.started_at.desc(), CollectionRunORM.id)
            .limit(1)
        ).scalar_one_or_none()
        return _to_run(row) if row is not None else None

    @staticmethod
    def _to_orm(run: CollectionRun) -> CollectionRunORM:
        return CollectionRunORM(
            id=run.id,
            organization_id=run.organization_id,
            source_id=run.source_id,
            run_type=run.run_type,
            status=run.status,
            attempt=run.attempt,
            records_seen=run.records_seen,
            records_accepted=run.records_accepted,
            records_rejected=run.records_rejected,
            error_classification=run.error_classification,
            evidence_id=run.evidence_id,
            mapping_fingerprint=run.mapping_fingerprint,
            started_at=run.started_at,
            finished_at=run.finished_at,
        )


def count_evidence_for_organization(session: Session, org_id: uuid.UUID) -> int:
    """Small helper for readiness/diagnostics; unused by the import use case itself."""
    stmt = (
        select(func.count())
        .select_from(EvidenceItemORM)
        .where(EvidenceItemORM.organization_id == org_id)
    )
    return int(session.execute(stmt).scalar_one())
