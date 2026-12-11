"""The opportunity engine use cases (Phase 11, blueprint §10.5 + FR-060..064).

``OpportunityService`` orchestrates three decisions, each audited:

- **refresh** (§14's POST /opportunities/refresh): for every fit category in
  the settings, GATHER the real evidence through the provider, SCORE
  deterministically (score + separate confidence, FR-060/062), and UPSERT the
  candidates — review statuses and owner notes survive, ``accepted`` and
  ``rejected`` candidates are never flipped back to ``new``, and a REJECTED
  candidate's category is skipped entirely (the owner's judgement outranks
  the engine). Evidence links are replaced with each candidate (same
  transaction, via the repository). Empty fit list → zero candidates, never
  invented ones.
- **review** (§14's PATCH /{id}/status): the owner moves a candidate through
  the status vocabulary with optional notes — the only path that changes a
  status outside refresh.
- **settings** (FR-061's configurability): validated weights + fit categories,
  created-on-first-read with the domain defaults, audited on change.

No I/O beyond the ports; the clock and audit writer are injected.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime

from marketpulse.application.ports.opportunities import (
    OpportunityInputsProvider,
    OpportunityRepository,
    OpportunitySettingsRepository,
    OpportunitySettingsSnapshot,
    RefreshOutcome,
)
from marketpulse.application.services.audit import AuditService
from marketpulse.core.clock import Clock
from marketpulse.core.errors import AppError, ErrorCode
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.audit import AuditAction
from marketpulse.domain.opportunities import (
    DEFAULT_WEIGHTS,
    LIMITATIONS_TEXT,
    NEW,
    PROTECTED_STATUSES,
    REJECTED,
    SCORE_VERSION,
    STATUSES,
    CategoryInputs,
    OpportunitySnapshot,
    assumptions_text,
    build_evidence,
    compute_factors,
    confidence_of,
    factor_rows,
    recompute_from_breakdown,
    score_of,
    validate_next_text,
    validate_weights,
    why_text,
)


def _settings_or_default(
    settings_repo: OpportunitySettingsRepository, org_id: uuid.UUID, now: datetime
) -> OpportunitySettingsSnapshot:
    """The owner's settings, or the documented defaults (read-model default)."""
    found = settings_repo.get(org_id)
    if found is not None:
        return found
    return OpportunitySettingsSnapshot(
        organization_id=org_id,
        weights=dict(DEFAULT_WEIGHTS),
        fit_categories=[],
        location=None,
        customer_segment=None,
        updated_at=now,
    )


class OpportunityService:
    """Generate, explain, and review opportunities (§10.5 + §13.7)."""

    def __init__(
        self,
        *,
        opportunities: OpportunityRepository,
        settings: OpportunitySettingsRepository,
        inputs: OpportunityInputsProvider,
        audit: AuditService,
        clock: Clock,
    ) -> None:
        self._opportunities = opportunities
        self._settings = settings
        self._inputs = inputs
        self._audit = audit
        self._clock = clock

    # --- refresh (the deterministic engine run) -------------------------------

    def refresh(self, ctx: TenantContext) -> RefreshOutcome:
        """Score every fit category from REAL inputs (§10.5 + FR-060).

        Deterministic: same settings + same evidence → same candidates with
        the same scores (score_version stamped). Preserves review state; skips
        rejected categories; replaces evidence links per candidate.
        """
        settings = _settings_or_default(self._settings, ctx.organization_id, self._clock.utcnow())
        problems = validate_weights(settings.weights)
        if problems:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "The opportunity settings are invalid: " + "; ".join(problems),
                status_code=422,
                diagnostic="OPPORTUNITY_SETTINGS_INVALID",
            )
        now = self._clock.utcnow()
        generated = 0
        updated = 0
        preserved = 0
        skipped_rejected = 0
        for fit in settings.fit_categories:
            slug = str(fit.get("slug", "")).strip()
            if not slug:
                continue
            existing = self._opportunities.find_by_category(ctx.organization_id, slug)
            if existing is not None and existing.status == REJECTED:
                skipped_rejected += 1  # the owner said no — never resurrect
                continue
            category_inputs = self._inputs.gather(ctx.organization_id, slug)
            merged = self._merge_fit(category_inputs, fit)
            factors = compute_factors(merged)
            score = score_of(factors, settings.weights)
            confidence = confidence_of(factors, settings.weights, merged)
            snapshot = OpportunitySnapshot(
                id=existing.id if existing is not None else uuid.uuid4(),
                organization_id=ctx.organization_id,
                category_slug=slug,
                display_name=merged.display_name,
                score=score,
                confidence=confidence,
                status=existing.status if existing is not None else NEW,
                score_version=SCORE_VERSION,
                factor_breakdown=factor_rows(factors, settings.weights),
                why=why_text(merged, factors),
                assumptions=assumptions_text(factors),
                limitations=LIMITATIONS_TEXT,
                validate_next=validate_next_text(merged, factors, settings.weights),
                owner_notes=existing.owner_notes if existing is not None else None,
                created_at=existing.created_at if existing is not None else now,
                updated_at=now,
            )
            # the exit gate, checked before anything is written: the stored
            # breakdown must reproduce the stored score
            reproduced = recompute_from_breakdown(snapshot.factor_breakdown, settings.weights)
            if abs(reproduced - snapshot.score) > 0.05:
                raise AppError(
                    ErrorCode.INTERNAL_ERROR,
                    "The computed score is not reproducible from its breakdown.",
                    status_code=500,
                    diagnostic="OPPORTUNITY_SCORE_NOT_REPRODUCIBLE",
                )
            created = self._opportunities.upsert(
                snapshot,
                build_evidence(merged, factors),
                preserve_status=existing is not None,
            )
            if created:
                generated += 1
            elif existing is not None and existing.status in PROTECTED_STATUSES:
                preserved += 1
            else:
                updated += 1
        self._audit.record(
            ctx=ctx,
            action=AuditAction.OPPORTUNITIES_REFRESHED,
            entity_type="opportunities",
            entity_id=uuid.uuid4(),  # the batch decision; counts in metadata
            metadata={
                "generated": generated,
                "updated": updated,
                "preserved": preserved,
                "skipped_rejected": skipped_rejected,
                "score_version": SCORE_VERSION,
            },
        )
        return RefreshOutcome(
            generated=generated,
            updated=updated,
            preserved=preserved,
            skipped_rejected=skipped_rejected,
        )

    @staticmethod
    def _merge_fit(inputs: CategoryInputs, fit: dict[str, object]) -> CategoryInputs:
        """The owner's per-category fit wins over the provider's default."""
        raw_fit = fit.get("fit")
        business_fit = float(raw_fit) if isinstance(raw_fit, (int, float)) else inputs.business_fit
        display = str(fit.get("display_name") or inputs.display_name)
        return CategoryInputs(
            category_slug=inputs.category_slug,
            display_name=display,
            business_fit=max(0.0, min(1.0, business_fit)),
            product_count=inputs.product_count,
            negative_themes=inputs.negative_themes,
            positive_themes=inputs.positive_themes,
            trend_signals=inputs.trend_signals,
            newest_evidence_at=inputs.newest_evidence_at,
            feedback_evidence=inputs.feedback_evidence,
            trend_evidence=inputs.trend_evidence,
        )

    # --- the owner's review -----------------------------------------------------

    def set_status(
        self,
        ctx: TenantContext,
        opportunity_id: uuid.UUID,
        *,
        status: str,
        owner_notes: str | None = None,
    ) -> OpportunitySnapshot:
        """The review decision (§13.7's review status); audited."""
        if status not in STATUSES:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Unknown status {status!r}; allowed: {', '.join(STATUSES)}.",
                status_code=422,
                diagnostic="OPPORTUNITY_STATUS_INVALID",
            )
        now = self._clock.utcnow()
        ok = self._opportunities.set_status(
            opportunity_id,
            ctx.organization_id,
            status=status,
            owner_notes=owner_notes,
            at=now,
        )
        if not ok:
            raise AppError(
                ErrorCode.NOT_FOUND,
                "The opportunity does not exist for this organization.",
                status_code=404,
                diagnostic=f"OPPORTUNITY_NOT_FOUND: {opportunity_id}",
            )
        self._audit.record(
            ctx=ctx,
            action=AuditAction.OPPORTUNITY_STATUS_CHANGED,
            entity_type="opportunities",
            entity_id=opportunity_id,
            metadata={"status": status, "notes": bool(owner_notes)},
        )
        snapshot = self._opportunities.get(opportunity_id, ctx.organization_id)
        if snapshot is None:  # pragma: no cover - set_status just succeeded
            raise AppError(
                ErrorCode.NOT_FOUND,
                "The opportunity disappeared.",
                status_code=404,
                diagnostic=f"OPPORTUNITY_NOT_FOUND: {opportunity_id}",
            )
        return snapshot

    # --- settings (FR-061: visible and configurable) ----------------------------

    def get_settings(self, ctx: TenantContext) -> OpportunitySettingsSnapshot:
        return _settings_or_default(self._settings, ctx.organization_id, self._clock.utcnow())

    def update_settings(
        self,
        ctx: TenantContext,
        *,
        weights: dict[str, float],
        fit_categories: list[dict[str, object]],
        location: str | None,
        customer_segment: str | None,
    ) -> OpportunitySettingsSnapshot:
        """Validated configuration (weights + fit), audited on change."""
        problems = validate_weights(weights)
        if problems:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "; ".join(problems),
                status_code=422,
                diagnostic="OPPORTUNITY_SETTINGS_INVALID",
            )
        seen: set[str] = set()
        for fit in fit_categories:
            slug = str(fit.get("slug", "")).strip()
            fit_value = fit.get("fit")
            if not slug:
                raise AppError(
                    ErrorCode.VALIDATION_ERROR,
                    "Every fit category needs a slug.",
                    status_code=422,
                    diagnostic="OPPORTUNITY_SETTINGS_INVALID",
                )
            if slug in seen:
                raise AppError(
                    ErrorCode.VALIDATION_ERROR,
                    f"Duplicate fit category {slug!r}.",
                    status_code=422,
                    diagnostic="OPPORTUNITY_SETTINGS_INVALID",
                )
            if not isinstance(fit_value, (int, float)) or not (0 <= float(fit_value) <= 1):
                raise AppError(
                    ErrorCode.VALIDATION_ERROR,
                    f"Fit for {slug!r} must be a number between 0 and 1.",
                    status_code=422,
                    diagnostic="OPPORTUNITY_SETTINGS_INVALID",
                )
            seen.add(slug)
        snapshot = self._settings.upsert(
            ctx.organization_id,
            weights=dict(weights),
            fit_categories=fit_categories,
            location=location,
            customer_segment=customer_segment,
            at=self._clock.utcnow(),
        )
        self._audit.record(
            ctx=ctx,
            action=AuditAction.OPPORTUNITY_SETTINGS_UPDATED,
            entity_type="opportunity_settings",
            entity_id=ctx.organization_id,
            metadata={"fit_categories": len(fit_categories)},
        )
        return snapshot

    # --- reads ---------------------------------------------------------------

    def list(
        self,
        ctx: TenantContext,
        *,
        status: str | None = None,
        category_slug: str | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> list[OpportunitySnapshot]:
        if status is not None and status not in STATUSES:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Unknown status {status!r}.",
                status_code=422,
                diagnostic="OPPORTUNITY_STATUS_INVALID",
            )
        return self._opportunities.list(
            ctx.organization_id,
            status=status,
            category_slug=category_slug,
            limit=limit,
            offset=offset,
        )

    def get(self, ctx: TenantContext, opportunity_id: uuid.UUID) -> OpportunitySnapshot:
        snapshot = self._opportunities.get(opportunity_id, ctx.organization_id)
        if snapshot is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                "The opportunity does not exist for this organization.",
                status_code=404,
                diagnostic=f"OPPORTUNITY_NOT_FOUND: {opportunity_id}",
            )
        return snapshot

    def evidence(
        self, ctx: TenantContext, opportunity_id: uuid.UUID
    ) -> Sequence[dict[str, object]]:
        """The explicit evidence links, split supporting/contradicting (§10.5)."""
        snapshot = self.get(ctx, opportunity_id)  # 404 when absent/foreign
        rows = self._opportunities.evidence_for(ctx.organization_id, snapshot.id)
        return [
            {
                "id": str(row.id),
                "kind": row.kind,
                "source_type": row.source_type,
                "ref": row.ref,
                "summary": row.summary,
            }
            for row in rows
        ]
