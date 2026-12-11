"""The competitor intelligence API contracts (Phase 7, blueprint 13.3 + FR-030..036).

Owner/admin writes only (WriteRoleDep guard). Every rule violation answers
with the stable code in ``diagnostic`` (logged; the persistent state — e.g. a
blocked candidate — is what the UI reads back). Discovery requests (v9.5):
POST /discovery/requests returns ``202 Accepted`` immediately and the bounded
search/scrape/verify run executes as a background task; clients poll
GET /discovery/requests/{id} for the searching -> candidates_found ->
verifying -> owner_review progress. Set MP_DISCOVERY_ASYNC_REQUESTS=false to
restore the legacy blocking 201. Candidates always land in ``owner_review``,
never monitored (ADR-010).
"""

from __future__ import annotations

import contextlib
import logging
import threading
import time
import uuid
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Request, status
from pydantic import BaseModel, ConfigDict, Field

from marketpulse.api.deps import (
    CompetitorServiceDep,
    DiscoveryServiceDep,
    SettingsDep,
    TenantContextDep,
    WriteRoleDep,
    require_write_role,
)
from marketpulse.api.v1.routers.sources import WebSourceDetailResponse
from marketpulse.core.tenancy import TenantContext

router = APIRouter(prefix="/competitors", tags=["competitors"])
discovery_router = APIRouter(prefix="/discovery", tags=["competitors"])


class CompetitorResponse(BaseModel):
    """The lifecycle view of one competitor (identity + Phase 7 fields)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    name: str
    canonical_url: str | None
    market: str | None
    notes: str | None
    lifecycle: str
    classification: str
    origin: str
    verification: dict[str, Any] | None
    verified_at: datetime | None
    decided_at: datetime | None
    discovered_at: datetime | None
    discovery_request_id: uuid.UUID | None
    discovery_evidence: dict[str, Any] | None
    unresolved_questions: list[Any] | None
    created_at: datetime
    updated_at: datetime


class CoverageResponse(BaseModel):
    """One per-category coverage fact (FR-033/034)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    competitor_id: uuid.UUID
    category_slug: str
    status: str
    confidence: str | None
    evidence: dict[str, Any] | None
    verified_at: datetime | None


class DiscoveryRequestResponse(BaseModel):
    """One §8.6 workflow run (status, provider, honest error, count)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    entry_path: str
    market: str | None
    business_type: str | None
    category_slugs: list[str]
    query: str | None
    status: str
    provider: str | None
    error_code: str | None
    error_message: str | None
    candidates_found: int
    created_at: datetime
    updated_at: datetime


class CreateCompetitorRequest(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    canonical_url: str | None = Field(default=None, max_length=2000)
    market: str | None = Field(default=None, max_length=120)
    notes: str | None = Field(default=None, max_length=4000)
    classification: str = Field(
        default="potential", pattern="^(direct|adjacent|potential|irrelevant)$"
    )


class UpdateCompetitorRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    market: str | None = Field(default=None, max_length=120)
    notes: str | None = Field(default=None, max_length=4000)
    classification: str | None = Field(
        default=None, pattern="^(direct|adjacent|potential|irrelevant)$"
    )


class ApproveCompetitorRequest(BaseModel):
    classification: str | None = Field(
        default=None, pattern="^(direct|adjacent|potential|irrelevant)$"
    )
    start_monitoring: bool = False
    monitored_category_slug: str | None = Field(default=None, max_length=64)
    cadence_seconds: int | None = Field(default=None, ge=3600, le=604800)


class SetCoverageRequest(BaseModel):
    category_slug: str = Field(min_length=1, max_length=64)
    status: str = Field(pattern="^(verified|not_verified|unknown)$")
    confidence: str | None = Field(default=None, pattern="^(high|medium|low)$")
    evidence: dict[str, Any] | None = None


class UpdateScheduleRequest(BaseModel):
    cadence_seconds: int | None = Field(default=None, ge=3600, le=604800)


class CreateDiscoveryRequest(BaseModel):
    entry_path: Literal["guided", "question"]
    market: str | None = Field(default=None, max_length=120)
    business_type: str | None = Field(default=None, max_length=120)
    category_slugs: list[str] = Field(default_factory=list, max_length=8)
    query: str | None = Field(default=None, max_length=2000)


class DiscoveryOutcomeResponse(BaseModel):
    """The request snapshot plus the candidates it left in owner_review."""

    request: DiscoveryRequestResponse
    candidates: list[CompetitorResponse]


class CompetitorProfileResponse(BaseModel):
    """Identity + coverage + monitored source health (the profile read)."""

    competitor: CompetitorResponse
    coverage: list[CoverageResponse]
    source: dict[str, Any] | None


@router.get("", response_model=list[CompetitorResponse])
def list_competitors(
    ctx: TenantContextDep,
    svc: CompetitorServiceDep,
    lifecycle: str | None = None,
    search: str | None = None,
) -> list[CompetitorResponse]:
    """The competitor list (+ ``lifecycle=candidate`` for the approval queue)."""
    return [
        CompetitorResponse.model_validate(c)
        for c in svc.list(ctx, lifecycle=lifecycle, search=search)
    ]


@router.post("", response_model=CompetitorResponse, status_code=status.HTTP_201_CREATED)
def create_competitor(
    ctx: TenantContextDep,
    svc: CompetitorServiceDep,
    role: WriteRoleDep,
    body: CreateCompetitorRequest,
) -> CompetitorResponse:
    """Manual competitor setup (FR-030): starts ``verified``, never monitored."""
    require_write_role(role)
    created = svc.manual_add(
        ctx,
        name=body.name,
        canonical_url=body.canonical_url,
        market=body.market,
        notes=body.notes,
        classification=body.classification,
    )
    return CompetitorResponse.model_validate(created)


@router.get("/{competitor_id}", response_model=CompetitorProfileResponse)
def get_competitor(
    competitor_id: uuid.UUID,
    ctx: TenantContextDep,
    svc: CompetitorServiceDep,
) -> CompetitorProfileResponse:
    """The profile: identity, coverage facts, monitored source health."""
    profile = svc.get_profile(ctx, competitor_id)
    source = profile["source"]
    return CompetitorProfileResponse(
        competitor=CompetitorResponse.model_validate(profile["competitor"]),
        coverage=[CoverageResponse.model_validate(row) for row in profile["coverage"]],
        source=(
            WebSourceDetailResponse.model_validate(source, from_attributes=True).model_dump(
                mode="json"
            )
            if source is not None
            else None
        ),
    )


@router.post("/{competitor_id}/verify", response_model=CompetitorResponse)
def verify_competitor(
    competitor_id: uuid.UUID,
    ctx: TenantContextDep,
    svc: CompetitorServiceDep,
    role: WriteRoleDep,
) -> CompetitorResponse:
    """Bounded verification of the canonical website (8.6 verification step)."""
    require_write_role(role)
    verified = svc.verify(ctx, competitor_id)
    return CompetitorResponse.model_validate(verified)


@router.post("/{competitor_id}/approve", response_model=CompetitorResponse)
def approve_competitor(
    competitor_id: uuid.UUID,
    ctx: TenantContextDep,
    svc: CompetitorServiceDep,
    role: WriteRoleDep,
    body: ApproveCompetitorRequest,
) -> CompetitorResponse:
    """The approval gate (FR-035, ADR-010): optionally sets up monitoring."""
    require_write_role(role)
    approved = svc.approve(
        ctx,
        competitor_id,
        classification=body.classification,
        start_monitoring=body.start_monitoring,
        monitored_category_slug=body.monitored_category_slug,
        cadence_seconds=body.cadence_seconds,
    )
    return CompetitorResponse.model_validate(approved)


@router.post("/{competitor_id}/reject", response_model=CompetitorResponse)
def reject_competitor(
    competitor_id: uuid.UUID,
    ctx: TenantContextDep,
    svc: CompetitorServiceDep,
    role: WriteRoleDep,
) -> CompetitorResponse:
    """Owner says no: never collected; a monitored source pauses first."""
    require_write_role(role)
    rejected = svc.reject(ctx, competitor_id)
    return CompetitorResponse.model_validate(rejected)


@router.post("/{competitor_id}/pause", response_model=CompetitorResponse)
def pause_competitor(
    competitor_id: uuid.UUID,
    ctx: TenantContextDep,
    svc: CompetitorServiceDep,
    role: WriteRoleDep,
) -> CompetitorResponse:
    require_write_role(role)
    paused = svc.pause(ctx, competitor_id)
    return CompetitorResponse.model_validate(paused)


@router.post("/{competitor_id}/resume", response_model=CompetitorResponse)
def resume_competitor(
    competitor_id: uuid.UUID,
    ctx: TenantContextDep,
    svc: CompetitorServiceDep,
    role: WriteRoleDep,
) -> CompetitorResponse:
    require_write_role(role)
    resumed = svc.resume(ctx, competitor_id)
    return CompetitorResponse.model_validate(resumed)


@router.patch("/{competitor_id}", response_model=CompetitorResponse)
def update_competitor(
    competitor_id: uuid.UUID,
    ctx: TenantContextDep,
    svc: CompetitorServiceDep,
    role: WriteRoleDep,
    body: UpdateCompetitorRequest,
) -> CompetitorResponse:
    """Edit identity text (URL is immutable — one business, one record)."""
    require_write_role(role)
    updated = svc.update_details(
        ctx,
        competitor_id,
        name=body.name,
        market=body.market,
        notes=body.notes,
        classification=body.classification,
    )
    return CompetitorResponse.model_validate(updated)


@router.delete("/{competitor_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_competitor(
    competitor_id: uuid.UUID,
    ctx: TenantContextDep,
    svc: CompetitorServiceDep,
    role: WriteRoleDep,
) -> None:
    """Delete the record; a monitored source pauses and unlinks."""
    require_write_role(role)
    svc.remove(ctx, competitor_id)


@router.put("/{competitor_id}/coverage", response_model=list[CoverageResponse])
def set_coverage(
    competitor_id: uuid.UUID,
    ctx: TenantContextDep,
    svc: CompetitorServiceDep,
    role: WriteRoleDep,
    body: SetCoverageRequest,
) -> list[CoverageResponse]:
    """Record the per-category coverage fact (FR-034)."""
    require_write_role(role)
    rows = svc.set_coverage(
        ctx,
        competitor_id,
        category_slug=body.category_slug,
        status=body.status,
        confidence=body.confidence,
        evidence=body.evidence,
    )
    return [CoverageResponse.model_validate(row) for row in rows]


@router.post("/{competitor_id}/schedule", response_model=CompetitorResponse)
def update_schedule(
    competitor_id: uuid.UUID,
    ctx: TenantContextDep,
    svc: CompetitorServiceDep,
    role: WriteRoleDep,
    body: UpdateScheduleRequest,
) -> CompetitorResponse:
    """Edit the monitored source's cadence (§13.3 'edit schedule')."""
    require_write_role(role)
    updated = svc.update_schedule(ctx, competitor_id, body.cadence_seconds)
    return CompetitorResponse.model_validate(updated)


def _discovery_response(outcome: dict[str, Any]) -> DiscoveryOutcomeResponse:
    return DiscoveryOutcomeResponse(
        request=DiscoveryRequestResponse.model_validate(outcome["request"]),
        candidates=[CompetitorResponse.model_validate(c) for c in outcome["candidates"]],
    )


def _run_discovery_background(
    db_manager: Any,
    settings: Any,
    clock: Any,
    ctx: TenantContext,
    request_id: uuid.UUID,
) -> None:
    """The background half of the v9.5 async flow.

    ``DiscoveryService.run`` is blocking I/O over several seconds, and the
    request-scoped session the route used is closed once the response is
    sent. The runner opens a FRESH session from the app-level manager and
    rebuilds the exact service stack the dependency wiring builds per
    request (repositories -> intake -> competitor service -> discovery
    service). Failures follow the service's own honest-completion
    discipline: logged with the request id; the row keeps its last status
    and the UI shows a stalled run the owner can re-run.
    """

    from marketpulse.api.deps import _inspection_policy
    from marketpulse.application.services.audit import AuditService
    from marketpulse.application.services.competitors import CompetitorService
    from marketpulse.application.services.discovery import DiscoveryService
    from marketpulse.application.services.web_sources import WebSourceIntakeService
    from marketpulse.infrastructure.connectors.http_fetcher import PublicHttpFetcher
    from marketpulse.infrastructure.connectors.web_connector import WebsiteConnector
    from marketpulse.infrastructure.db.audit import SqlAlchemyAuditWriter
    from marketpulse.infrastructure.db.catalogue_repositories import (
        SqlAlchemyCategoryRepository,
    )
    from marketpulse.infrastructure.db.competitor_repositories import (
        SqlAlchemyCompetitorRepository,
        SqlAlchemyCoverageRepository,
        SqlAlchemyDiscoveryRequestRepository,
    )
    from marketpulse.infrastructure.db.session import set_tenant_context
    from marketpulse.infrastructure.db.web_repositories import (
        SqlAlchemySourceCapabilityRepository,
        SqlAlchemyWebSourceRepository,
    )
    from marketpulse.infrastructure.discovery.registry import DiscoverySearchProviderAdapter

    logger = logging.getLogger("marketpulse.discovery.background")
    session = db_manager.session_factory()
    try:
        # v9.5 commit-ordering guard: the route commits the request row
        # BEFORE scheduling this task, so it is already visible; the probe is
        # a short defensive grace window (2 s) against exotic pool stalls.
        from sqlalchemy import select as _select

        from marketpulse.infrastructure.db.models.competitor import DiscoveryRequestORM

        for _attempt in range(4):
            probe = session.execute(
                _select(DiscoveryRequestORM.id).where(DiscoveryRequestORM.id == request_id)
            ).scalar_one_or_none()
            session.rollback()  # end the probe txn so the real one starts fresh
            if probe is not None:
                break
            time.sleep(0.5)
        with session.begin():
            set_tenant_context(session, ctx)
            audit = AuditService(SqlAlchemyAuditWriter(session))
            policy = _inspection_policy(settings)
            connector = WebsiteConnector(PublicHttpFetcher(policy), policy)
            intake = WebSourceIntakeService(
                web_sources=SqlAlchemyWebSourceRepository(session),
                capabilities=SqlAlchemySourceCapabilityRepository(session),
                categories=SqlAlchemyCategoryRepository(session),
                audit=audit,
                clock=clock,
                inspection_policy=policy,
            )
            competitor_service = CompetitorService(
                competitors=SqlAlchemyCompetitorRepository(session),
                coverage=SqlAlchemyCoverageRepository(session),
                discovery_requests=SqlAlchemyDiscoveryRequestRepository(session),
                categories=SqlAlchemyCategoryRepository(session),
                intake=intake,
                audit=audit,
                clock=clock,
                connector=connector,
            )
            svc = DiscoveryService(
                requests=SqlAlchemyDiscoveryRequestRepository(session),
                competitors=SqlAlchemyCompetitorRepository(session),
                categories=SqlAlchemyCategoryRepository(session),
                competitor_service=competitor_service,
                audit=audit,
                clock=clock,
                provider=DiscoverySearchProviderAdapter(settings),
                connector=connector,
                candidates_per_request=settings.discovery_candidates_per_request,
            )
            svc.run(ctx, request_id)
    except Exception:
        logger.exception("background discovery run %s failed", request_id)
        with contextlib.suppress(Exception):  # rollback failure must not mask it
            session.rollback()
    finally:
        session.close()


@discovery_router.post("/requests", response_model=DiscoveryOutcomeResponse, status_code=202)
def create_discovery_request(
    ctx: TenantContextDep,
    svc: DiscoveryServiceDep,
    role: WriteRoleDep,
    body: CreateDiscoveryRequest,
    request: Request,
    settings: SettingsDep,
) -> DiscoveryOutcomeResponse:
    """Start one bounded discovery (FR-031/032); candidates land unmonitored.

    v9.5 async flow: 202 + the ``searching`` snapshot now; the run finishes
    in the background and the client polls GET /requests/{id}.
    MP_DISCOVERY_ASYNC_REQUESTS=false keeps the old blocking semantics (the
    outcome is returned fully populated, status code still 202 for a stable
    client contract).
    """
    require_write_role(role)
    db_manager = getattr(request.app.state, "db_manager", None)
    if settings.discovery_async_requests and db_manager is not None:
        outcome = svc.create(
            ctx,
            entry_path=body.entry_path,
            market=body.market,
            business_type=body.business_type,
            category_slugs=tuple(body.category_slugs),
            query=body.query,
        )
        request_id = outcome["request"].id
        # v9.5 ordering fix: FastAPI 0.165 runs BackgroundTasks INSIDE the
        # dependency exit stack — before get_db_session commits — so a task
        # on a fresh session cannot see the just-created row (verified live:
        # the run stayed "searching" forever). A short delayed dispatch lets
        # the response transaction commit first; the runner still has its
        # own defensive visibility probe. The search takes seconds anyway,
        # so 250 ms changes nothing observable for the user.
        timer = threading.Timer(
            0.25,
            _run_discovery_background,
            args=(db_manager, request.app.state.settings, request.app.state.clock, ctx, request_id),
        )
        timer.daemon = True
        timer.start()
        return _discovery_response(outcome)
    outcome = svc.request(
        ctx,
        entry_path=body.entry_path,
        market=body.market,
        business_type=body.business_type,
        category_slugs=tuple(body.category_slugs),
        query=body.query,
    )
    return _discovery_response(outcome)


@discovery_router.get("/requests", response_model=list[DiscoveryRequestResponse])
def list_discovery_requests(
    ctx: TenantContextDep,
    svc: DiscoveryServiceDep,
    limit: int = 20,
) -> list[DiscoveryRequestResponse]:
    """v9.5: the workspace's recent discovery requests (newest first).

    The discovery workspace lists prior runs so the owner can reopen a
    review queue instead of re-running a search.
    """
    return [DiscoveryRequestResponse.model_validate(row) for row in svc.list_requests(ctx, limit)]


@discovery_router.get("/requests/{request_id}", response_model=DiscoveryOutcomeResponse)
def get_discovery_request(
    request_id: uuid.UUID,
    ctx: TenantContextDep,
    svc: DiscoveryServiceDep,
) -> DiscoveryOutcomeResponse:
    """The request + its candidates (the review queue read)."""
    outcome = svc.get(ctx, request_id)
    return _discovery_response(outcome)
