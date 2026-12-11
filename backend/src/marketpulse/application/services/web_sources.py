"""Web source intake: register → inspect → approve/pause/resume (Phase 6).

The owner-approval lifecycle of blueprint 8.2 in one use case:

1. ``register`` — validate the URL SHAPE (scheme/structure; the network-level
   SSRF checks run at inspection time, on every resolved address), create the
   source with ``status=pending``. A pending source can never sync: the status
   filter in the due sweep and the collection service's approval check both
   enforce it.
2. ``inspect`` — run the connector's bounded discovery and PERSIST the honest
   result: the full report (samples, robots, page counts) as a JSONB snapshot,
   the per-ability current state in ``source_capabilities``, status
   ``inspected``. A forbidden URL or access denial is REPORTED, not swallowed:
   forbidden destinations mark the source ``blocked`` and raise 422; transient
   fetch failures raise 503 and change nothing (a retry can succeed later).
3. ``approve`` — the gate itself: requires a completed inspection, sets
   ``approved`` and (optionally) the sync cadence, with ``next_sync_at``
   computed from now. Without a cadence the source is manual-sync only.
4. ``pause``/``resume`` — the owner may stop and restart monitoring at any
   time (9.4); a paused source is skipped by the due sweep by status filter.

Every state change is audited. Writes are owner/admin only (router guard).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from marketpulse.application.ports.catalogue import CategoryRepository
from marketpulse.application.ports.sources import InspectRequest
from marketpulse.application.ports.web_collection import (
    SourceCapabilityRepository,
    SourceCapabilityRow,
    SourceSnapshot,
    WebInspector,
    WebSourceRepository,
)
from marketpulse.application.services.audit import AuditService
from marketpulse.core.clock import Clock
from marketpulse.core.errors import AppError, ErrorCode
from marketpulse.core.ids import new_id
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.audit import AuditAction
from marketpulse.domain.web_collection import (
    URL_DESTINATION_FORBIDDEN,
    URL_SCHEME_FORBIDDEN,
    CapabilityStatus,
    SourceStatus,
    TransientFetchError,
    UrlPolicyError,
    WebCapability,
    WebCollectPolicy,
    validate_public_url,
)

#: Schedule bounds: hourly at the fastest (9.4's conservative default is daily),
#: weekly at the slowest anything meaningful. Config keeps a say too.
MIN_CADENCE_SECONDS = 3_600
MAX_CADENCE_SECONDS = 604_800
_MAX_SOURCE_NAME_CHARS = 120

_STATUS_APPROVED = SourceStatus.APPROVED.value
_STATUS_BLOCKED = SourceStatus.BLOCKED.value
_STATUS_INSPECTED = SourceStatus.INSPECTED.value
_STATUS_PAUSED = SourceStatus.PAUSED.value
_STATUS_PENDING = SourceStatus.PENDING.value


@dataclass(frozen=True, slots=True)
class WebSourceRegistered:
    """The registration outcome: the source exists, pending inspection."""

    source_id: uuid.UUID
    name: str
    source_url: str
    status: str


class WebSourceIntakeService:
    """Owner-facing lifecycle for public-website sources (owner/admin writes)."""

    def __init__(
        self,
        *,
        web_sources: WebSourceRepository,
        capabilities: SourceCapabilityRepository,
        categories: CategoryRepository,
        audit: AuditService,
        clock: Clock,
        inspection_policy: WebCollectPolicy,
    ) -> None:
        self._web_sources = web_sources
        self._capabilities = capabilities
        self._categories = categories
        self._audit = audit
        self._clock = clock
        self._policy = inspection_policy

    # --- 1) register ----------------------------------------------------------
    def register(
        self,
        ctx: TenantContext,
        *,
        name: str,
        source_url: str,
        is_customer_owned: bool = True,
    ) -> WebSourceRegistered:
        """Create a pending web source (URL shape validated; network at inspect).

        The URL is stored exactly as given (normalized whitespace only) so the
        capability report can show it verbatim; the SSRF destination check runs
        at inspection time, on the RESOLVED addresses, which is where it means
        something.
        """
        clean_name = (name or "").strip()
        if not clean_name or len(clean_name) > _MAX_SOURCE_NAME_CHARS:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "A source name of 1..120 characters is required.",
                status_code=422,
                diagnostic=f"web source name {clean_name!r}",
            )
        clean_url = (source_url or "").strip()
        try:
            parts = validate_public_url(clean_url)
        except UrlPolicyError as exc:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                exc.message,
                status_code=422,
                diagnostic=f"web source url rejected ({exc.error_code})",
            ) from None
        normalized = f"{parts.scheme}://{parts.netloc}{parts.path or ''}"
        if parts.query:
            normalized += f"?{parts.query}"
        created_at = self._clock.utcnow()
        snapshot = SourceSnapshot(
            id=new_id(),
            organization_id=ctx.organization_id,
            name=clean_name,
            source_type="web",
            sync_category_slug=None,
            created_at=created_at,
            updated_at=created_at,
            is_customer_owned=is_customer_owned,
            status=_STATUS_PENDING,
            source_url=normalized,
            capability_report=None,
            last_inspected_at=None,
            last_sync_at=None,
            last_sync_ok_at=None,
            last_sync_error_code=None,
            last_sync_error_message=None,
            sync_failure_streak=0,
            sync_cadence_seconds=None,
            next_sync_at=None,
        )
        self._web_sources.register_web(snapshot, cadence_seconds=None, next_sync_at=None)
        self._audit.record(
            ctx=ctx,
            action=AuditAction.SOURCE_CREATED,
            entity_type="source",
            entity_id=snapshot.id,
            metadata={"source_type": "web", "host": parts.hostname or ""},
        )
        return WebSourceRegistered(
            source_id=snapshot.id,
            name=clean_name,
            source_url=normalized,
            status=_STATUS_PENDING,
        )

    # --- 1b) monitored source setup (Phase 7 competitor approval) -------------
    def register_monitored(
        self,
        ctx: TenantContext,
        *,
        name: str,
        source_url: str,
        competitor_id: uuid.UUID,
        category_slug: str,
        verification_report: dict[str, Any] | None,
        cadence_seconds: int | None,
    ) -> SourceSnapshot:
        """Create the APPROVED web source behind a competitor's approval (ADR-010).

        The owner's competitor approval IS the explicit approval gate: candidate
        verification already ran the SAME bounded inspection (its honest report
        travels with the source as the capability report — carried over, never
        fabricated), and the cadence schedules recurring collection. The source
        is customer-unowned from birth (8.7: competitor data never mixes).
        """
        clean_url = (source_url or "").strip()
        try:
            parts = validate_public_url(clean_url)
        except UrlPolicyError as exc:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                exc.message,
                status_code=422,
                diagnostic=f"web source url rejected ({exc.error_code})",
            ) from None
        normalized = f"{parts.scheme}://{parts.netloc}{parts.path or ''}"
        if parts.query:
            normalized += f"?{parts.query}"
        category = self._categories.get_by_slug(category_slug, ctx.organization_id)
        if category is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                "The category does not exist for this organization.",
                status_code=404,
                diagnostic=f"monitoring setup: unknown category slug {category_slug!r}",
            )
        cadence = self._validated_cadence(cadence_seconds)
        now = self._clock.utcnow()
        snapshot = SourceSnapshot(
            id=new_id(),
            organization_id=ctx.organization_id,
            name=(name or "").strip()[:_MAX_SOURCE_NAME_CHARS] or name.strip(),
            source_type="web",
            sync_category_slug=category_slug,
            is_customer_owned=False,
            status=_STATUS_APPROVED,
            source_url=normalized,
            capability_report=verification_report,
            last_inspected_at=None,
            last_sync_at=None,
            last_sync_ok_at=None,
            last_sync_error_code=None,
            last_sync_error_message=None,
            sync_failure_streak=0,
            sync_cadence_seconds=cadence,
            next_sync_at=None if cadence is None else _plus_seconds(now, cadence),
            created_at=now,
            updated_at=now,
            competitor_id=competitor_id,
        )
        self._web_sources.register_web(
            snapshot, cadence_seconds=cadence, next_sync_at=snapshot.next_sync_at
        )
        self._audit.record(
            ctx=ctx,
            action=AuditAction.SOURCE_APPROVED,
            entity_type="source",
            entity_id=snapshot.id,
            metadata={
                "via": "competitor_approval",
                "competitor_id": str(competitor_id),
                "cadence_seconds": cadence,
                "category_slug": category_slug,
            },
        )
        created = self._web_sources.get_snapshot(snapshot.id, ctx.organization_id)
        if created is None:  # unrepresentable: just inserted in this transaction
            raise AppError(
                ErrorCode.INTERNAL_ERROR,
                "Source registration vanished mid-transaction.",
                status_code=500,
            )
        return created

    def update_cadence(
        self, ctx: TenantContext, source_id: uuid.UUID, cadence_seconds: int | None
    ) -> SourceSnapshot:
        """Edit the schedule of an approved/paused source (competitor profile)."""
        snapshot = self._require_web_source(ctx, source_id)
        if snapshot.status not in (_STATUS_APPROVED, _STATUS_PAUSED):
            raise AppError(
                ErrorCode.CONFLICT,
                "Only an approved or paused source has an editable schedule.",
                status_code=409,
                diagnostic=f"source {source_id} status {snapshot.status}",
            )
        cadence = self._validated_cadence(cadence_seconds)
        now = self._clock.utcnow()
        self._web_sources.set_schedule(
            source_id,
            ctx.organization_id,
            cadence_seconds=cadence,
            next_sync_at=None if cadence is None else _plus_seconds(now, cadence),
            category_slug=snapshot.sync_category_slug,
        )
        self._audit.record(
            ctx=ctx,
            action=AuditAction.SOURCE_SCHEDULE_UPDATED,
            entity_type="source",
            entity_id=source_id,
            metadata={"cadence_seconds": cadence},
        )
        updated = self._web_sources.get_snapshot(source_id, ctx.organization_id)
        if updated is None:  # unrepresentable: just updated it in this transaction
            raise AppError(
                ErrorCode.INTERNAL_ERROR,
                "Source update vanished mid-transaction.",
                status_code=500,
            )
        return updated

    # --- 2) inspect -------------------------------------------------------------
    def inspect(
        self, ctx: TenantContext, source_id: uuid.UUID, *, connector: WebInspector
    ) -> dict[str, Any]:
        """Bounded discovery; persist the honest report (8.2 steps 1-7)."""
        snapshot = self._require_web_source(ctx, source_id)
        if snapshot.status == _STATUS_PAUSED:
            raise AppError(
                ErrorCode.CONFLICT,
                "Resume the source before inspecting it.",
                status_code=409,
                diagnostic=f"source {source_id} is paused",
            )
        now = self._clock.utcnow()
        try:
            report = connector.inspect_detailed(InspectRequest(source_url=snapshot.source_url))
        except UrlPolicyError as exc:
            if exc.error_code in (URL_SCHEME_FORBIDDEN, URL_DESTINATION_FORBIDDEN):
                # The destination itself is forbidden: the source cannot ever be
                # inspected — mark it blocked so the UI says so, permanently.
                self._web_sources.record_inspection(
                    source_id,
                    ctx.organization_id,
                    report={"error": exc.error_code, "message": exc.message},
                    status=_STATUS_BLOCKED,
                    inspected_at=now,
                )
                self._audit.record(
                    ctx=ctx,
                    action=AuditAction.SOURCE_INSPECTED,
                    entity_type="source",
                    entity_id=source_id,
                    metadata={"error": exc.error_code},
                )
                raise self._inspection_failed(exc.error_code, exc.message) from None
            # Denials (robots/403) are reported WITHOUT blocking the source: a
            # site may deny today and permit tomorrow; the owner decides.
            self._web_sources.record_inspection(
                source_id,
                ctx.organization_id,
                report={"error": exc.error_code, "message": exc.message},
                status=snapshot.status,
                inspected_at=now,
            )
            self._audit.record(
                ctx=ctx,
                action=AuditAction.SOURCE_INSPECTED,
                entity_type="source",
                entity_id=source_id,
                metadata={"error": exc.error_code},
            )
            raise self._inspection_failed(exc.error_code, exc.message) from None
        except TransientFetchError as exc:
            # Network-level failure: nothing about the source changed; a retry
            # can succeed. 503, not 422 — the input was fine.
            raise AppError(
                ErrorCode.SERVICE_UNAVAILABLE,
                "The inspection could not reach the site; try again shortly.",
                status_code=503,
                diagnostic=f"inspect fetch failed ({exc.error_code})",
            ) from None

        self._web_sources.record_inspection(
            source_id,
            ctx.organization_id,
            report=report,
            status=_STATUS_INSPECTED,
            inspected_at=now,
        )
        self._capabilities.replace_for_source(
            ctx.organization_id,
            source_id,
            self._capability_rows(source_id, report, now),
        )
        self._audit.record(
            ctx=ctx,
            action=AuditAction.SOURCE_INSPECTED,
            entity_type="source",
            entity_id=source_id,
            metadata={
                "pages_fetched": report.get("pages_fetched"),
                "products": len(report.get("samples", [])),
            },
        )
        return report

    # --- 3) approve (the gate) ----------------------------------------------------
    def approve(
        self,
        ctx: TenantContext,
        source_id: uuid.UUID,
        *,
        category_slug: str,
        cadence_seconds: int | None,
    ) -> SourceSnapshot:
        """Activate the source; optional cadence schedules recurring sync (8.2.8).

        The category binding is REQUIRED: collection records validate against
        it, and both ``sync-now`` and the dispatcher sweep read this binding.
        """
        category = self._categories.get_by_slug(category_slug, ctx.organization_id)
        if category is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                "The category does not exist for this organization.",
                status_code=404,
                diagnostic=f"approve: unknown category slug {category_slug!r}",
            )
        snapshot = self._require_web_source(ctx, source_id)
        if snapshot.status not in (_STATUS_INSPECTED, _STATUS_PENDING, _STATUS_BLOCKED):
            raise AppError(
                ErrorCode.CONFLICT,
                f"A {snapshot.status} source cannot be approved.",
                status_code=409,
                diagnostic=f"source {source_id} status {snapshot.status}",
            )
        if snapshot.capability_report is None or "error" in snapshot.capability_report:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "Approve requires a completed inspection without a blocking error.",
                status_code=422,
                diagnostic=f"source {source_id} has no usable capability report",
            )
        cadence = self._validated_cadence(cadence_seconds)
        now = self._clock.utcnow()
        self._web_sources.set_status(source_id, ctx.organization_id, _STATUS_APPROVED)
        next_sync = None if cadence is None else _plus_seconds(now, cadence)
        self._web_sources.set_schedule(
            source_id,
            ctx.organization_id,
            cadence_seconds=cadence,
            next_sync_at=next_sync,
            category_slug=category_slug,
        )
        self._audit.record(
            ctx=ctx,
            action=AuditAction.SOURCE_APPROVED,
            entity_type="source",
            entity_id=source_id,
            metadata={"cadence_seconds": cadence, "category_slug": category_slug},
        )
        updated = self._web_sources.get_snapshot(source_id, ctx.organization_id)
        if updated is None:  # unrepresentable: just updated it in this transaction
            raise AppError(
                ErrorCode.INTERNAL_ERROR,
                "Source update vanished mid-transaction.",
                status_code=500,
            )
        return updated

    # --- 4) pause / resume ---------------------------------------------------------
    def pause(self, ctx: TenantContext, source_id: uuid.UUID) -> SourceSnapshot:
        snapshot = self._require_web_source(ctx, source_id)
        if snapshot.status != _STATUS_APPROVED:
            raise AppError(
                ErrorCode.CONFLICT,
                "Only an approved source can be paused.",
                status_code=409,
                diagnostic=f"source {source_id} status {snapshot.status}",
            )
        self._web_sources.set_status(source_id, ctx.organization_id, _STATUS_PAUSED)
        self._audit.record(
            ctx=ctx,
            action=AuditAction.SOURCE_PAUSED,
            entity_type="source",
            entity_id=source_id,
        )
        updated = self._web_sources.get_snapshot(source_id, ctx.organization_id)
        if updated is None:  # unrepresentable: just updated it in this transaction
            raise AppError(
                ErrorCode.INTERNAL_ERROR,
                "Source update vanished mid-transaction.",
                status_code=500,
            )
        return updated

    def resume(self, ctx: TenantContext, source_id: uuid.UUID) -> SourceSnapshot:
        snapshot = self._require_web_source(ctx, source_id)
        if snapshot.status != _STATUS_PAUSED:
            raise AppError(
                ErrorCode.CONFLICT,
                "Only a paused source can be resumed.",
                status_code=409,
                diagnostic=f"source {source_id} status {snapshot.status}",
            )
        self._web_sources.set_status(source_id, ctx.organization_id, _STATUS_APPROVED)
        # Resume is immediately due: the owner just asked for monitoring again.
        self._web_sources.set_schedule(
            source_id,
            ctx.organization_id,
            cadence_seconds=snapshot.sync_cadence_seconds,
            next_sync_at=self._clock.utcnow(),
            category_slug=snapshot.sync_category_slug,
        )
        self._audit.record(
            ctx=ctx,
            action=AuditAction.SOURCE_RESUMED,
            entity_type="source",
            entity_id=source_id,
        )
        updated = self._web_sources.get_snapshot(source_id, ctx.organization_id)
        if updated is None:  # unrepresentable: just updated it in this transaction
            raise AppError(
                ErrorCode.INTERNAL_ERROR,
                "Source update vanished mid-transaction.",
                status_code=500,
            )
        return updated

    # --- reads for the API --------------------------------------------------------
    def get_detail(self, ctx: TenantContext, source_id: uuid.UUID) -> SourceSnapshot | None:
        """Any source's web-lifecycle view (manual/csv sources read as approved)."""
        return self._web_sources.get_snapshot(source_id, ctx.organization_id)

    def validate_syncable(self, ctx: TenantContext, source_id: uuid.UUID) -> SourceSnapshot:
        """The preconditions for POST /sync: approved web source with a binding."""
        snapshot = self._require_web_source(ctx, source_id)
        if snapshot.status != _STATUS_APPROVED:
            raise AppError(
                ErrorCode.CONFLICT,
                f"A {snapshot.status} source cannot sync; approve it first.",
                status_code=409,
                diagnostic=f"source {source_id} status {snapshot.status}",
            )
        if not snapshot.sync_category_slug:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "Approve the source with a category before syncing.",
                status_code=422,
                diagnostic=f"source {source_id} has no category binding",
            )
        return snapshot

    # --- internals ---------------------------------------------------------------
    def _require_web_source(self, ctx: TenantContext, source_id: uuid.UUID) -> SourceSnapshot:
        snapshot = self._web_sources.get_snapshot(source_id, ctx.organization_id)
        if snapshot is None or snapshot.source_type != "web":
            raise AppError(
                ErrorCode.NOT_FOUND,
                "The web source does not exist for this organization.",
                status_code=404,
                diagnostic=f"web source {source_id} not found in org {ctx.organization_id}",
            )
        return snapshot

    def _validated_cadence(self, cadence_seconds: int | None) -> int | None:
        if cadence_seconds is None:
            return None
        if cadence_seconds < MIN_CADENCE_SECONDS or cadence_seconds > MAX_CADENCE_SECONDS:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"The sync cadence must be between {MIN_CADENCE_SECONDS // 3600} hour and "
                f"{MAX_CADENCE_SECONDS // 86_400} days.",
                status_code=422,
                diagnostic=f"cadence {cadence_seconds}s out of bounds",
            )
        return cadence_seconds

    def _capability_rows(
        self, source_id: uuid.UUID, report: dict[str, Any], at: datetime
    ) -> list[SourceCapabilityRow]:
        caps = report.get("capabilities", {})
        rows: list[SourceCapabilityRow] = []
        for capability in WebCapability:
            status_text, detail = caps.get(capability.value, ("unknown", ""))
            rows.append(
                SourceCapabilityRow(
                    source_id=source_id,
                    capability=capability.value,
                    status=CapabilityStatus(status_text).value,
                    detail=str(detail),
                    verified_at=at,
                )
            )
        return rows

    @staticmethod
    def _inspection_failed(code: str, message: str) -> AppError:
        return AppError(
            ErrorCode.VALIDATION_ERROR,
            message,
            status_code=422,
            diagnostic=f"inspection stopped ({code})",
        )


def _plus_seconds(base: datetime, seconds: int) -> datetime:
    """Timestamp arithmetic on the caller's clock value (deterministic in tests)."""
    return base + timedelta(seconds=seconds)
