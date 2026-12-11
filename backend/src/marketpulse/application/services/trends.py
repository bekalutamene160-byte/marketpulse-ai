"""The trends + customer voice use cases (Phase 10, blueprint §10.3/§10.4).

Two services, one discipline each:

``TrendsService`` (§10.4): ingest VALIDATED normalized payloads (methodology
and limitations are mandatory — FR-050), idempotently (the natural key makes
re-ingestion a no-op, reported honestly in the outcome counts), and read them
back with every provenance field the exit gate demands.

``FeedbackService`` (§10.3): ingest items through the privacy filter (the
sanitizer runs BEFORE storage — the database never sees raw text), keep the
observed evidence (items) strictly separate from the derived interpretation
(themes), and regenerate a scope's themes DETERMINISTICALLY from its items:
same items → same themes, replaced atomically (FR-052's links + FR-053's
observed/inferred split). Item TEXT is returned only where the source permits
reuse — otherwise metadata only (§14's "privacy and permission controls").

Both services audit their ingestions (the owner's decision to bring external
data in IS a decision) and use the caller's clock. No I/O beyond the ports.
"""

from __future__ import annotations

import uuid
from typing import Any

from marketpulse.application.ports.trends import (
    FeedbackItemRepository,
    FeedbackThemeRepository,
    IngestOutcome,
    TrendRepository,
)
from marketpulse.application.services.audit import AuditService
from marketpulse.core.clock import Clock
from marketpulse.core.errors import AppError, ErrorCode
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.audit import AuditAction
from marketpulse.domain.feedback import (
    EXTRACTOR_METHOD,
    EXTRACTOR_VERSION,
    THEME_LIMITATIONS,
    FeedbackError,
    FeedbackItemPayload,
    FeedbackItemSnapshot,
    FeedbackThemeSnapshot,
    extract_themes,
    sanitize_text,
)
from marketpulse.domain.feedback import (
    scope_key as feedback_scope_key,
)
from marketpulse.domain.feedback import (
    validate_payload as validate_feedback_payload,
)
from marketpulse.domain.trends import (
    TREND_NOT_FOUND,
    TrendError,
    TrendSignalPayload,
    TrendSnapshot,
    is_small_sample,
)
from marketpulse.domain.trends import (
    validate_payload as validate_trend_payload,
)


def _trend_from_domain(exc: TrendError) -> AppError:
    return AppError(
        ErrorCode.VALIDATION_ERROR,
        exc.message,
        status_code=422,
        diagnostic=exc.error_code,
    )


def _feedback_from_domain(exc: FeedbackError) -> AppError:
    return AppError(
        ErrorCode.VALIDATION_ERROR,
        exc.message,
        status_code=422,
        diagnostic=exc.error_code,
    )


class TrendsService:
    """Ingest and read global trend signals (§10.4)."""

    def __init__(
        self,
        *,
        trends: TrendRepository,
        audit: AuditService,
        clock: Clock,
    ) -> None:
        self._trends = trends
        self._audit = audit
        self._clock = clock

    def ingest(self, ctx: TenantContext, payloads: list[TrendSignalPayload]) -> IngestOutcome:
        """Validated, idempotent ingestion (FR-050 + §7.5 idempotency)."""
        now = self._clock.utcnow()
        created = 0
        duplicates = 0
        rejected = 0
        for payload in payloads:
            problems = validate_trend_payload(payload)
            if problems:
                rejected += 1
                continue
            existing = self._trends.find_by_key(
                ctx.organization_id,
                topic=payload.topic.strip(),
                geography=payload.geography.strip(),
                period_start=payload.period_start,
                period_end=payload.period_end,
                source_name=payload.source_name.strip(),
            )
            if existing is not None:
                duplicates += 1
                continue
            inserted = self._trends.create(
                TrendSnapshot(
                    id=uuid.uuid4(),
                    organization_id=ctx.organization_id,
                    topic=payload.topic.strip(),
                    geography=payload.geography.strip(),
                    period_start=payload.period_start,
                    period_end=payload.period_end,
                    source_name=payload.source_name.strip(),
                    source_url=payload.source_url,
                    measure=payload.measure,
                    unit=payload.unit,
                    value=payload.value,
                    methodology=payload.methodology.strip(),
                    limitations=payload.limitations.strip(),
                    sample_metadata=payload.sample_metadata,
                    is_small_sample=is_small_sample(payload),
                    collected_at=now,
                    created_at=now,
                )
            )
            if not inserted:  # a concurrent ingest won the unique index
                duplicates += 1
                continue
            created += 1
        if created > 0:
            self._audit.record(
                ctx=ctx,
                action=AuditAction.TRENDS_INGESTED,
                entity_type="trend_signals",
                entity_id=uuid.uuid4(),  # the batch decision; counts in metadata
                metadata={"created": created, "duplicates": duplicates, "rejected": rejected},
            )
        return IngestOutcome(created=created, duplicates=duplicates, rejected=rejected)

    def list(
        self,
        ctx: TenantContext,
        *,
        topic: str | None = None,
        geography: str | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> list[TrendSnapshot]:
        return self._trends.list(
            ctx.organization_id, topic=topic, geography=geography, limit=limit, offset=offset
        )

    def get(self, ctx: TenantContext, signal_id: uuid.UUID) -> TrendSnapshot:
        snapshot = self._trends.get(signal_id, ctx.organization_id)
        if snapshot is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                "The trend signal does not exist for this organization.",
                status_code=404,
                diagnostic=f"{TREND_NOT_FOUND}: {signal_id}",
            )
        return snapshot

    def delete(self, ctx: TenantContext, signal_id: uuid.UUID) -> None:
        """v9.2: the undo of a wrong or duplicated trend row (owner request)."""
        deleted = self._trends.delete(signal_id, ctx.organization_id)
        if not deleted:
            raise AppError(
                ErrorCode.NOT_FOUND,
                "The trend signal does not exist for this organization.",
                status_code=404,
                diagnostic=f"{TREND_NOT_FOUND}: {signal_id}",
            )
        self._audit.record(
            ctx=ctx,
            action=AuditAction.TREND_DELETED,
            entity_type="trend_signals",
            entity_id=signal_id,
        )


class FeedbackService:
    """Ingest sanitized evidence and derive themes (§10.3)."""

    def __init__(
        self,
        *,
        items: FeedbackItemRepository,
        themes: FeedbackThemeRepository,
        audit: AuditService,
        clock: Clock,
    ) -> None:
        self._items = items
        self._themes = themes
        self._audit = audit
        self._clock = clock

    def ingest(self, ctx: TenantContext, payloads: list[FeedbackItemPayload]) -> IngestOutcome:
        """Validated, SANITIZED, idempotent ingestion (FR-051)."""
        now = self._clock.utcnow()
        created = 0
        duplicates = 0
        rejected = 0
        for payload in payloads:
            problems = validate_feedback_payload(payload)
            if problems:
                rejected += 1
                continue
            if (
                self._items.find_by_ref(
                    ctx.organization_id,
                    payload.source_name.strip(),
                    payload.external_ref.strip(),
                )
                is not None
            ):
                duplicates += 1
                continue
            inserted = self._items.create(
                FeedbackItemSnapshot(
                    id=uuid.uuid4(),
                    organization_id=ctx.organization_id,
                    source_name=payload.source_name.strip(),
                    source_url=payload.source_url,
                    external_ref=payload.external_ref.strip(),
                    published_at=payload.published_at,
                    text=sanitize_text(payload.text),  # privacy filter BEFORE storage
                    permission_basis=payload.permission_basis.strip(),
                    reuse_permitted=payload.reuse_permitted,
                    product_id=payload.product_id,
                    category_slug=payload.category_slug,
                    collected_at=now,
                    created_at=now,
                )
            )
            if not inserted:  # a concurrent ingest won the unique index
                duplicates += 1
                continue
            created += 1
        if created > 0:
            self._audit.record(
                ctx=ctx,
                action=AuditAction.FEEDBACK_INGESTED,
                entity_type="feedback_items",
                entity_id=uuid.uuid4(),  # the batch decision; counts in metadata
                metadata={"created": created, "duplicates": duplicates, "rejected": rejected},
            )
        return IngestOutcome(created=created, duplicates=duplicates, rejected=rejected)

    def regenerate_themes(
        self,
        ctx: TenantContext,
        *,
        product_id: uuid.UUID | None,
        category_slug: str | None,
    ) -> dict[str, Any]:
        """Deterministic re-extraction for one scope (FR-052 + ADR-009).

        The items of the scope (already sanitized) are the ONLY input: same
        items → same themes, replaced atomically. An empty scope yields zero
        themes — never an invented one.
        """
        items = self._items.list_for_scope(
            ctx.organization_id, product_id=product_id, category_slug=category_slug
        )
        extracted = extract_themes([(item.id, item.text) for item in items])
        now = self._clock.utcnow()
        scope = feedback_scope_key(product_id=product_id, category_slug=category_slug)
        snapshots = [
            FeedbackThemeSnapshot(
                id=uuid.uuid4(),
                organization_id=ctx.organization_id,
                theme=t.theme,
                stance=t.stance,
                sample_size=t.sample_size,
                method=EXTRACTOR_METHOD,
                extractor_version=EXTRACTOR_VERSION,
                evidence_item_ids=[str(i) for i in t.evidence_item_ids],
                confidence=str(t.confidence),
                is_small_sample=t.is_small_sample,
                limitations=THEME_LIMITATIONS,
                scope_key=scope,
                product_id=product_id,
                category_slug=category_slug,
                created_at=now,
            )
            for t in extracted
        ]
        count = self._themes.replace_scope(
            ctx.organization_id,
            scope_key=scope,
            product_id=product_id,
            category_slug=category_slug,
            themes=snapshots,
        )
        return {
            "scope_key": scope,
            "items_considered": len(items),
            "themes": count,
            "extractor_version": EXTRACTOR_VERSION,
        }

    def list_items(
        self,
        ctx: TenantContext,
        *,
        product_id: uuid.UUID | None = None,
        category_slug: str | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        """The OBSERVED evidence (FR-053), with §14's privacy controls.

        Text is returned only where the source permits reuse; otherwise the
        item appears with its metadata and an honest `text_included: false`.
        """
        rows = self._items.list(
            ctx.organization_id,
            product_id=product_id,
            category_slug=category_slug,
            limit=limit,
            offset=offset,
        )
        return [
            {
                "id": str(item.id),
                "external_ref": item.external_ref,
                "source_name": item.source_name,
                "source_url": item.source_url,
                "published_at": item.published_at.isoformat(),
                "permission_basis": item.permission_basis,
                "reuse_permitted": item.reuse_permitted,
                "text_included": item.reuse_permitted,
                "text": item.text if item.reuse_permitted else None,
                "product_id": str(item.product_id) if item.product_id else None,
                "category_slug": item.category_slug,
            }
            for item in rows
        ]

    def delete_item(self, ctx: TenantContext, item_id: uuid.UUID) -> None:
        """v9.2: remove one customer-voice item (owner request).

        Themes are DERIVED from items; a deleted item simply stops counting on
        the next regenerate — no hidden cascade needed.
        """
        deleted = self._items.delete(item_id, ctx.organization_id)
        if not deleted:
            raise AppError(
                ErrorCode.NOT_FOUND,
                "The feedback item does not exist for this organization.",
                status_code=404,
                diagnostic=f"FEEDBACK_ITEM_NOT_FOUND: {item_id}",
            )
        self._audit.record(
            ctx=ctx,
            action=AuditAction.FEEDBACK_DELETED,
            entity_type="feedback_items",
            entity_id=item_id,
        )

    def list_themes(
        self,
        ctx: TenantContext,
        *,
        product_id: uuid.UUID | None = None,
        category_slug: str | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> list[FeedbackThemeSnapshot]:
        return self._themes.list(
            ctx.organization_id,
            product_id=product_id,
            category_slug=category_slug,
            limit=limit,
            offset=offset,
        )
