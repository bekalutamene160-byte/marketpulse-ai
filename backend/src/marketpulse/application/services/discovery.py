"""The competitor discovery workflow (Phase 7, blueprint 8.6 + FR-031/032).

v9.5 flow — one request becomes a background run the UI can watch:

1. The owner creates a request (guided: market + business type + categories;
   question: free text, e.g. "Find more smartphone retailers in Addis Ababa").
   The route returns ``202 Accepted`` immediately with the ``searching``
   snapshot; the search/scrape/verify work runs in a FastAPI BackgroundTask.
   (The old synchronous route held the HTTP request open for the whole
   10-80 s window — observed live — tripping client timeouts and the
   slow-request logger. ``MP_DISCOVERY_ASYNC_REQUESTS=false`` restores the
   old blocking behavior for API clients that want it.)
2. The configured :class:`SearchProvider` returns CANDIDATE PROPOSALS —
   never approvals. No provider configured: the request completes HONESTLY
   with the stable ``DISCOVERY_PROVIDER_UNCONFIGURED`` code (§8.6: the core
   product works without a search API; manual entries always remain).
3. Each proposal becomes a ``candidate`` competitor row, DEDUPLICATED against
   existing records by canonical URL (one business, one record; a REJECTED
   URL never re-enters — its row exists). The per-request cap is
   ``MP_DISCOVERY_CANDIDATES_PER_REQUEST`` (default 12; the old hard-coded 5
   was the "only a few limited results" complaint).
4. Every candidate with a URL is verified with the SAME bounded inspection the
   Phase 6 connector performs (SSRF/robots-checked, few pages) — in parallel
   with a bounded pool. The honest report (or the honest failure) lands on
   the candidate row.
5. The request lands in ``owner_review`` with ``candidates_found`` recorded;
   candidates move only when the owner decides (approve/reject) through the
   competitor service. The UI polls GET /discovery/requests/{id} and shows
   the searching -> candidates_found -> verifying -> owner_review progress.

Scheduled (recurring) discovery rides the same deterministic workflow when the
ops phase adds its scheduler; nothing here assumes it.
"""

from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from marketpulse.application.ports.catalogue import CategoryRepository
from marketpulse.application.ports.competitors import (
    CompetitorRepository,
    DiscoveryRequestRepository,
    DiscoveryRequestSnapshot,
    SearchProvider,
)
from marketpulse.application.ports.sources import InspectRequest
from marketpulse.application.ports.web_collection import WebInspector
from marketpulse.application.services.audit import AuditService
from marketpulse.application.services.competitors import CompetitorService
from marketpulse.core.clock import Clock
from marketpulse.core.errors import AppError, ErrorCode
from marketpulse.core.ids import new_id
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.audit import AuditAction
from marketpulse.domain.competitors import (
    CompetitorError,
    CompetitorLifecycle,
    CompetitorOrigin,
    DiscoveryEntryPath,
    DiscoveryRequestStatus,
    normalize_competitor_url,
    validate_competitor_name,
    validate_market,
)
from marketpulse.domain.web_collection import TransientFetchError, UrlPolicyError

#: Proposals accepted per request (§8.6: discovery is bounded, not a crawl).
#: v9.5: configurable via Settings.discovery_candidates_per_request (default
#: 12, capped le=50). The service still clamps to this bound as a hard stop.
MAX_CANDIDATES_PER_REQUEST = 12

#: Parallel website inspections during the verifying stage (bounded pool).
_VERIFY_WORKERS = 4

_VERIFIABLE = (CompetitorLifecycle.CANDIDATE.value, CompetitorLifecycle.VERIFIED.value)


class DiscoveryService:
    """Question/guided discovery: candidates in, owner_review out, nothing more."""

    def __init__(
        self,
        *,
        requests: DiscoveryRequestRepository,
        competitors: CompetitorRepository,
        categories: CategoryRepository,
        competitor_service: CompetitorService,
        audit: AuditService,
        clock: Clock,
        provider: SearchProvider,
        connector: WebInspector,
        candidates_per_request: int = MAX_CANDIDATES_PER_REQUEST,
    ) -> None:
        self._requests = requests
        self._competitors = competitors
        self._categories = categories
        self._competitor_service = competitor_service
        self._audit = audit
        self._clock = clock
        self._provider = provider
        self._connector = connector
        self._candidates_per_request = max(1, min(int(candidates_per_request), 50))

    def _assert_categories(self, ctx: TenantContext, category_slugs: tuple[str, ...]) -> None:
        for slug in category_slugs:
            if self._categories.get_by_slug(slug, ctx.organization_id) is None:
                raise AppError(
                    ErrorCode.NOT_FOUND,
                    "The category does not exist for this organization.",
                    status_code=404,
                    diagnostic=f"discovery: unknown category slug {slug!r}",
                )

    def request(
        self,
        ctx: TenantContext,
        *,
        entry_path: str,
        market: str | None = None,
        business_type: str | None = None,
        category_slugs: tuple[str, ...] = (),
        query: str | None = None,
    ) -> dict[str, Any]:
        """Create + run one discovery request; candidates land in owner_review.

        Kept as the synchronous path (API clients and every pinned test): the
        v9.5 async route wraps exactly this call in a background task.
        """
        request_id = self._create_request_row(
            ctx,
            entry_path=entry_path,
            market=market,
            business_type=business_type,
            category_slugs=category_slugs,
            query=query,
        )
        return self.run(ctx, request_id)

    def _create_request_row(
        self,
        ctx: TenantContext,
        *,
        entry_path: str,
        market: str | None,
        business_type: str | None,
        category_slugs: tuple[str, ...],
        query: str | None,
    ) -> uuid.UUID:
        """Validate the input and persist the request row (status=searching)."""
        if entry_path not in (DiscoveryEntryPath.GUIDED.value, DiscoveryEntryPath.QUESTION.value):
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "The discovery entry path must be guided or question.",
                status_code=422,
                diagnostic=f"entry path {entry_path!r}",
            )
        clean_market = validate_market(market)
        clean_query = (query or "").strip() or None
        category_slugs = tuple(slug.strip() for slug in category_slugs if slug.strip())
        self._assert_categories(ctx, category_slugs)
        if entry_path == DiscoveryEntryPath.GUIDED.value:
            if not clean_market or not (business_type or "").strip():
                raise AppError(
                    ErrorCode.VALIDATION_ERROR,
                    "Guided discovery requires a market and a business type.",
                    status_code=422,
                    diagnostic="guided discovery missing market/business_type",
                )
        elif not clean_query:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "Question-driven discovery requires the question text.",
                status_code=422,
                diagnostic="question discovery missing query",
            )
        business_type = (business_type or "").strip() or None
        request_id = new_id()
        self._requests.create(
            request_id=request_id,
            org_id=ctx.organization_id,
            entry_path=entry_path,
            market=clean_market,
            business_type=business_type,
            category_slugs=category_slugs,
            query=clean_query,
            provider=self._provider.name,
        )
        self._audit.record(
            ctx=ctx,
            action=AuditAction.DISCOVERY_REQUESTED,
            entity_type="discovery_request",
            entity_id=request_id,
            metadata={"entry_path": entry_path, "provider": self._provider.name},
        )
        self._requests.set_status(
            request_id, ctx.organization_id, DiscoveryRequestStatus.SEARCHING.value
        )
        return request_id

    def create(
        self,
        ctx: TenantContext,
        *,
        entry_path: str,
        market: str | None = None,
        business_type: str | None = None,
        category_slugs: tuple[str, ...] = (),
        query: str | None = None,
    ) -> dict[str, Any]:
        """The 202 path: validate + persist, return the searching snapshot NOW."""
        request_id = self._create_request_row(
            ctx,
            entry_path=entry_path,
            market=market,
            business_type=business_type,
            category_slugs=category_slugs,
            query=query,
        )
        return {
            "request": self._require(ctx, request_id),
            "candidates": [],
        }

    def run(self, ctx: TenantContext, request_id: uuid.UUID) -> dict[str, Any]:
        """Execute a persisted request: search -> candidates -> verify -> review.

        Split from ``request`` (v9.5) so the async route can schedule exactly
        this on a background task after ``create`` returned 202. Idempotence
        is the caller's contract (the route schedules run exactly once).
        """
        snapshot = self._require(ctx, request_id)
        clean_market = snapshot.market
        clean_query = snapshot.query
        business_type = snapshot.business_type
        category_slugs = tuple(snapshot.category_slugs)
        limit = self._candidates_per_request
        try:
            proposals = self._provider.search(
                market=clean_market,
                business_type=business_type,
                category_slugs=category_slugs,
                query=clean_query,
                limit=limit,
            )
        except CompetitorError as exc:
            # Honest completion: the workflow ran and concluded with the reason.
            self._requests.set_status(
                request_id,
                ctx.organization_id,
                DiscoveryRequestStatus.COMPLETED.value,
                error_code=exc.error_code,
                error_message=exc.message,
            )
            self._audit.record(
                ctx=ctx,
                action=AuditAction.DISCOVERY_COMPLETED,
                entity_type="discovery_request",
                entity_id=request_id,
                metadata={"outcome": exc.error_code},
            )
            return {"request": self._require(ctx, request_id), "candidates": []}
        self._requests.set_status(
            request_id,
            ctx.organization_id,
            DiscoveryRequestStatus.CANDIDATES_FOUND.value,
            candidates_found=len(proposals),
        )
        now = self._clock.utcnow()
        created: list[uuid.UUID] = []
        skipped_duplicates = 0
        for proposal in proposals[:limit]:
            try:
                clean_name = validate_competitor_name(proposal.name)
            except CompetitorError:
                continue  # a nameless proposal is not a candidate; never guessed
            clean_url = normalize_competitor_url(proposal.url)
            if clean_url is not None:
                existing = self._competitors.find_by_url(ctx.organization_id, clean_url)
                if existing is not None:
                    skipped_duplicates += 1  # one business, one record (incl. rejected)
                    continue
            competitor_id = new_id()
            self._competitors.create(
                competitor_id=competitor_id,
                org_id=ctx.organization_id,
                name=clean_name,
                canonical_url=clean_url,
                market=proposal.market or clean_market,
                notes=None,
                lifecycle=CompetitorLifecycle.CANDIDATE.value,
                classification="potential",
                origin=CompetitorOrigin.DISCOVERY.value,
                verification=None,
                verified_at=None,
                decided_at=None,
                discovery_request_id=request_id,
                discovery_evidence=dict(proposal.evidence),
                unresolved_questions=list(proposal.unresolved_questions),
                discovered_at=now,
            )
            created.append(competitor_id)
            if proposal.category_slug:
                self._competitor_service.set_coverage(
                    ctx,
                    competitor_id,
                    category_slug=proposal.category_slug,
                    status="unknown",
                    evidence=dict(proposal.evidence),
                )
        self._requests.set_status(
            request_id,
            ctx.organization_id,
            DiscoveryRequestStatus.VERIFYING.value,
            candidates_found=len(created),
        )
        self._verify_candidates(ctx, created)
        self._requests.set_status(
            request_id,
            ctx.organization_id,
            DiscoveryRequestStatus.OWNER_REVIEW.value,
            candidates_found=len(created),
        )
        self._audit.record(
            ctx=ctx,
            action=AuditAction.DISCOVERY_COMPLETED,
            entity_type="discovery_request",
            entity_id=request_id,
            metadata={
                "candidates_found": len(created),
                "skipped_duplicates": skipped_duplicates,
            },
        )
        candidates = [self._competitors.get_snapshot(cid, ctx.organization_id) for cid in created]
        return {
            "request": self._require(ctx, request_id),
            "candidates": [c for c in candidates if c is not None],
        }

    def _verify_candidates(self, ctx: TenantContext, created: list[uuid.UUID]) -> None:
        """Bounded PARALLEL verification of every URL-bearing candidate.

        The same honest inspection as the Phase 6 connector (failures are
        recorded, never hidden); v9.5 runs the inspections in a bounded
        thread pool (default 4) instead of one-by-one — 12 candidates used
        to stack 12 x (up to 3 pages x 10 s) sequentially on the request.
        """

        def _verify_one(competitor_id: uuid.UUID) -> None:
            snapshot = self._competitors.get_snapshot(competitor_id, ctx.organization_id)
            if snapshot is None or not snapshot.canonical_url:
                return  # name-only candidates stay candidates (unresolved question)
            try:
                report = self._connector.inspect_detailed(
                    InspectRequest(source_url=snapshot.canonical_url)
                )
                self._competitors.record_verification(
                    competitor_id,
                    ctx.organization_id,
                    verification=report,
                    verified_at=self._clock.utcnow(),
                    lifecycle=CompetitorLifecycle.VERIFIED.value,
                )
            except UrlPolicyError as exc:
                self._competitors.record_verification(
                    competitor_id,
                    ctx.organization_id,
                    verification={"error": exc.error_code, "message": exc.message},
                    verified_at=self._clock.utcnow(),
                    lifecycle=snapshot.lifecycle,
                )
            except TransientFetchError:
                # Verification is best-effort within the request; the candidate
                # stays a candidate and the owner can re-verify from the queue.
                return

        if not created:
            return
        with ThreadPoolExecutor(max_workers=min(_VERIFY_WORKERS, len(created))) as pool:
            list(pool.map(_verify_one, created))

    def get(self, ctx: TenantContext, request_id: uuid.UUID) -> dict[str, Any]:
        """The request snapshot + its candidates (the review queue read)."""
        snapshot = self._require(ctx, request_id)
        return {
            "request": snapshot,
            "candidates": self._competitors.list_for_request(request_id, ctx.organization_id),
        }

    def list_requests(self, ctx: TenantContext, limit: int = 20) -> list[DiscoveryRequestSnapshot]:
        """v9.5: the workspace's recent requests, newest first (re-run review)."""
        return self._requests.list_recent(ctx.organization_id, limit=limit)

    def _require(self, ctx: TenantContext, request_id: uuid.UUID) -> DiscoveryRequestSnapshot:
        snapshot = self._requests.get_snapshot(request_id, ctx.organization_id)
        if snapshot is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                "The discovery request does not exist for this organization.",
                status_code=404,
                diagnostic=f"discovery request {request_id} unknown to org",
            )
        return snapshot
