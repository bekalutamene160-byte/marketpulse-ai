"""SQL repositories for trends and customer voice (Phase 10, blueprint §10.3/10.4).

Same discipline as every repository here: the tenant id is on every query AND
the tenant GUC filters again underneath (the repository filter is for correct
results, RLS is for isolation), and writes flush so read-your-own-writes holds
inside one unit of work. Rows map to the domain read shapes — the application
layer never sees an ORM. The natural-key inserts catch the unique violation
via SAVEPOINT and report False (a duplicate is a NORMAL outcome of idempotent
ingestion, not an error). Theme regeneration runs in the caller's transaction:
delete the scope, insert the new set, flush.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import date
from decimal import Decimal

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from marketpulse.domain.feedback import FeedbackItemSnapshot, FeedbackThemeSnapshot
from marketpulse.domain.trends import TrendSnapshot
from marketpulse.infrastructure.db.models.trends import (
    FeedbackItemORM,
    FeedbackThemeORM,
    TrendSignalORM,
)


def _to_trend(row: TrendSignalORM) -> TrendSnapshot:
    return TrendSnapshot(
        id=row.id,
        organization_id=row.organization_id,
        topic=row.topic,
        geography=row.geography,
        period_start=row.period_start,
        period_end=row.period_end,
        source_name=row.source_name,
        source_url=row.source_url,
        measure=row.measure,
        unit=row.unit,
        value=row.value,
        methodology=row.methodology,
        limitations=row.limitations,
        sample_metadata=dict(row.sample_metadata) if row.sample_metadata else None,
        is_small_sample=row.is_small_sample,
        collected_at=row.collected_at,
        created_at=row.created_at,
    )


def _to_item(row: FeedbackItemORM) -> FeedbackItemSnapshot:
    return FeedbackItemSnapshot(
        id=row.id,
        organization_id=row.organization_id,
        source_name=row.source_name,
        source_url=row.source_url,
        external_ref=row.external_ref,
        published_at=row.published_at,
        text=row.text,
        permission_basis=row.permission_basis,
        reuse_permitted=row.reuse_permitted,
        product_id=row.product_id,
        category_slug=row.category_slug,
        collected_at=row.collected_at,
        created_at=row.created_at,
    )


def _to_theme(row: FeedbackThemeORM) -> FeedbackThemeSnapshot:
    return FeedbackThemeSnapshot(
        id=row.id,
        organization_id=row.organization_id,
        theme=row.theme,
        stance=row.stance,
        sample_size=row.sample_size,
        method=row.method,
        extractor_version=row.extractor_version,
        evidence_item_ids=[str(i) for i in (row.evidence_item_ids or [])],
        confidence=str(row.confidence),
        is_small_sample=row.is_small_sample,
        limitations=row.limitations,
        scope_key=row.scope_key,
        product_id=row.product_id,
        category_slug=row.category_slug,
        created_at=row.created_at,
    )


class SqlAlchemyTrendRepository:
    """Trend persistence; idempotency via the natural unique index."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def find_by_key(
        self,
        org_id: uuid.UUID,
        *,
        topic: str,
        geography: str,
        period_start: date,
        period_end: date,
        source_name: str,
    ) -> TrendSnapshot | None:
        row = self._session.execute(
            select(TrendSignalORM).where(
                TrendSignalORM.organization_id == org_id,
                TrendSignalORM.topic == topic,
                TrendSignalORM.geography == geography,
                TrendSignalORM.period_start == period_start,
                TrendSignalORM.period_end == period_end,
                TrendSignalORM.source_name == source_name,
            )
        ).scalar_one_or_none()
        return _to_trend(row) if row is not None else None

    def create(self, snapshot: TrendSnapshot) -> bool:
        row = TrendSignalORM(
            id=snapshot.id,
            organization_id=snapshot.organization_id,
            topic=snapshot.topic,
            geography=snapshot.geography,
            period_start=snapshot.period_start,
            period_end=snapshot.period_end,
            source_name=snapshot.source_name,
            source_url=snapshot.source_url,
            measure=snapshot.measure,
            unit=snapshot.unit,
            value=snapshot.value,
            methodology=snapshot.methodology,
            limitations=snapshot.limitations,
            sample_metadata=snapshot.sample_metadata,
            is_small_sample=snapshot.is_small_sample,
            collected_at=snapshot.collected_at,
        )
        self._session.add(row)
        try:
            with self._session.begin_nested():  # SAVEPOINT: a duplicate must
                self._session.flush()  # not poison the caller's tx
        except IntegrityError:
            return False
        return True

    def list(
        self,
        org_id: uuid.UUID,
        *,
        topic: str | None = None,
        geography: str | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> list[TrendSnapshot]:
        stmt = select(TrendSignalORM).where(TrendSignalORM.organization_id == org_id)
        if topic is not None:
            stmt = stmt.where(TrendSignalORM.topic == topic)
        if geography is not None:
            stmt = stmt.where(TrendSignalORM.geography == geography)
        stmt = stmt.order_by(TrendSignalORM.created_at.desc()).limit(limit).offset(offset)
        rows = self._session.execute(stmt).scalars().all()
        return [_to_trend(r) for r in rows]

    def get(self, signal_id: uuid.UUID, org_id: uuid.UUID) -> TrendSnapshot | None:
        row = self._session.execute(
            select(TrendSignalORM).where(
                TrendSignalORM.id == signal_id, TrendSignalORM.organization_id == org_id
            )
        ).scalar_one_or_none()
        return _to_trend(row) if row is not None else None

    def delete(self, signal_id: uuid.UUID, org_id: uuid.UUID) -> bool:
        row = self._session.execute(
            select(TrendSignalORM).where(
                TrendSignalORM.id == signal_id,
                TrendSignalORM.organization_id == org_id,
            )
        ).scalar_one_or_none()
        if row is None:
            return False
        self._session.delete(row)
        self._session.flush()
        return True


class SqlAlchemyFeedbackItemRepository:
    """Sanitized evidence persistence; dedupe via (org, source, external_ref)."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def find_by_ref(
        self, org_id: uuid.UUID, source_name: str, external_ref: str
    ) -> FeedbackItemSnapshot | None:
        row = self._session.execute(
            select(FeedbackItemORM).where(
                FeedbackItemORM.organization_id == org_id,
                FeedbackItemORM.source_name == source_name,
                FeedbackItemORM.external_ref == external_ref,
            )
        ).scalar_one_or_none()
        return _to_item(row) if row is not None else None

    def create(self, snapshot: FeedbackItemSnapshot) -> bool:
        row = FeedbackItemORM(
            id=snapshot.id,
            organization_id=snapshot.organization_id,
            source_name=snapshot.source_name,
            source_url=snapshot.source_url,
            external_ref=snapshot.external_ref,
            published_at=snapshot.published_at,
            text=snapshot.text,
            permission_basis=snapshot.permission_basis,
            reuse_permitted=snapshot.reuse_permitted,
            product_id=snapshot.product_id,
            category_slug=snapshot.category_slug,
            collected_at=snapshot.collected_at,
        )
        self._session.add(row)
        try:
            with self._session.begin_nested():  # SAVEPOINT: a duplicate must
                self._session.flush()  # not poison the caller's tx
        except IntegrityError:
            return False
        return True

    def list(
        self,
        org_id: uuid.UUID,
        *,
        product_id: uuid.UUID | None = None,
        category_slug: str | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> list[FeedbackItemSnapshot]:
        stmt = select(FeedbackItemORM).where(FeedbackItemORM.organization_id == org_id)
        if product_id is not None:
            stmt = stmt.where(FeedbackItemORM.product_id == product_id)
        if category_slug is not None:
            stmt = stmt.where(FeedbackItemORM.category_slug == category_slug)
        stmt = stmt.order_by(FeedbackItemORM.created_at.desc()).limit(limit).offset(offset)
        rows = self._session.execute(stmt).scalars().all()
        return [_to_item(r) for r in rows]

    def list_for_scope(
        self,
        org_id: uuid.UUID,
        *,
        product_id: uuid.UUID | None,
        category_slug: str | None,
    ) -> Sequence[FeedbackItemSnapshot]:
        stmt = select(FeedbackItemORM).where(FeedbackItemORM.organization_id == org_id)
        if product_id is not None:
            stmt = stmt.where(FeedbackItemORM.product_id == product_id)
        if category_slug is not None:
            stmt = stmt.where(FeedbackItemORM.category_slug == category_slug)
        stmt = stmt.order_by(FeedbackItemORM.published_at.asc()).limit(1000)
        rows = self._session.execute(stmt).scalars().all()
        return [_to_item(r) for r in rows]

    def delete(self, item_id: uuid.UUID, org_id: uuid.UUID) -> bool:
        row = self._session.execute(
            select(FeedbackItemORM).where(
                FeedbackItemORM.id == item_id,
                FeedbackItemORM.organization_id == org_id,
            )
        ).scalar_one_or_none()
        if row is None:
            return False
        self._session.delete(row)
        self._session.flush()
        return True


class SqlAlchemyFeedbackThemeRepository:
    """The DERIVED themes; regeneration replaces a scope atomically (FR-052)."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def list(
        self,
        org_id: uuid.UUID,
        *,
        product_id: uuid.UUID | None = None,
        category_slug: str | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> list[FeedbackThemeSnapshot]:
        stmt = select(FeedbackThemeORM).where(FeedbackThemeORM.organization_id == org_id)
        if product_id is not None:
            stmt = stmt.where(FeedbackThemeORM.product_id == product_id)
        if category_slug is not None:
            stmt = stmt.where(FeedbackThemeORM.category_slug == category_slug)
        stmt = (
            stmt.order_by(FeedbackThemeORM.sample_size.desc(), FeedbackThemeORM.theme.asc())
            .limit(limit)
            .offset(offset)
        )
        rows = self._session.execute(stmt).scalars().all()
        return [_to_theme(r) for r in rows]

    def replace_scope(
        self,
        org_id: uuid.UUID,
        *,
        scope_key: str,
        product_id: uuid.UUID | None,
        category_slug: str | None,
        themes: Sequence[FeedbackThemeSnapshot],
    ) -> int:
        """Delete the scope's themes, insert the new set (caller's transaction)."""
        self._session.execute(
            delete(FeedbackThemeORM).where(
                FeedbackThemeORM.organization_id == org_id,
                FeedbackThemeORM.scope_key == scope_key,
            )
        )
        for snapshot in themes:
            self._session.add(
                FeedbackThemeORM(
                    id=snapshot.id,
                    organization_id=snapshot.organization_id,
                    theme=snapshot.theme,
                    stance=snapshot.stance,
                    sample_size=snapshot.sample_size,
                    method=snapshot.method,
                    extractor_version=snapshot.extractor_version,
                    evidence_item_ids=list(snapshot.evidence_item_ids),
                    confidence=Decimal(snapshot.confidence),
                    is_small_sample=snapshot.is_small_sample,
                    limitations=snapshot.limitations,
                    scope_key=snapshot.scope_key,
                    product_id=snapshot.product_id,
                    category_slug=snapshot.category_slug,
                    created_at=snapshot.created_at,
                )
            )
        try:
            self._session.flush()
        except IntegrityError:
            raise
        return len(themes)

    def get(self, theme_id: uuid.UUID, org_id: uuid.UUID) -> FeedbackThemeSnapshot | None:
        row = self._session.execute(
            select(FeedbackThemeORM).where(
                FeedbackThemeORM.id == theme_id,
                FeedbackThemeORM.organization_id == org_id,
            )
        ).scalar_one_or_none()
        return _to_theme(row) if row is not None else None
