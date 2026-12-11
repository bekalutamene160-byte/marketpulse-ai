"""The competitor lifecycle use cases (Phase 7, blueprint 4.2 + 8.6/8.7 + FR-030..036).

The owner-facing service behind the Competitors page. Its rules, in order of
importance:

1. **A candidate is never monitored by accident** (ADR-010, FR-035): monitoring
   exists only after ``approve`` with ``start_monitoring=True``, and approval of
   a DISCOVERY candidate requires a completed verification without a blocking
   error (the same gate as the Phase 6 source approval). The owner's approval IS
   the explicit gate, so the created source starts approved — the verification
   report travels with it as provenance, never fabricated.
2. **One business, one record** (FR-033, §8.7): a canonical URL belongs to at
   most one competitor per organization — the service checks, the database
   unique index guarantees.
3. **Coverage facts are separate rows** (FR-034): the owner records what a
   competitor sells per configured category, with evidence and confidence; the
   verification report stays a site-wide fact on the competitor row.
4. **Every state change is audited**; every rule violation carries a stable
   error code (18.1) mapped to the API envelope.
"""

from __future__ import annotations

import uuid
from typing import Any

from marketpulse.application.ports.catalogue import CategoryRepository
from marketpulse.application.ports.competitors import (
    CompetitorRepository,
    CoverageRepository,
    DiscoveryRequestRepository,
)
from marketpulse.application.ports.sources import InspectRequest
from marketpulse.application.ports.web_collection import WebInspector
from marketpulse.application.services.audit import AuditService
from marketpulse.application.services.web_sources import (
    MAX_CADENCE_SECONDS,
    MIN_CADENCE_SECONDS,
    WebSourceIntakeService,
)
from marketpulse.core.clock import Clock
from marketpulse.core.errors import AppError, ErrorCode
from marketpulse.core.ids import new_id
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.audit import AuditAction
from marketpulse.domain.competitors import (
    COMPETITOR_CATEGORY_UNKNOWN,
    COMPETITOR_DUPLICATE_URL,
    COMPETITOR_INVALID_INPUT,
    COMPETITOR_INVALID_TRANSITION,
    COMPETITOR_NOT_MONITORED,
    COMPETITOR_UNVERIFIED,
    CompetitorError,
    CompetitorLifecycle,
    CompetitorOrigin,
    CoverageConfidence,
    CoverageStatus,
    normalize_competitor_url,
    validate_competitor_name,
    validate_market,
    validate_notes,
)
from marketpulse.domain.web_collection import (
    URL_DESTINATION_FORBIDDEN,
    URL_ROBOTS_DISALLOWED,
    TransientFetchError,
    UrlPolicyError,
)

_STATUS_APPROVED = CompetitorLifecycle.APPROVED.value
_STATUS_CANDIDATE = CompetitorLifecycle.CANDIDATE.value
_STATUS_MONITORED = CompetitorLifecycle.MONITORED.value
_STATUS_PAUSED = CompetitorLifecycle.PAUSED.value
_STATUS_REJECTED = CompetitorLifecycle.REJECTED.value
_STATUS_VERIFIED = CompetitorLifecycle.VERIFIED.value

#: Lifecycles a verify is allowed from (re-verification is always honest).
_VERIFIABLE = (_STATUS_CANDIDATE, _STATUS_VERIFIED)
#: Lifecycles an approve/reject decision is allowed from.
_DECIDABLE = (_STATUS_CANDIDATE, _STATUS_VERIFIED, _STATUS_APPROVED, _STATUS_MONITORED)

#: Verification error codes that make the site UNCOLLECTABLE, ever: approval
#: would create a source that can only fail (same honesty as the Phase 6 gate).
_BLOCKING_VERIFICATION_CODES = (URL_DESTINATION_FORBIDDEN,)


class CompetitorService:
    """Owner-facing competitor records, verification, approval, coverage."""

    def __init__(
        self,
        *,
        competitors: CompetitorRepository,
        coverage: CoverageRepository,
        discovery_requests: DiscoveryRequestRepository,
        categories: CategoryRepository,
        intake: WebSourceIntakeService,
        audit: AuditService,
        clock: Clock,
        connector: WebInspector,
    ) -> None:
        self._competitors = competitors
        self._coverage = coverage
        self._discovery_requests = discovery_requests
        self._categories = categories
        self._intake = intake
        self._audit = audit
        self._clock = clock
        self._connector = connector

    # --- helpers ---------------------------------------------------------------

    def _require(self, ctx: TenantContext, competitor_id: uuid.UUID) -> Any:
        snapshot = self._competitors.get_snapshot(competitor_id, ctx.organization_id)
        if snapshot is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                "The competitor does not exist for this organization.",
                status_code=404,
                diagnostic=f"competitor {competitor_id} unknown to org",
            )
        return snapshot

    @staticmethod
    def _from_domain(exc: CompetitorError) -> AppError:
        """Map a domain rule violation to the API envelope with its stable code."""
        status = (
            409
            if exc.error_code
            in (
                COMPETITOR_DUPLICATE_URL,
                COMPETITOR_INVALID_TRANSITION,
                COMPETITOR_NOT_MONITORED,
            )
            else 422
        )
        return AppError(
            ErrorCode.VALIDATION_ERROR,
            exc.message,
            status_code=status,
            diagnostic=exc.error_code,
        )

    def _assert_category(self, ctx: TenantContext, category_slug: str) -> None:
        if self._categories.get_by_slug(category_slug, ctx.organization_id) is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                "The category does not exist for this organization.",
                status_code=404,
                diagnostic=f"{COMPETITOR_CATEGORY_UNKNOWN}: {category_slug!r}",
            )

    def _validated_cadence(self, cadence_seconds: int | None) -> int | None:
        if cadence_seconds is None:
            return None
        if not MIN_CADENCE_SECONDS <= cadence_seconds <= MAX_CADENCE_SECONDS:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"The cadence must be between {MIN_CADENCE_SECONDS} and "
                f"{MAX_CADENCE_SECONDS} seconds.",
                status_code=422,
                diagnostic=f"cadence {cadence_seconds} out of bounds",
            )
        return cadence_seconds

    # --- 1) manual add (FR-030) --------------------------------------------------

    def manual_add(
        self,
        ctx: TenantContext,
        *,
        name: str,
        canonical_url: str | None,
        market: str | None = None,
        notes: str | None = None,
        classification: str = "potential",
    ) -> Any:
        """Create a competitor the owner typed themselves (starts ``verified``).

        The owner's own assertion IS the evidence for a manual record
        (``verification.source = manual``) — no network round-trip is pretended.
        Monitoring still requires the explicit approval step below.
        """
        try:
            clean_name = validate_competitor_name(name)
            clean_url = normalize_competitor_url(canonical_url)
            clean_market = validate_market(market)
            clean_notes = validate_notes(notes)
        except CompetitorError as exc:
            raise self._from_domain(exc) from None
        if classification not in (
            "direct",
            "adjacent",
            "potential",
            "irrelevant",
        ):
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "The classification must be direct, adjacent, potential, or irrelevant.",
                status_code=422,
                diagnostic=f"classification {classification!r}",
            )
        if clean_url is not None:
            existing = self._competitors.find_by_url(ctx.organization_id, clean_url)
            if existing is not None:
                raise AppError(
                    ErrorCode.VALIDATION_ERROR,
                    f"A competitor with this website already exists: {existing.name}.",
                    status_code=409,
                    diagnostic=COMPETITOR_DUPLICATE_URL,
                )
        now = self._clock.utcnow()
        competitor_id = new_id()
        self._competitors.create(
            competitor_id=competitor_id,
            org_id=ctx.organization_id,
            name=clean_name,
            canonical_url=clean_url,
            market=clean_market,
            notes=clean_notes,
            lifecycle=_STATUS_VERIFIED,
            classification=classification,
            origin=CompetitorOrigin.MANUAL.value,
            verification={"source": "manual", "asserted_by_owner": True},
            verified_at=now,
            decided_at=None,
        )
        self._audit.record(
            ctx=ctx,
            action=AuditAction.COMPETITOR_CREATED,
            entity_type="competitor",
            entity_id=competitor_id,
            metadata={"origin": "manual", "canonical_url": clean_url},
        )
        created = self._competitors.get_snapshot(competitor_id, ctx.organization_id)
        if created is None:  # unrepresentable: just inserted in this transaction
            raise AppError(
                ErrorCode.INTERNAL_ERROR,
                "Competitor registration vanished mid-transaction.",
                status_code=500,
            )
        return created

    # --- 2) verify (the bounded network check; candidates only need it) ---------

    def verify(self, ctx: TenantContext, competitor_id: uuid.UUID) -> Any:
        """Bounded inspection of the canonical website (8.6 verification step).

        Uses the SAME SSRF/robots-checked connector and tight budgets as the
        Phase 6 inspection. NO source row is created — candidates remain
        unmonitored until approved (ADR-010). A forbidden destination records
        the failure honestly and makes approval impossible; a transient network
        failure is a 503 that changes nothing.
        """
        snapshot = self._require(ctx, competitor_id)
        if snapshot.lifecycle not in _VERIFIABLE:
            raise AppError(
                ErrorCode.CONFLICT,
                f"A {snapshot.lifecycle} competitor cannot be verified.",
                status_code=409,
                diagnostic=f"{COMPETITOR_INVALID_TRANSITION}: verify from {snapshot.lifecycle}",
            )
        if not snapshot.canonical_url:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "The competitor has no website URL to verify.",
                status_code=422,
                diagnostic=COMPETITOR_INVALID_INPUT,
            )
        now = self._clock.utcnow()
        try:
            report = self._connector.inspect_detailed(
                InspectRequest(source_url=snapshot.canonical_url)
            )
        except UrlPolicyError as exc:
            if exc.error_code == URL_ROBOTS_DISALLOWED:
                # v9.7: robots.txt governs COLLECTION, not EXISTENCE. Reaching
                # the site and reading its robots.txt PROVES the competitor is
                # real and reachable - it just cannot be scraped. The v9.6 flow
                # 422'd here, and approve then 422'd with COMPETITOR_UNVERIFIED:
                # a dead end for most real marketplaces, which all disallow
                # bots. Verification now completes honestly with a
                # ``collection_restricted`` marker: the competitor can be
                # approved and tracked, only automated monitoring is refused.
                self._competitors.record_verification(
                    competitor_id,
                    ctx.organization_id,
                    verification={
                        "reachable": True,
                        "robots": "disallowed",
                        "collection_restricted": True,
                        "note": (
                            "The site exists and answered, but its robots.txt "
                            "disallows automated collection. It can be approved "
                            "as a tracked competitor, but not auto-monitored."
                        ),
                    },
                    verified_at=now,
                    lifecycle=_STATUS_VERIFIED,
                )
                self._audit.record(
                    ctx=ctx,
                    action=AuditAction.COMPETITOR_VERIFIED,
                    entity_type="competitor",
                    entity_id=competitor_id,
                    metadata={"outcome": "robots_restricted"},
                )
                return self._require(ctx, competitor_id)
            self._competitors.record_verification(
                competitor_id,
                ctx.organization_id,
                verification={"error": exc.error_code, "message": exc.message},
                verified_at=now,
                lifecycle=snapshot.lifecycle,
            )
            self._audit.record(
                ctx=ctx,
                action=AuditAction.COMPETITOR_VERIFIED,
                entity_type="competitor",
                entity_id=competitor_id,
                metadata={"outcome": exc.error_code},
            )
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                exc.message,
                status_code=422,
                diagnostic=exc.error_code,
            ) from None
        except TransientFetchError as exc:
            raise AppError(
                ErrorCode.SERVICE_UNAVAILABLE,
                "The website could not be reached; nothing changed. Try again later.",
                status_code=503,
                diagnostic=getattr(exc, "error_code", "WEB_FETCH_FAILED"),
            ) from None
        self._competitors.record_verification(
            competitor_id,
            ctx.organization_id,
            verification=report,
            verified_at=now,
            lifecycle=_STATUS_VERIFIED,
        )
        self._audit.record(
            ctx=ctx,
            action=AuditAction.COMPETITOR_VERIFIED,
            entity_type="competitor",
            entity_id=competitor_id,
            metadata={
                "pages_fetched": report.get("pages_fetched"),
                "capabilities": sorted((report.get("capabilities") or {}).keys()),
            },
        )
        return self._require(ctx, competitor_id)

    # --- 3) approve / reject (the owner decision; FR-035) -----------------------

    def approve(
        self,
        ctx: TenantContext,
        competitor_id: uuid.UUID,
        *,
        classification: str | None = None,
        start_monitoring: bool = False,
        monitored_category_slug: str | None = None,
        cadence_seconds: int | None = None,
    ) -> Any:
        """The approval gate: candidates become approved (optionally monitored).

        A discovery candidate MUST be verified first and its verification must
        carry no blocking error (a forbidden destination can never be collected).
        Monitoring setup creates the approved web source with the verification
        report as its capability snapshot and the category binding for records.
        """
        snapshot = self._require(ctx, competitor_id)
        if snapshot.lifecycle not in _DECIDABLE:
            raise AppError(
                ErrorCode.CONFLICT,
                f"A {snapshot.lifecycle} competitor cannot be approved.",
                status_code=409,
                diagnostic=f"{COMPETITOR_INVALID_TRANSITION}: approve from {snapshot.lifecycle}",
            )
        verification = snapshot.verification or {}
        if snapshot.lifecycle in (_STATUS_CANDIDATE, _STATUS_VERIFIED):
            # A verification that found a FORBIDDEN destination blocks approval
            # whatever the record's origin: the site can never be collected.
            if "error" in verification and any(
                code in verification["error"] for code in _BLOCKING_VERIFICATION_CODES
            ):
                raise AppError(
                    ErrorCode.VALIDATION_ERROR,
                    "The verification found a forbidden destination; "
                    "this site can never be collected.",
                    status_code=422,
                    diagnostic=verification.get("error", URL_DESTINATION_FORBIDDEN),
                )
            # A DISCOVERY candidate additionally needs a completed verification:
            # the owner's manual assertion is evidence, a search result is not.
            if snapshot.lifecycle == _STATUS_CANDIDATE and (
                not snapshot.verified_at or "error" in verification
            ):
                raise AppError(
                    ErrorCode.VALIDATION_ERROR,
                    "Approve requires a completed verification without a blocking error.",
                    status_code=422,
                    diagnostic=COMPETITOR_UNVERIFIED,
                )
        if classification is not None and classification not in (
            "direct",
            "adjacent",
            "potential",
            "irrelevant",
        ):
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "The classification must be direct, adjacent, potential, or irrelevant.",
                status_code=422,
                diagnostic=f"classification {classification!r}",
            )
        if classification is not None and classification != snapshot.classification:
            self._competitors.update_details(
                competitor_id,
                ctx.organization_id,
                name=None,
                market=None,
                notes=None,
                classification=classification,
            )
        cadence = self._validated_cadence(cadence_seconds)
        now = self._clock.utcnow()
        if start_monitoring:
            if not snapshot.canonical_url:
                raise AppError(
                    ErrorCode.VALIDATION_ERROR,
                    "Monitoring requires a website URL.",
                    status_code=422,
                    diagnostic=COMPETITOR_INVALID_INPUT,
                )
            if verification.get("collection_restricted"):
                # v9.7: a robots-disallowed site cannot be scraped, so a
                # monitored source could only ever fail. The honest options:
                # approve WITHOUT monitoring (tracked competitor, manual prices)
                # - the message says exactly that instead of a dead end.
                raise AppError(
                    ErrorCode.VALIDATION_ERROR,
                    "This site's robots.txt disallows automated collection, so it "
                    "cannot be monitored. Approve it without monitoring and "
                    "record its prices manually, or verify a different page "
                    "from the same business.",
                    status_code=422,
                    diagnostic=URL_ROBOTS_DISALLOWED,
                )
            if monitored_category_slug is None:
                raise AppError(
                    ErrorCode.VALIDATION_ERROR,
                    "Monitoring requires the category the records will validate against.",
                    status_code=422,
                    diagnostic=COMPETITOR_CATEGORY_UNKNOWN,
                )
            self._assert_category(ctx, monitored_category_slug)
            verification_report = (
                snapshot.verification if "error" not in (snapshot.verification or {}) else None
            )
            self._intake.register_monitored(
                ctx,
                name=snapshot.name,
                source_url=snapshot.canonical_url,
                competitor_id=competitor_id,
                category_slug=monitored_category_slug,
                verification_report=verification_report,
                cadence_seconds=cadence,
            )
            lifecycle = _STATUS_MONITORED
        else:
            lifecycle = _STATUS_APPROVED
        self._competitors.set_lifecycle(
            competitor_id, ctx.organization_id, lifecycle, decided_at=now
        )
        self._audit.record(
            ctx=ctx,
            action=AuditAction.COMPETITOR_APPROVED,
            entity_type="competitor",
            entity_id=competitor_id,
            metadata={
                "lifecycle": lifecycle,
                "start_monitoring": start_monitoring,
                "monitored_category_slug": monitored_category_slug,
                "cadence_seconds": cadence,
            },
        )
        return self._require(ctx, competitor_id)

    def reject(self, ctx: TenantContext, competitor_id: uuid.UUID) -> Any:
        """Owner says no: never collected. A monitored source is paused first."""
        snapshot = self._require(ctx, competitor_id)
        if snapshot.lifecycle not in _DECIDABLE:
            raise AppError(
                ErrorCode.CONFLICT,
                f"A {snapshot.lifecycle} competitor cannot be rejected.",
                status_code=409,
                diagnostic=f"{COMPETITOR_INVALID_TRANSITION}: reject from {snapshot.lifecycle}",
            )
        source_id = self._competitors.monitored_source_id(competitor_id, ctx.organization_id)
        if source_id is not None:
            self._intake.pause(ctx, source_id)  # stop collection; keep the row
        now = self._clock.utcnow()
        self._competitors.set_lifecycle(
            competitor_id, ctx.organization_id, _STATUS_REJECTED, decided_at=now
        )
        self._audit.record(
            ctx=ctx,
            action=AuditAction.COMPETITOR_REJECTED,
            entity_type="competitor",
            entity_id=competitor_id,
            metadata={"had_monitored_source": source_id is not None},
        )
        return self._require(ctx, competitor_id)

    # --- 4) pause / resume monitoring (the monitored pair) ----------------------

    def pause(self, ctx: TenantContext, competitor_id: uuid.UUID) -> Any:
        """Stop collection: the competitor and its source pause together."""
        snapshot = self._require(ctx, competitor_id)
        if snapshot.lifecycle != _STATUS_MONITORED:
            raise AppError(
                ErrorCode.CONFLICT,
                "Only a monitored competitor can be paused.",
                status_code=409,
                diagnostic=f"{COMPETITOR_INVALID_TRANSITION}: pause from {snapshot.lifecycle}",
            )
        source_id = self._competitors.monitored_source_id(competitor_id, ctx.organization_id)
        if source_id is None:  # unrepresentable: monitored implies a source
            raise AppError(
                ErrorCode.INTERNAL_ERROR,
                "A monitored competitor has no source row.",
                status_code=500,
            )
        self._intake.pause(ctx, source_id)
        self._competitors.set_lifecycle(
            competitor_id, ctx.organization_id, _STATUS_PAUSED, decided_at=None
        )
        self._audit.record(
            ctx=ctx,
            action=AuditAction.COMPETITOR_PAUSED,
            entity_type="competitor",
            entity_id=competitor_id,
        )
        return self._require(ctx, competitor_id)

    def resume(self, ctx: TenantContext, competitor_id: uuid.UUID) -> Any:
        """Resume collection: the source is due again immediately."""
        snapshot = self._require(ctx, competitor_id)
        if snapshot.lifecycle != _STATUS_PAUSED:
            raise AppError(
                ErrorCode.CONFLICT,
                "Only a paused competitor can be resumed.",
                status_code=409,
                diagnostic=f"{COMPETITOR_INVALID_TRANSITION}: resume from {snapshot.lifecycle}",
            )
        source_id = self._competitors.monitored_source_id(competitor_id, ctx.organization_id)
        if source_id is not None:
            self._intake.resume(ctx, source_id)
        self._competitors.set_lifecycle(
            competitor_id, ctx.organization_id, _STATUS_MONITORED, decided_at=None
        )
        self._audit.record(
            ctx=ctx,
            action=AuditAction.COMPETITOR_RESUMED,
            entity_type="competitor",
            entity_id=competitor_id,
        )
        return self._require(ctx, competitor_id)

    def remove(self, ctx: TenantContext, competitor_id: uuid.UUID) -> None:
        """Delete the record; a monitored source pauses and unlinks (survives)."""
        snapshot = self._require(ctx, competitor_id)
        source_id = self._competitors.monitored_source_id(competitor_id, ctx.organization_id)
        if source_id is not None and snapshot.lifecycle == _STATUS_MONITORED:
            self._intake.pause(ctx, source_id)  # no silent collection afterwards
        self._competitors.delete(competitor_id, ctx.organization_id)
        self._audit.record(
            ctx=ctx,
            action=AuditAction.COMPETITOR_REMOVED,
            entity_type="competitor",
            entity_id=competitor_id,
            metadata={"name": snapshot.name},
        )

    # --- 5) details + coverage + schedule ----------------------------------------

    def update_details(
        self,
        ctx: TenantContext,
        competitor_id: uuid.UUID,
        *,
        name: str | None = None,
        market: str | None = None,
        notes: str | None = None,
        classification: str | None = None,
    ) -> Any:
        """Edit identity text (URL is immutable — dedupe integrity; see docs)."""
        self._require(ctx, competitor_id)
        try:
            clean_name = validate_competitor_name(name) if name is not None else None
            clean_market = validate_market(market) if market is not None else None
            clean_notes = validate_notes(notes) if notes is not None else None
        except CompetitorError as exc:
            raise self._from_domain(exc) from None
        if classification is not None and classification not in (
            "direct",
            "adjacent",
            "potential",
            "irrelevant",
        ):
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "The classification must be direct, adjacent, potential, or irrelevant.",
                status_code=422,
                diagnostic=f"classification {classification!r}",
            )
        self._competitors.update_details(
            competitor_id,
            ctx.organization_id,
            name=clean_name,
            market=clean_market,
            notes=clean_notes,
            classification=classification,
        )
        self._audit.record(
            ctx=ctx,
            action=AuditAction.COMPETITOR_UPDATED,
            entity_type="competitor",
            entity_id=competitor_id,
            metadata={
                "fields": [
                    k
                    for k, v in (
                        ("name", clean_name),
                        ("market", clean_market),
                        ("notes", clean_notes),
                        ("classification", classification),
                    )
                    if v is not None
                ]
            },
        )
        return self._require(ctx, competitor_id)

    def set_coverage(
        self,
        ctx: TenantContext,
        competitor_id: uuid.UUID,
        *,
        category_slug: str,
        status: str,
        confidence: str | None = None,
        evidence: dict[str, Any] | None = None,
    ) -> Any:
        """Record the per-category coverage fact (FR-034; the owner assesses)."""
        self._require(ctx, competitor_id)
        self._assert_category(ctx, category_slug)
        allowed = (
            CoverageStatus.VERIFIED.value,
            CoverageStatus.NOT_VERIFIED.value,
            CoverageStatus.UNKNOWN.value,
        )
        if status not in allowed:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "Coverage status must be verified, not_verified, or unknown.",
                status_code=422,
                diagnostic=f"coverage status {status!r}",
            )
        if confidence is not None and confidence not in (
            CoverageConfidence.HIGH.value,
            CoverageConfidence.MEDIUM.value,
            CoverageConfidence.LOW.value,
        ):
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "Coverage confidence must be high, medium, or low.",
                status_code=422,
                diagnostic=f"coverage confidence {confidence!r}",
            )
        now = self._clock.utcnow()
        self._coverage.upsert(
            row_id=new_id(),
            org_id=ctx.organization_id,
            competitor_id=competitor_id,
            category_slug=category_slug,
            status=status,
            confidence=confidence,
            evidence=evidence,
            verified_at=now if status == CoverageStatus.VERIFIED.value else None,
        )
        self._audit.record(
            ctx=ctx,
            action=AuditAction.COMPETITOR_COVERAGE_RECORDED,
            entity_type="competitor",
            entity_id=competitor_id,
            metadata={"category_slug": category_slug, "status": status},
        )
        return self.coverage(ctx, competitor_id)

    def coverage(self, ctx: TenantContext, competitor_id: uuid.UUID) -> list[Any]:
        """The coverage rows for the profile read."""
        self._require(ctx, competitor_id)
        return self._coverage.list_for_competitor(ctx.organization_id, competitor_id)

    def update_schedule(
        self, ctx: TenantContext, competitor_id: uuid.UUID, cadence_seconds: int | None
    ) -> Any:
        """Edit the monitored source's cadence (§13.3 'edit schedule')."""
        self._require(ctx, competitor_id)
        source_id = self._competitors.monitored_source_id(competitor_id, ctx.organization_id)
        if source_id is None:
            raise AppError(
                ErrorCode.CONFLICT,
                "This competitor has no monitored source to schedule.",
                status_code=409,
                diagnostic=COMPETITOR_NOT_MONITORED,
            )
        cadence = self._validated_cadence(cadence_seconds)
        self._intake.update_cadence(ctx, source_id, cadence)
        self._audit.record(
            ctx=ctx,
            action=AuditAction.COMPETITOR_SCHEDULE_UPDATED,
            entity_type="competitor",
            entity_id=competitor_id,
            metadata={"cadence_seconds": cadence},
        )
        return self._require(ctx, competitor_id)

    # --- 6) reads ------------------------------------------------------------------

    def list(
        self, ctx: TenantContext, *, lifecycle: str | None = None, search: str | None = None
    ) -> list[Any]:
        """The list page + the approval queue (lifecycle filter)."""
        return self._competitors.list_for_organization(
            ctx.organization_id, lifecycle=lifecycle, search=search
        )

    def get_profile(self, ctx: TenantContext, competitor_id: uuid.UUID) -> dict[str, Any]:
        """Identity + coverage + verification + monitored source health."""
        snapshot = self._require(ctx, competitor_id)
        coverage_rows = self._coverage.list_for_competitor(ctx.organization_id, competitor_id)
        source_id = self._competitors.monitored_source_id(competitor_id, ctx.organization_id)
        source = self._intake.get_detail(ctx, source_id) if source_id is not None else None
        return {
            "competitor": snapshot,
            "coverage": coverage_rows,
            "source": source,
        }
