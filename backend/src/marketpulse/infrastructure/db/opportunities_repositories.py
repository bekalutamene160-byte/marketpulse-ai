"""SQL repositories for the opportunity engine (Phase 11, blueprint §10.5).

Same discipline as every repository here: the tenant id is on every query AND
the tenant GUC filters again underneath, writes flush so read-your-own-writes
holds, and rows map to the domain read shapes — the application layer never
sees an ORM. The upsert PRESERVES review state (status, owner_notes,
created_at) and replaces the evidence links in the caller's transaction.

The ``SqlAlchemyOpportunityInputsProvider`` is the composition seam over the
OTHER domains' verified data (Phase 3 catalogue, Phase 10 voice + trends). Its
gather() contract: own product count for the category, the recent feedback
themes (30 days) split negative/positive with their sample sizes, and the
recent trend signals (30 days) whose topic matches the category (the slug or
any of its words appears in the topic — a documented, deterministic, v1 match),
plus the newest evidence timestamp for the domain's freshness component.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from marketpulse.application.ports.opportunities import OpportunitySettingsSnapshot
from marketpulse.domain.opportunities import (
    CategoryInputs,
    EvidenceSnapshot,
    OpportunitySnapshot,
)
from marketpulse.infrastructure.db.models.category import CategoryDefinitionORM
from marketpulse.infrastructure.db.models.opportunities import (
    OpportunityEvidenceORM,
    OpportunityORM,
    OpportunitySettingsORM,
)
from marketpulse.infrastructure.db.models.product import ProductORM
from marketpulse.infrastructure.db.models.trends import (
    FeedbackItemORM,
    FeedbackThemeORM,
    TrendSignalORM,
)


def _to_opportunity(row: OpportunityORM) -> OpportunitySnapshot:
    return OpportunitySnapshot(
        id=row.id,
        organization_id=row.organization_id,
        category_slug=row.category_slug,
        display_name=row.display_name,
        score=float(row.score),
        confidence=float(row.confidence),
        status=row.status,
        score_version=row.score_version,
        factor_breakdown=[dict(item) for item in (row.factor_breakdown or [])],
        why=row.why,
        assumptions=row.assumptions,
        limitations=row.limitations,
        validate_next=row.validate_next,
        owner_notes=row.owner_notes,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _to_evidence(row: OpportunityEvidenceORM) -> EvidenceSnapshot:
    return EvidenceSnapshot(
        id=row.id,
        opportunity_id=row.opportunity_id,
        kind=row.kind,
        source_type=row.source_type,
        ref=dict(row.ref or {}),
        summary=row.summary,
        created_at=row.created_at,
    )


class SqlAlchemyOpportunityRepository:
    """Candidate persistence; review state survives regeneration."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def find_by_category(self, org_id: uuid.UUID, category_slug: str) -> OpportunitySnapshot | None:
        row = self._session.execute(
            select(OpportunityORM).where(
                OpportunityORM.organization_id == org_id,
                OpportunityORM.category_slug == category_slug,
            )
        ).scalar_one_or_none()
        return _to_opportunity(row) if row is not None else None

    def upsert(
        self,
        snapshot: OpportunitySnapshot,
        evidence: Sequence[dict[str, object]],
        *,
        preserve_status: bool,
    ) -> bool:
        """Insert-or-update + evidence replacement (the caller's transaction)."""
        row = self._session.execute(
            select(OpportunityORM).where(
                OpportunityORM.organization_id == snapshot.organization_id,
                OpportunityORM.category_slug == snapshot.category_slug,
            )
        ).scalar_one_or_none()
        created = row is None
        if row is None:
            row = OpportunityORM(
                id=snapshot.id,
                organization_id=snapshot.organization_id,
                category_slug=snapshot.category_slug,
            )
            self._session.add(row)
        row.display_name = snapshot.display_name
        row.score = Decimal(str(snapshot.score))
        row.confidence = Decimal(str(snapshot.confidence))
        row.score_version = snapshot.score_version
        row.factor_breakdown = snapshot.factor_breakdown
        row.why = snapshot.why
        row.assumptions = snapshot.assumptions
        row.limitations = snapshot.limitations
        row.validate_next = snapshot.validate_next
        row.updated_at = snapshot.updated_at
        if not preserve_status:
            row.status = snapshot.status
        if preserve_status and snapshot.owner_notes is not None:
            row.owner_notes = snapshot.owner_notes
        self._session.flush()
        # evidence replacement: delete the old links, insert the new set
        if not created:
            stale = (
                self._session.execute(
                    select(OpportunityEvidenceORM).where(
                        OpportunityEvidenceORM.opportunity_id == row.id
                    )
                )
                .scalars()
                .all()
            )
            for stale_row in stale:
                self._session.delete(stale_row)
        for item in evidence:
            self._session.add(
                OpportunityEvidenceORM(
                    id=uuid.uuid4(),
                    organization_id=snapshot.organization_id,
                    opportunity_id=row.id,
                    kind=item["kind"],
                    source_type=item["source_type"],
                    ref=item["ref"],
                    summary=item["summary"],
                    created_at=snapshot.updated_at,
                )
            )
        self._session.flush()
        return created

    def list(
        self,
        org_id: uuid.UUID,
        *,
        status: str | None = None,
        category_slug: str | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> list[OpportunitySnapshot]:
        stmt = select(OpportunityORM).where(OpportunityORM.organization_id == org_id)
        if status is not None:
            stmt = stmt.where(OpportunityORM.status == status)
        if category_slug is not None:
            stmt = stmt.where(OpportunityORM.category_slug == category_slug)
        stmt = stmt.order_by(OpportunityORM.score.desc()).limit(limit).offset(offset)
        rows = self._session.execute(stmt).scalars().all()
        return [_to_opportunity(r) for r in rows]

    def get(self, opportunity_id: uuid.UUID, org_id: uuid.UUID) -> OpportunitySnapshot | None:
        row = self._session.execute(
            select(OpportunityORM).where(
                OpportunityORM.id == opportunity_id,
                OpportunityORM.organization_id == org_id,
            )
        ).scalar_one_or_none()
        return _to_opportunity(row) if row is not None else None

    def evidence_for(
        self, org_id: uuid.UUID, opportunity_id: uuid.UUID
    ) -> Sequence[EvidenceSnapshot]:
        rows = (
            self._session.execute(
                select(OpportunityEvidenceORM).where(
                    OpportunityEvidenceORM.organization_id == org_id,
                    OpportunityEvidenceORM.opportunity_id == opportunity_id,
                )
            )
            .scalars()
            .all()
        )
        return [_to_evidence(r) for r in rows]

    def set_status(
        self,
        opportunity_id: uuid.UUID,
        org_id: uuid.UUID,
        *,
        status: str,
        owner_notes: str | None,
        at: datetime,
    ) -> bool:
        row = self._session.execute(
            select(OpportunityORM).where(
                OpportunityORM.id == opportunity_id,
                OpportunityORM.organization_id == org_id,
            )
        ).scalar_one_or_none()
        if row is None:
            return False
        row.status = status
        if owner_notes is not None:
            row.owner_notes = owner_notes
        row.updated_at = at
        self._session.flush()
        return True


class SqlAlchemyOpportunitySettingsRepository:
    """The FR-061 configuration row, one per organization."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def _to_snapshot(self, row: OpportunitySettingsORM) -> OpportunitySettingsSnapshot:
        return OpportunitySettingsSnapshot(
            organization_id=row.organization_id,
            weights={k: float(v) for k, v in dict(row.weights or {}).items()},
            fit_categories=[dict(item) for item in (row.fit_categories or [])],
            location=row.location,
            customer_segment=row.customer_segment,
            updated_at=row.updated_at,
        )

    def get(self, org_id: uuid.UUID) -> OpportunitySettingsSnapshot | None:
        row = self._session.execute(
            select(OpportunitySettingsORM).where(OpportunitySettingsORM.organization_id == org_id)
        ).scalar_one_or_none()
        return self._to_snapshot(row) if row is not None else None

    def upsert(
        self,
        org_id: uuid.UUID,
        *,
        weights: dict[str, float],
        fit_categories: list[dict[str, object]],
        location: str | None,
        customer_segment: str | None,
        at: datetime,
    ) -> OpportunitySettingsSnapshot:
        row = self._session.execute(
            select(OpportunitySettingsORM).where(OpportunitySettingsORM.organization_id == org_id)
        ).scalar_one_or_none()
        if row is None:
            row = OpportunitySettingsORM(id=uuid.uuid4(), organization_id=org_id, created_at=at)
            self._session.add(row)
        row.weights = weights
        row.fit_categories = fit_categories
        row.location = location
        row.customer_segment = customer_segment
        row.updated_at = at
        self._session.flush()
        return self._to_snapshot(row)


class SqlAlchemyOpportunityInputsProvider:
    """Gathers the REAL evidence for one fit category (the composition seam)."""

    #: How far back evidence counts as recent (freshness is computed on top).
    RECENT_DAYS = 30

    def __init__(self, session: Session) -> None:
        self._session = session

    def gather(self, org_id: uuid.UUID, category_slug: str) -> CategoryInputs:
        cutoff = datetime.now(UTC) - timedelta(days=self.RECENT_DAYS)

        display = (
            self._session.execute(
                select(CategoryDefinitionORM.display_name).where(
                    CategoryDefinitionORM.organization_id == org_id,
                    CategoryDefinitionORM.slug == category_slug,
                )
            ).scalar_one_or_none()
            or category_slug
        )

        product_count = int(
            self._session.execute(
                select(func.count())
                .select_from(ProductORM)
                .join(CategoryDefinitionORM, ProductORM.category_id == CategoryDefinitionORM.id)
                .where(
                    ProductORM.organization_id == org_id,
                    CategoryDefinitionORM.slug == category_slug,
                )
            ).scalar_one()
        )

        theme_rows = (
            self._session.execute(
                select(FeedbackThemeORM).where(
                    FeedbackThemeORM.organization_id == org_id,
                    FeedbackThemeORM.category_slug == category_slug,
                    FeedbackThemeORM.created_at >= cutoff,
                )
            )
            .scalars()
            .all()
        )
        # §10.3: mixed themes carry disagreement/ambiguity — an unmet-need
        # signal too, not a satisfied customer. Only purely positive themes
        # are the contrary evidence. Preserve exact item URLs for provenance.
        negative = tuple(
            (row.theme, int(row.sample_size))
            for row in theme_rows
            if row.stance in ("negative", "mixed")
        )
        positive = tuple(
            (row.theme, int(row.sample_size)) for row in theme_rows if row.stance == "positive"
        )
        evidence_ids_by_theme: dict[uuid.UUID, list[uuid.UUID]] = {}
        all_evidence_ids: set[uuid.UUID] = set()
        for theme in theme_rows:
            parsed_ids: list[uuid.UUID] = []
            for raw_id in (theme.evidence_item_ids or [])[:20]:
                try:
                    parsed_id = uuid.UUID(str(raw_id))
                except (TypeError, ValueError):
                    continue
                parsed_ids.append(parsed_id)
                all_evidence_ids.add(parsed_id)
            evidence_ids_by_theme[theme.id] = parsed_ids
        # One bounded batch query for every theme, not one query per theme.
        feedback_items = (
            self._session.execute(
                select(FeedbackItemORM)
                .where(
                    FeedbackItemORM.organization_id == org_id,
                    FeedbackItemORM.id.in_(all_evidence_ids),
                )
                .limit(min(len(all_evidence_ids), 1000))
            )
            .scalars()
            .all()
            if all_evidence_ids
            else []
        )
        feedback_by_id = {item.id: item for item in feedback_items}
        feedback_evidence: list[dict[str, object]] = []
        for theme in theme_rows:
            linked_items = [
                feedback_by_id[item_id]
                for item_id in evidence_ids_by_theme.get(theme.id, [])
                if item_id in feedback_by_id
            ][:20]
            feedback_evidence.append(
                {
                    "theme": theme.theme,
                    "theme_id": str(theme.id),
                    "stance": theme.stance,
                    "evidence_items": [
                        {
                            "id": str(item.id),
                            "source_name": item.source_name,
                            "source_url": item.source_url,
                            "published_at": str(item.published_at),
                        }
                        for item in linked_items
                    ],
                }
            )

        trend_rows = (
            self._session.execute(
                select(TrendSignalORM).where(
                    TrendSignalORM.organization_id == org_id,
                    TrendSignalORM.collected_at >= cutoff,
                )
            )
            .scalars()
            .all()
        )
        slug_words = {word for word in category_slug.lower().replace("-", " ").split() if word}
        matching_trends = [
            row for row in trend_rows if self._topic_matches(row.topic, slug_words, category_slug)
        ]
        trends = tuple(
            (row.topic, float(row.value), bool(row.is_small_sample)) for row in matching_trends
        )
        trend_evidence: tuple[dict[str, object], ...] = tuple(
            {
                "id": str(row.id),
                "topic": row.topic,
                "source_name": row.source_name,
                "source_url": row.source_url,
                "geography": row.geography,
                "measure": row.measure,
                "unit": row.unit,
                "collected_at": str(row.collected_at),
            }
            for row in matching_trends
        )

        newest: datetime | None = None
        if theme_rows:
            newest = max(row.created_at for row in theme_rows)
        if trend_rows:
            candidate = max(row.collected_at for row in trend_rows)
            newest = candidate if newest is None else max(newest, candidate)

        return CategoryInputs(
            category_slug=category_slug,
            display_name=display,
            business_fit=0.5,  # the service merges the owner's per-category fit
            product_count=product_count,
            negative_themes=negative,
            positive_themes=positive,
            trend_signals=trends,
            newest_evidence_at=newest,
            feedback_evidence=tuple(feedback_evidence),
            trend_evidence=trend_evidence,
        )

    @staticmethod
    def _topic_matches(topic: str, slug_words: set[str], category_slug: str) -> bool:
        """Deterministic v1 match: the slug or any of its words in the topic."""
        lowered = topic.lower()
        if category_slug.lower() in lowered:
            return True
        topic_words = {word for word in lowered.replace("-", " ").split() if word}
        return bool(slug_words & topic_words)
