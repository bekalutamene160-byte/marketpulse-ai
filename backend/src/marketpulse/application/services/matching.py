"""The product matching use cases (Phase 8, blueprint 10.1 + FR-037..039).

The service behind the matching pipeline and the review queue. Its rules:

1. **Proposals never overwrite human decisions.** Re-proposing clears only
   PENDING rows; confirmed rows are history. A NEW better candidate arrives
   while another is confirmed → it lands PENDING (the human swaps, not the
   machine).
2. **The ladder decides what auto-confirms** (10.1): the best `exact` or
   `probable` result auto-confirms with its method recorded (no reviewer —
   nobody human decided it); every further `exact`/`probable` candidate and
   every `ambiguous` result lands `pending` in the review queue; `unmatched`
   is reported honestly, no row.
3. **One confirmed match per listing is a database guarantee** (0008 partial
   unique index); confirm() pre-checks so the owner sees a clear conflict
   message instead of an IntegrityError.
4. Matching only ever maps a COMPETITOR listing to a CUSTOMER product —
   competitor records never compete with each other (8.7 provenance).
5. Every decision is audited with its stable codes (18.1).
"""

from __future__ import annotations

import uuid
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from marketpulse.application.ports.matching import (
    CompetitorListingFacts,
    CustomerCandidate,
    MatchCandidateReader,
    MatchRepository,
    MatchSnapshot,
)
from marketpulse.application.services.audit import AuditService
from marketpulse.core.clock import Clock
from marketpulse.core.errors import AppError, ErrorCode
from marketpulse.core.ids import new_id
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.audit import AuditAction
from marketpulse.domain.matching import (
    MATCH_INVALID_TRANSITION,
    MATCH_LISTING_NOT_FOUND,
    MATCH_NOT_COMPETITOR,
    MATCH_NOT_FOUND,
    MatchError,
    MatchResult,
    MatchStatus,
    MatchType,
    score_match,
)

_SCORE_QUANTUM = Decimal("0.0001")


def _quantize(score: Decimal) -> Decimal:
    """Store the score at the DB's precision (Numeric(5,4), half-up)."""
    return score.quantize(_SCORE_QUANTUM, rounding=ROUND_HALF_UP)


class MatchService:
    """Propose / review / decide: the 10.1 pipeline's application layer."""

    def __init__(
        self,
        *,
        matches: MatchRepository,
        reader: MatchCandidateReader,
        audit: AuditService,
        clock: Clock,
    ) -> None:
        self._matches = matches
        self._reader = reader
        self._audit = audit
        self._clock = clock

    # --- helpers ---------------------------------------------------------------

    @staticmethod
    def _from_domain(exc: MatchError) -> AppError:
        status = 409 if exc.error_code in (MATCH_INVALID_TRANSITION,) else 422
        return AppError(
            ErrorCode.VALIDATION_ERROR,
            exc.message,
            status_code=status,
            diagnostic=exc.error_code,
        )

    def _require_listing(self, org_id: uuid.UUID, listing_id: uuid.UUID) -> CompetitorListingFacts:
        facts = self._reader.competitor_listing(listing_id, org_id)
        if facts is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                "The listing does not exist for this organization.",
                status_code=404,
                diagnostic=f"{MATCH_LISTING_NOT_FOUND}: {listing_id}",
            )
        if facts.source_is_customer_owned:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "Matching maps COMPETITOR listings to your products; this listing "
                "belongs to a customer-owned source.",
                status_code=422,
                diagnostic=MATCH_NOT_COMPETITOR,
            )
        return facts

    def _as_candidate(self, facts: CompetitorListingFacts) -> Any:
        from marketpulse.domain.matching import MatchCandidate

        return MatchCandidate(
            product_id=str(facts.competitor_product_id),
            category_slug=facts.category_slug,
            brand=facts.brand,
            canonical_model=facts.canonical_model,
            sku=facts.sku,
            gtin=facts.gtin,
            attributes=dict(facts.attributes),
            title=facts.title,
            is_customer_owned=False,
        )

    @staticmethod
    def _as_engine_candidate(candidate: CustomerCandidate) -> Any:
        from marketpulse.domain.matching import MatchCandidate

        return MatchCandidate(
            product_id=str(candidate.product_id),
            category_slug=candidate.category_slug,
            brand=candidate.brand,
            canonical_model=candidate.canonical_model,
            sku=candidate.sku,
            gtin=candidate.gtin,
            attributes=dict(candidate.attributes),
            title=candidate.title,
            is_customer_owned=True,
        )

    def _persist_result(
        self,
        ctx: TenantContext,
        facts: CompetitorListingFacts,
        candidate: CustomerCandidate,
        result: MatchResult,
        *,
        status: MatchStatus,
    ) -> MatchSnapshot:
        now = self._clock.utcnow()
        existing = self._matches.find_pair(
            ctx.organization_id, facts.listing_id, candidate.product_id
        )
        if existing is not None and existing.status == MatchStatus.CONFIRMED.value:
            return existing  # human decisions are history; never overwritten
        if existing is not None:
            self._matches.clear_pending(facts.listing_id, ctx.organization_id)
        snapshot = MatchSnapshot(
            id=existing.id if existing is not None else new_id(),
            organization_id=ctx.organization_id,
            listing_id=facts.listing_id,
            product_id=candidate.product_id,
            match_type=result.match_type.value,
            status=status.value,
            score=_quantize(result.score),
            method=result.method.value,
            matched_fields=result.matched_fields,
            conflicts=result.conflicts,
            detail=dict(result.detail),
            category_slug=facts.category_slug,
            schema_version=1,
            proposed_at=existing.proposed_at if existing is not None else now,
            reviewer_id=None,
            reviewed_at=None,
            created_at=existing.created_at if existing is not None else now,
            updated_at=now,
        )
        self._matches.create(snapshot)
        return snapshot

    # --- 1) propose (the engine run) -------------------------------------------

    def propose_for_listing(self, ctx: TenantContext, listing_id: uuid.UUID) -> dict[str, Any]:
        """Run the layered engine for one competitor listing (10.1)."""
        facts = self._require_listing(ctx.organization_id, listing_id)
        candidates = self._reader.customer_candidates(ctx.organization_id, facts.category_slug)
        if not candidates:
            return {
                "listing_id": str(listing_id),
                "candidates_considered": 0,
                "confirmed": None,
                "pending": 0,
                "unmatched": 0,
            }
        engine_competitor = self._as_candidate(facts)
        # score EVERY pair, then order pairs (result + its own candidate) best-first
        ordered = sorted(
            ((score_match(engine_competitor, self._as_engine_candidate(c)), c) for c in candidates),
            key=lambda pair: pair[0].score,
            reverse=True,
        )
        confirmed: MatchSnapshot | None = None
        pending = 0
        unmatched = 0
        for result, candidate in ordered:
            if result.match_type in (MatchType.EXACT, MatchType.PROBABLE):
                status = MatchStatus.CONFIRMED if confirmed is None else MatchStatus.PENDING
            elif result.match_type == MatchType.AMBIGUOUS:
                status = MatchStatus.PENDING
            else:
                unmatched += 1
                continue
            snapshot = self._persist_result(ctx, facts, candidate, result, status=status)
            # The DB state decides: a pair that is ALREADY confirmed (auto or
            # human) stays the confirmed outcome of this proposal, whatever
            # today's verdict — human decisions are never overwritten.
            if snapshot.status == MatchStatus.CONFIRMED.value and confirmed is None:
                confirmed = snapshot
            elif snapshot.status == MatchStatus.PENDING.value:
                pending += 1
        self._audit.record(
            ctx=ctx,
            action=AuditAction.MATCH_PROPOSED,
            entity_type="product_listing",
            entity_id=listing_id,
            metadata={
                "candidates_considered": len(candidates),
                "auto_confirmed": confirmed is not None,
                "pending": pending,
                "unmatched": unmatched,
            },
        )
        return {
            "listing_id": str(listing_id),
            "candidates_considered": len(candidates),
            "confirmed": confirmed,
            "pending": pending,
            "unmatched": unmatched,
        }

    def propose_for_source(self, ctx: TenantContext, source_id: uuid.UUID) -> dict[str, Any]:
        """Propose for every listing of one source (the post-collection hook)."""
        listing_ids = list(self._reader.listings_for_source(source_id, ctx.organization_id))
        totals = {"proposed": 0, "auto_confirmed": 0, "pending": 0, "unmatched": 0}
        for listing_id in listing_ids[:100]:  # bounded per run
            try:
                outcome = self.propose_for_listing(ctx, listing_id)
            except AppError:
                continue  # a vanished listing never fails the batch
            totals["proposed"] += 1
            totals["auto_confirmed"] += 1 if outcome["confirmed"] is not None else 0
            totals["pending"] += int(outcome["pending"])
            totals["unmatched"] += int(outcome["unmatched"])
        return {"source_id": str(source_id), "listings": len(listing_ids), **totals}

    # --- 2) human decisions ------------------------------------------------------

    def confirm(
        self, ctx: TenantContext, match_id: uuid.UUID, reviewer_id: uuid.UUID
    ) -> MatchSnapshot:
        """The owner says yes: pending → confirmed (reviewer + time recorded)."""
        return self._decide(ctx, match_id, reviewer_id, MatchStatus.CONFIRMED)

    def reject(
        self, ctx: TenantContext, match_id: uuid.UUID, reviewer_id: uuid.UUID
    ) -> MatchSnapshot:
        """The owner says no: pending → rejected (the pair can be re-proposed later)."""
        return self._decide(ctx, match_id, reviewer_id, MatchStatus.REJECTED)

    def _decide(
        self, ctx: TenantContext, match_id: uuid.UUID, reviewer_id: uuid.UUID, status: MatchStatus
    ) -> MatchSnapshot:
        snapshot = self._matches.get_snapshot(match_id, ctx.organization_id)
        if snapshot is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                "The match does not exist for this organization.",
                status_code=404,
                diagnostic=f"{MATCH_NOT_FOUND}: {match_id}",
            )
        if snapshot.status != MatchStatus.PENDING.value:
            raise AppError(
                ErrorCode.CONFLICT,
                f"A {snapshot.status} match cannot be decided again.",
                status_code=409,
                diagnostic=f"{MATCH_INVALID_TRANSITION}: decide from {snapshot.status}",
            )
        if status == MatchStatus.CONFIRMED:
            confirmed = [
                m
                for m in self._matches.list_for_organization(
                    ctx.organization_id,
                    status=MatchStatus.CONFIRMED.value,
                    listing_id=snapshot.listing_id,
                )
                if m.id != match_id
            ]
            if confirmed:
                raise AppError(
                    ErrorCode.CONFLICT,
                    "Another match is already confirmed for this listing; reject it first to swap.",
                    status_code=409,
                    diagnostic=MATCH_INVALID_TRANSITION,
                )
        now = self._clock.utcnow()
        self._matches.set_status(
            match_id,
            ctx.organization_id,
            status=status.value,
            reviewer_id=reviewer_id,
            reviewed_at=now,
        )
        self._audit.record(
            ctx=ctx,
            action=(
                AuditAction.MATCH_CONFIRMED
                if status == MatchStatus.CONFIRMED
                else AuditAction.MATCH_REJECTED
            ),
            entity_type="product_match",
            entity_id=match_id,
            metadata={
                "listing_id": str(snapshot.listing_id),
                "product_id": str(snapshot.product_id),
                "match_type": snapshot.match_type,
                "score": str(snapshot.score),
            },
        )
        decided = self._matches.get_snapshot(match_id, ctx.organization_id)
        if decided is None:  # unrepresentable: just updated in this transaction
            raise AppError(
                ErrorCode.INTERNAL_ERROR,
                "Match decision vanished mid-transaction.",
                status_code=500,
            )
        return decided

    # --- 3) reads -----------------------------------------------------------------

    def review_queue(self, ctx: TenantContext) -> list[dict[str, Any]]:
        """Pending proposals with display context (the queue the owner sees)."""
        pending = self._matches.list_for_organization(
            ctx.organization_id, status=MatchStatus.PENDING.value, limit=100
        )
        listing_ids = [m.listing_id for m in pending]
        product_ids = [m.product_id for m in pending]
        listing_titles = self._reader.describe_listings(ctx.organization_id, listing_ids)
        product_names = self._reader.describe_products(ctx.organization_id, product_ids)
        return [
            {
                "match": m,
                "listing_title": listing_titles.get(m.listing_id, ""),
                "product_name": product_names.get(m.product_id, ""),
            }
            for m in pending
        ]

    def matches_for_product(self, ctx: TenantContext, product_id: uuid.UUID) -> list[MatchSnapshot]:
        """The confirmed/pending matches behind one product's comparisons."""
        return self._matches.list_for_organization(
            ctx.organization_id, product_id=product_id, limit=100
        )

    def list_matches(
        self,
        ctx: TenantContext,
        *,
        status: str | None = None,
        product_id: uuid.UUID | None = None,
    ) -> list[MatchSnapshot]:
        """Match rows filtered by status and/or product (the API list read)."""
        return self._matches.list_for_organization(
            ctx.organization_id, status=status, product_id=product_id, limit=100
        )
