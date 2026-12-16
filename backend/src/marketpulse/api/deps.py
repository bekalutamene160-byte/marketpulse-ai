"""FastAPI dependencies: how endpoints receive their collaborators.

Endpoints never build settings, sessions or services themselves. They ask for them
here, and the composition root (``marketpulse.main``) decides what is provided on
``app.state``. Tests swap them freely via ``app.dependency_overrides`` or by
injecting doubles through ``create_app``.

The tenant-scoped dependency chain is, in order:

    get_tenant_context  (resolve the org/user from the request, 401 if absent)
      -> get_db_session (open a tx, SET LOCAL app.tenant_id, yield, commit/rollback)
         -> get_*_service (build repository + service against that session)

Resolution order matters: the tenant context must be known before the session opens,
because ``SET LOCAL`` needs the tenant id, and the session transaction must be open
before ``SET LOCAL`` is issued (ADR-0022). FastAPI resolves dependencies in the order
they appear in the endpoint signature, so endpoints declare ``ctx`` before the
service that consumes the session.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from typing import Annotated, cast

from fastapi import Depends, Request
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from marketpulse.application.ports.analyst import AnalystAgent
from marketpulse.application.ports.competitors import SearchProvider
from marketpulse.application.ports.evidence import EvidenceStorage
from marketpulse.application.ports.repositories import (
    MembershipRepository,
    OrganizationRepository,
    UserRepository,
    WorkspaceRepository,
)
from marketpulse.application.ports.web_collection import policy_from_budgets
from marketpulse.application.services.alerts import AlertService, DeliveryService
from marketpulse.application.services.analyst import AnalystService
from marketpulse.application.services.audit import AuditService
from marketpulse.application.services.auth import AuthenticationService
from marketpulse.application.services.catalogue import CatalogueService
from marketpulse.application.services.competitors import CompetitorService
from marketpulse.application.services.deterministic_analyst import DeterministicAnalyst
from marketpulse.application.services.discovery import DiscoveryService
from marketpulse.application.services.fixtures import FixtureImportService
from marketpulse.application.services.imports import ImportService
from marketpulse.application.services.insights import InsightsService
from marketpulse.application.services.matching import MatchService
from marketpulse.application.services.opportunities import OpportunityService
from marketpulse.application.services.ops import OpsService
from marketpulse.application.services.organizations import OrganizationService
from marketpulse.application.services.price_intelligence import PriceIntelligenceService
from marketpulse.application.services.provisioning import TenantProvisioningService
from marketpulse.application.services.readiness import ReadinessService
from marketpulse.application.services.reports import ReportService
from marketpulse.application.services.signup import SignupService
from marketpulse.application.services.tenancy import TenantContextService
from marketpulse.application.services.tool_gateway import ToolGateway
from marketpulse.application.services.trends import FeedbackService, TrendsService
from marketpulse.application.services.web_sources import WebSourceIntakeService
from marketpulse.application.services.workflows import WorkflowService
from marketpulse.application.services.workspaces import WorkspaceService
from marketpulse.config import Settings
from marketpulse.core.clock import Clock
from marketpulse.core.errors import AppError, ErrorCode
from marketpulse.core.ratelimit import FixedWindowRateLimiter
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.csv_import import ColumnMapping
from marketpulse.domain.tenancy import WRITE_ROLES, Role
from marketpulse.domain.web_collection import WebCollectPolicy
from marketpulse.infrastructure.connectors.csv_connector import CsvConnector
from marketpulse.infrastructure.connectors.http_fetcher import PublicHttpFetcher
from marketpulse.infrastructure.connectors.web_connector import WebsiteConnector
from marketpulse.infrastructure.db.alert_repositories import (
    SqlAlchemyAlertRepository,
    SqlAlchemyAlertRuleRepository,
    SqlAlchemyDeliveryRepository,
    SqlAlchemyPreferenceRepository,
    SqlAlchemyRecipientReader,
)
from marketpulse.infrastructure.db.analyst_repositories import (
    SqlAlchemyAgentRunRepository,
    SqlAlchemyConversationRepository,
    SqlAlchemyWorkspaceMemoryRepository,
)
from marketpulse.infrastructure.db.analyst_tool_catalog import SqlAlchemyAnalystToolCatalog
from marketpulse.infrastructure.db.audit import SqlAlchemyAuditWriter
from marketpulse.infrastructure.db.auth import (
    Argon2PasswordHasher,
    SecretsTokenGenerator,
    SqlAlchemyCredentialReader,
    SqlAlchemyMembershipByUserReader,
    SqlAlchemySessionStore,
    SqlAlchemyTenantScope,
    SqlAlchemyUserAccountReader,
)
from marketpulse.infrastructure.db.catalogue_repositories import (
    SqlAlchemyCategoryRepository,
    SqlAlchemyProductRepository,
    SqlAlchemySourceRepository,
)
from marketpulse.infrastructure.db.competitor_repositories import (
    SqlAlchemyCompetitorRepository,
    SqlAlchemyCoverageRepository,
    SqlAlchemyDiscoveryRequestRepository,
)
from marketpulse.infrastructure.db.import_repositories import (
    SqlAlchemyCollectionRunRepository,
    SqlAlchemyEvidenceRepository,
)
from marketpulse.infrastructure.db.matching_repositories import (
    SqlAlchemyMatchCandidateReader,
    SqlAlchemyMatchRepository,
)
from marketpulse.infrastructure.db.opportunities_repositories import (
    SqlAlchemyOpportunityInputsProvider,
    SqlAlchemyOpportunityRepository,
    SqlAlchemyOpportunitySettingsRepository,
)
from marketpulse.infrastructure.db.ops_repositories import (
    SqlAlchemyHealthReader,
    SqlAlchemyOpsReader,
    SqlAlchemyUsageReader,
)
from marketpulse.infrastructure.db.reports_repositories import (
    SqlAlchemyReportInputsProvider,
    SqlAlchemyReportRepository,
)
from marketpulse.infrastructure.db.repositories import (
    SqlAlchemyAuditEventRepository,
    SqlAlchemyMembershipRepository,
    SqlAlchemyOrganizationRepository,
    SqlAlchemyUserRepository,
    SqlAlchemyWorkspaceRepository,
)
from marketpulse.infrastructure.db.session import DatabaseSessionManager, set_tenant_context
from marketpulse.infrastructure.db.trends_repositories import (
    SqlAlchemyFeedbackItemRepository,
    SqlAlchemyFeedbackThemeRepository,
    SqlAlchemyTrendRepository,
)
from marketpulse.infrastructure.db.web_repositories import (
    SqlAlchemySourceCapabilityRepository,
    SqlAlchemyWebSourceRepository,
)
from marketpulse.infrastructure.db.workflow_repositories import (
    SqlAlchemyOutboxRepository,
    SqlAlchemyWorkerLeaseStore,
    SqlAlchemyWorkflowRunRepository,
)
from marketpulse.infrastructure.discovery.registry import DiscoverySearchProviderAdapter
from marketpulse.infrastructure.llm.hybrid_agent import HybridAnalyst
from marketpulse.infrastructure.llm.pydantic_ai_agent import (
    PydanticAIAnalyst,
)
from marketpulse.infrastructure.llm.pydantic_ai_agent import (
    pydantic_ai_available as _pydantic_ai_available,
)


# --- Phase 0 dependencies (unchanged) ---
def get_app_settings(request: Request) -> Settings:
    return cast(Settings, request.app.state.settings)


def get_readiness_service(request: Request) -> ReadinessService:
    return cast(ReadinessService, request.app.state.readiness_service)


SettingsDep = Annotated[Settings, Depends(get_app_settings)]
ReadinessDep = Annotated[ReadinessService, Depends(get_readiness_service)]


# --- Phase 1 dependencies ---
def get_db_manager(request: Request) -> DatabaseSessionManager | None:
    return cast("DatabaseSessionManager | None", getattr(request.app.state, "db_manager", None))


def get_clock(request: Request) -> Clock:
    return cast(Clock, request.app.state.clock)


def get_tenant_context_service(request: Request) -> TenantContextService:
    # The resolver is wired by the composition root (dev header in local/test, auth
    # in Phase 2). It may be None where no tenant source is configured yet; the
    # service fails closed (401) in that case.
    resolver = getattr(request.app.state, "tenant_resolver", None)
    return TenantContextService(resolver)


def get_tenant_context(
    service: Annotated[TenantContextService, Depends(get_tenant_context_service)],
    request: Request,
) -> TenantContext:
    # request.headers is a Starlette Headers (case-insensitive Mapping[str, str]).
    return service.resolve(request.headers)


TenantContextDep = Annotated[TenantContext, Depends(get_tenant_context)]


def get_db_session(
    ctx: TenantContextDep,
    manager: Annotated[DatabaseSessionManager | None, Depends(get_db_manager)],
) -> Iterator[Session]:
    if manager is None:
        # staging/production refuse to start without a database, so this only fires
        # in a misconfigured local environment. Surface it as 503, not a 500.
        raise AppError(
            ErrorCode.SERVICE_UNAVAILABLE,
            "The database is not configured; the service is not ready.",
            status_code=503,
            diagnostic="db_manager is None",
        )
    # v8.2: fast-fail while the circuit is open. When the database is unreachable
    # (Neon paused, network/DNS down), every request used to pay the full connect
    # timeout — 12-77 s each, saturating the threadpool until the UI froze. The
    # circuit answers in milliseconds with an honest message and a concrete
    # retry window; a single probe passes after the cool-down and its outcome
    # closes or re-opens the circuit, so recovery needs no human restart.
    if not manager.circuit.allow_attempt():
        retry_s = max(1, int(manager.circuit.seconds_until_probe()) + 1)
        raise AppError(
            ErrorCode.SERVICE_UNAVAILABLE,
            "The database is unreachable right now - the API answered immediately "
            f"instead of hanging. Retry in ~{retry_s} s; if this persists, check "
            "your internet/VPN and whether Neon is paused (Monitoring > System "
            "status shows the same diagnosis).",
            status_code=503,
            diagnostic=f"db circuit open: {manager.circuit.snapshot()}",
        )
    session = manager.session_factory()
    tx = session.begin()
    try:
        # SET LOCAL must run inside the open transaction; set_tenant_context issues
        # parameterized set_config(..., true) so the tenant id never hits SQL text.
        set_tenant_context(session, ctx)
        yield session
        tx.commit()
        manager.circuit.record_success()
    except OperationalError as exc:
        # A connection-level failure (timeout, DNS, refused, dropped socket):
        # count it on the circuit and answer 503 with the friendly message.
        # v9.6.1: the rollback itself can raise on a dead connection (the live
        # Neon outage leaked raw 500s exactly here, and the crash also skipped
        # record_failure so the breaker never opened) - guard it so the
        # breaker ALWAYS records and the client ALWAYS gets the 503.
        try:
            tx.rollback()
        except Exception:  # noqa: BLE001 - the connection is already gone
            session.invalidate()
        manager.circuit.record_failure(type(exc).__name__)
        raise AppError(
            ErrorCode.SERVICE_UNAVAILABLE,
            "The database connection failed - the API answered immediately "
            "instead of hanging. If this persists, check your internet/VPN and "
            "whether Neon is paused (Monitoring > System status shows the same "
            "diagnosis).",
            status_code=503,
            diagnostic=f"OperationalError: {str(exc)[:180]}",
        ) from exc
    except Exception:
        try:
            tx.rollback()
        except Exception:  # noqa: BLE001 - best-effort cleanup, original error wins
            session.invalidate()
        raise
    finally:
        session.close()


DbSessionDep = Annotated[Session, Depends(get_db_session)]


def get_organization_repository(session: DbSessionDep) -> OrganizationRepository:
    return SqlAlchemyOrganizationRepository(session)


def get_workspace_repository(session: DbSessionDep) -> WorkspaceRepository:
    return SqlAlchemyWorkspaceRepository(session)


def get_audit_writer(session: DbSessionDep) -> SqlAlchemyAuditWriter:
    return SqlAlchemyAuditWriter(session)


def get_audit_service(
    writer: Annotated[SqlAlchemyAuditWriter, Depends(get_audit_writer)],
) -> AuditService:
    return AuditService(writer)


def get_organization_service(
    orgs: Annotated[OrganizationRepository, Depends(get_organization_repository)],
) -> OrganizationService:
    return OrganizationService(orgs)


def get_workspace_service(
    workspaces: Annotated[WorkspaceRepository, Depends(get_workspace_repository)],
    audit: Annotated[AuditService, Depends(get_audit_service)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> WorkspaceService:
    return WorkspaceService(workspaces, audit, clock)


def get_audit_event_repository(session: DbSessionDep) -> SqlAlchemyAuditEventRepository:
    return SqlAlchemyAuditEventRepository(session)


OrganizationServiceDep = Annotated[OrganizationService, Depends(get_organization_service)]
WorkspaceServiceDep = Annotated[WorkspaceService, Depends(get_workspace_service)]
AuditEventRepositoryDep = Annotated[
    SqlAlchemyAuditEventRepository, Depends(get_audit_event_repository)
]
ClockDep = Annotated[Clock, Depends(get_clock)]


# --- Phase 3 dependencies (catalogue) ---
def get_catalogue_service(
    session: DbSessionDep,
    audit: Annotated[AuditService, Depends(get_audit_service)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> CatalogueService:
    """The catalogue use cases on the caller's tenant-scoped session."""
    return CatalogueService(
        categories=SqlAlchemyCategoryRepository(session),
        sources=SqlAlchemySourceRepository(session),
        products=SqlAlchemyProductRepository(session),
        audit=audit,
        clock=clock,
    )


CatalogueServiceDep = Annotated[CatalogueService, Depends(get_catalogue_service)]


# --- Phase 4 dependencies (CSV import) ---
def get_evidence_storage(request: Request) -> EvidenceStorage:
    storage = getattr(request.app.state, "evidence_storage", None)
    if storage is None:  # only possible if the app was built bypassing create_app
        raise AppError(
            ErrorCode.SERVICE_UNAVAILABLE,
            "Evidence storage is not configured; the service is not ready.",
            status_code=503,
            diagnostic="app.state.evidence_storage is None",
        )
    return cast(EvidenceStorage, storage)


def get_import_service(
    session: DbSessionDep,
    storage: Annotated[EvidenceStorage, Depends(get_evidence_storage)],
    audit: Annotated[AuditService, Depends(get_audit_service)],
    clock: Annotated[Clock, Depends(get_clock)],
    settings: SettingsDep,
) -> ImportService:
    """The CSV import use cases on the caller's tenant-scoped session.

    The import reuses the CENTRAL import path (FixtureImportService) for row
    validation, product/listing idempotency and observation persistence — the
    blueprint 8.3 rule that a connector never bypasses central services.
    """
    return ImportService(
        evidence=SqlAlchemyEvidenceRepository(session),
        runs=SqlAlchemyCollectionRunRepository(session),
        storage=storage,
        fixtures=FixtureImportService(
            categories=SqlAlchemyCategoryRepository(session),
            sources=SqlAlchemySourceRepository(session),
            products=SqlAlchemyProductRepository(session),
        ),
        sources=SqlAlchemySourceRepository(session),
        categories=SqlAlchemyCategoryRepository(session),
        audit=audit,
        clock=clock,
        max_upload_bytes=settings.max_upload_bytes,
        max_rows=settings.import_max_rows,
    )


ImportServiceDep = Annotated[ImportService, Depends(get_import_service)]


# --- Phase 5 dependencies (durable workflows) ---
def get_workflow_service(
    session: DbSessionDep,
    audit: Annotated[AuditService, Depends(get_audit_service)],
    clock: Annotated[Clock, Depends(get_clock)],
    settings: SettingsDep,
) -> WorkflowService:
    """The durable-workflow use cases on the caller's tenant-scoped session.

    The API process never touches the broker (ADR-0003): enqueue writes the run
    AND its outbox event in this session's transaction; the lease-held worker
    dispatcher publishes. ``leases`` is wired for the admin worker-health view.
    """
    return WorkflowService(
        runs=SqlAlchemyWorkflowRunRepository(session),
        outbox=SqlAlchemyOutboxRepository(session),
        audit=audit,
        clock=clock,
        max_attempts=settings.job_max_attempts,
        leases=SqlAlchemyWorkerLeaseStore(session),
    )


WorkflowServiceDep = Annotated[WorkflowService, Depends(get_workflow_service)]


def build_csv_connector(fields: dict[str, str]) -> CsvConnector:
    """A per-request connector bound to the owner's column mapping (blueprint 8.3).

    Routers build it here (the composition layer) rather than inside the service,
    so the application layer depends only on the ``SourceConnector`` PORT.
    """
    return CsvConnector(ColumnMapping(fields=fields))


def get_membership_role(
    ctx: TenantContextDep,
    memberships: Annotated[MembershipRepository, Depends(get_membership_repository)],
) -> Role:
    """The caller's role in the CURRENT tenant — the RBAC input for write guards.

    A resolved session context whose membership row is missing is a broken state,
    not a "read-only user": fail closed with 403 rather than guess a role.
    """
    for membership in memberships.list_for_organization(ctx.organization_id):
        if membership.user_id == ctx.user_id:
            return membership.role
    raise AppError(
        ErrorCode.FORBIDDEN,
        "You do not have permission to perform this action.",
        status_code=403,
        diagnostic=f"no membership row for user {ctx.user_id} in org {ctx.organization_id}",
    )


RoleDep = Annotated[Role, Depends(get_membership_role)]

#: Same dependency as RoleDep, named for its use at WRITE endpoints: the handler
#: passes the resolved role to ``require_write_role`` (FR-003, server-enforced).
WriteRoleDep = RoleDep


def require_write_role(role: Role) -> None:
    """Guard for tenant-mutating endpoints (FR-003: server-enforced permissions)."""
    if role not in WRITE_ROLES:
        raise AppError(
            ErrorCode.FORBIDDEN,
            "Only owners and admins can change the catalogue.",
            status_code=403,
            diagnostic=f"role {role} is not in WRITE_ROLES",
        )


# --- Phase 2 dependencies (authentication) ---
def get_priv_db_manager(request: Request) -> DatabaseSessionManager | None:
    """Narrow provisioning-role manager used only for signup transactions."""
    state = getattr(request.app.state, "priv_db_manager", None)
    return cast("DatabaseSessionManager | None", state)


def get_webhook_db_manager(request: Request) -> DatabaseSessionManager | None:
    """Column-limited lookup manager used before webhook tenant resolution."""
    state = getattr(request.app.state, "webhook_db_manager", None)
    return cast("DatabaseSessionManager | None", state)


def get_webhook_session(
    manager: Annotated[DatabaseSessionManager | None, Depends(get_webhook_db_manager)],
) -> Iterator[Session]:
    if manager is None:
        raise AppError(
            ErrorCode.SERVICE_UNAVAILABLE,
            "Signed webhook intake is not configured.",
            status_code=503,
            diagnostic="webhook_db_manager is None",
        )
    session = manager.session_factory()
    try:
        yield session
    finally:
        session.close()


def get_priv_session(
    manager: Annotated[DatabaseSessionManager | None, Depends(get_priv_db_manager)],
) -> Iterator[Session]:
    """A raw provisioning-role session (no transaction, no tenant GUC).

    The handler opens and commits its own transaction with ``with session.begin():`` —
    register must COMMIT the account before the session row is created, because a
    foreign key cannot see an uncommitted row from another transaction.
    """
    if manager is None:
        raise AppError(
            ErrorCode.SERVICE_UNAVAILABLE,
            "Signup is not available: the provisioning database connection is not configured.",
            status_code=503,
            diagnostic="priv_db_manager is None",
        )
    session = manager.session_factory()
    try:
        yield session
    finally:
        session.close()


def get_plain_session(
    manager: Annotated[DatabaseSessionManager | None, Depends(get_db_manager)],
) -> Iterator[Session]:
    """A RAW application-role session with NO tenant context (global tables only).

    Used by login/logout/switch: ``auth_sessions`` and ``users`` are not tenant-
    scoped, so setting ``app.tenant_id`` would be meaningless here. Per-user /
    per-tenant scoping is applied inside the adapters when a read needs it.
    """
    if manager is None:
        raise AppError(
            ErrorCode.SERVICE_UNAVAILABLE,
            "The database is not configured; the service is not ready.",
            status_code=503,
            diagnostic="db_manager is None",
        )
    session = manager.session_factory()
    try:
        yield session
    finally:
        session.close()


def get_rate_limiter(request: Request) -> FixedWindowRateLimiter:
    return cast(FixedWindowRateLimiter, request.app.state.auth_rate_limiter)


def get_analyst_rate_limiter(request: Request) -> FixedWindowRateLimiter:
    """The §14.2 agent-route limiter (Phase 13), keyed per org+user."""
    return cast(FixedWindowRateLimiter, request.app.state.analyst_rate_limiter)


def build_auth_service(session: Session, settings: Settings, clock: Clock) -> AuthenticationService:
    """Compose the auth use case on ONE plain session (handler-owned transaction)."""
    return AuthenticationService(
        credentials=SqlAlchemyCredentialReader(session),
        sessions=SqlAlchemySessionStore(session),
        memberships=SqlAlchemyMembershipByUserReader(session),
        organizations=SqlAlchemyOrganizationRepository(session),
        users=SqlAlchemyUserAccountReader(session),
        tenant_scope=SqlAlchemyTenantScope(session),
        hasher=Argon2PasswordHasher(),
        tokens=SecretsTokenGenerator(),
        clock=clock,
        session_lifetime=timedelta(hours=settings.session_lifetime_hours),
    )


def build_signup_service(session: Session, clock: Clock) -> SignupService:
    """Compose signup on ONE narrow provisioning-role session (handler-owned transaction)."""
    audit = AuditService(SqlAlchemyAuditWriter(session))
    orgs = SqlAlchemyOrganizationRepository(session)
    provisioning = TenantProvisioningService(
        orgs,
        SqlAlchemyUserRepository(session),
        SqlAlchemyMembershipRepository(session),
        audit,
        clock,
    )
    workspaces = WorkspaceService(
        SqlAlchemyWorkspaceRepository(session), AuditService(SqlAlchemyAuditWriter(session)), clock
    )
    return SignupService(provisioning, workspaces, orgs)


def get_user_repository(session: DbSessionDep) -> UserRepository:
    return SqlAlchemyUserRepository(session)


def get_membership_repository(session: DbSessionDep) -> MembershipRepository:
    return SqlAlchemyMembershipRepository(session)


PrivSessionDep = Annotated[Session, Depends(get_priv_session)]
WebhookSessionDep = Annotated[Session, Depends(get_webhook_session)]
PlainSessionDep = Annotated[Session, Depends(get_plain_session)]
RateLimiterDep = Annotated[FixedWindowRateLimiter, Depends(get_rate_limiter)]
AnalystRateLimiterDep = Annotated[FixedWindowRateLimiter, Depends(get_analyst_rate_limiter)]
UserRepositoryDep = Annotated[UserRepository, Depends(get_user_repository)]
MembershipRepositoryDep = Annotated[MembershipRepository, Depends(get_membership_repository)]
OrganizationRepositoryDep = Annotated[OrganizationRepository, Depends(get_organization_repository)]


# --- Phase 6 dependencies (website connector) ---
def _inspection_policy(settings: SettingsDep) -> WebCollectPolicy:
    """The tight INSPECTION budgets (blueprint 8.2: few pages, small payloads).

    The durable SYNC path (full page budget) is built in the worker executor,
    not here — the API never starts an unbounded crawl.
    """
    _, inspection_policy = policy_from_budgets(
        max_pages=settings.web_max_pages,
        inspect_max_pages=settings.web_inspect_max_pages,
        max_page_bytes=settings.web_max_page_bytes,
        timeout_seconds=settings.web_timeout_seconds,
        per_domain_interval_seconds=settings.web_per_domain_interval_seconds,
        max_redirects=settings.web_max_redirects,
        user_agent=settings.web_user_agent,
    )
    return inspection_policy


def get_web_intake_service(
    session: DbSessionDep,
    audit: Annotated[AuditService, Depends(get_audit_service)],
    clock: Annotated[Clock, Depends(get_clock)],
    settings: SettingsDep,
) -> WebSourceIntakeService:
    """The web-source lifecycle use cases on the caller's tenant-scoped session."""
    return WebSourceIntakeService(
        web_sources=SqlAlchemyWebSourceRepository(session),
        capabilities=SqlAlchemySourceCapabilityRepository(session),
        categories=SqlAlchemyCategoryRepository(session),
        audit=audit,
        clock=clock,
        inspection_policy=_inspection_policy(settings),
    )


WebIntakeServiceDep = Annotated[WebSourceIntakeService, Depends(get_web_intake_service)]


def get_web_inspection_connector(settings: SettingsDep) -> WebsiteConnector:
    """A per-request connector under the tight inspection budgets (8.5).

    The router passes it into ``intake.inspect`` so inspection stays an
    explicitly-injected adapter (same pattern as the worker executor).
    """
    policy = _inspection_policy(settings)
    return WebsiteConnector(PublicHttpFetcher(policy), policy)


WebInspectionConnectorDep = Annotated[WebsiteConnector, Depends(get_web_inspection_connector)]


# --- Phase 7 dependencies (competitor intelligence) ---
def get_competitor_repository(session: DbSessionDep) -> SqlAlchemyCompetitorRepository:
    return SqlAlchemyCompetitorRepository(session)


def get_coverage_repository(session: DbSessionDep) -> SqlAlchemyCoverageRepository:
    return SqlAlchemyCoverageRepository(session)


def get_discovery_request_repository(session: DbSessionDep) -> SqlAlchemyDiscoveryRequestRepository:
    return SqlAlchemyDiscoveryRequestRepository(session)


def get_search_provider(settings: SettingsDep) -> SearchProvider:
    """v8.2: the REAL discovery providers behind the §8.6 port.

    The v8 default was ``UnconfiguredSearchProvider`` — every discovery
    request answered ``DISCOVERY_PROVIDER_UNCONFIGURED`` and the owner saw a
    search that never returned anything. The adapter runs the env-driven
    fallback chain (``duckduckgo,google_news`` by default: free, keyless,
    verified live) and maps results to ``CandidateProposal``s through the same
    port; swapping any source is a settings edit, not a code change.
    """
    return DiscoverySearchProviderAdapter(settings)


def get_competitor_service(
    session: DbSessionDep,
    intake: WebIntakeServiceDep,
    connector: WebInspectionConnectorDep,
    audit: Annotated[AuditService, Depends(get_audit_service)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> CompetitorService:
    """The competitor lifecycle use cases (owner/admin writes)."""
    return CompetitorService(
        competitors=SqlAlchemyCompetitorRepository(session),
        coverage=SqlAlchemyCoverageRepository(session),
        discovery_requests=SqlAlchemyDiscoveryRequestRepository(session),
        categories=SqlAlchemyCategoryRepository(session),
        intake=intake,
        audit=audit,
        clock=clock,
        connector=connector,
    )


CompetitorServiceDep = Annotated[CompetitorService, Depends(get_competitor_service)]


def get_discovery_service(
    session: DbSessionDep,
    competitor_service: CompetitorServiceDep,
    connector: WebInspectionConnectorDep,
    audit: Annotated[AuditService, Depends(get_audit_service)],
    clock: Annotated[Clock, Depends(get_clock)],
    provider: Annotated[SearchProvider, Depends(get_search_provider)],
    settings: SettingsDep,
) -> DiscoveryService:
    """The §8.6 discovery workflow (bounded; candidates stay unmonitored).

    v9.5: the per-request candidate cap comes from Settings
    (MP_DISCOVERY_CANDIDATES_PER_REQUEST, default 12 — the old hard-coded 5
    was the "limited results" complaint).
    """
    return DiscoveryService(
        requests=SqlAlchemyDiscoveryRequestRepository(session),
        competitors=SqlAlchemyCompetitorRepository(session),
        categories=SqlAlchemyCategoryRepository(session),
        competitor_service=competitor_service,
        audit=audit,
        clock=clock,
        provider=provider,
        connector=connector,
        candidates_per_request=settings.discovery_candidates_per_request,
    )


DiscoveryServiceDep = Annotated[DiscoveryService, Depends(get_discovery_service)]


# --- v9.5 dependencies (page-level AI summaries) ---
def get_insights_service(settings: SettingsDep) -> InsightsService:
    """The page-summary writer: LLM when the reasoning capability is ENABLED
    and a key is configured, honest deterministic template otherwise. The
    provider mirrors the analyst's resolution rules (auto + key ->
    openai_compatible); v10.4 adds the master switch — with the analyst's LLM
    capability disabled, page summaries use the deterministic templates too,
    so the whole product tells one consistent story."""
    from marketpulse.infrastructure.llm.providers import (
        OpenAICompatibleProvider,
    )

    provider_name = settings.llm_provider
    key = (settings.llm_api_key or "").strip()
    if provider_name == "auto":
        provider_name = "openai_compatible" if key else "stub"
    if not settings.analyst_llm_enabled or provider_name == "stub" or not key:
        # The StubProvider is the deterministic writer's no-op LLM marker:
        # the service treats a stub provider as "no LLM" and uses templates.
        return InsightsService(
            provider=None,
            model_name="deterministic-template",
            max_chars=settings.insights_summary_max_chars,
        )
    return InsightsService(
        provider=OpenAICompatibleProvider(
            api_key=key,
            model=(
                settings.llm_model
                if settings.llm_model != "deterministic-stub"
                else "openai/gpt-oss-120b"
            ),
            base_url=settings.llm_base_url or "https://api.groq.com/openai/v1",
        ),
        model_name=settings.llm_model,
        max_chars=settings.insights_summary_max_chars,
    )


InsightsServiceDep = Annotated[InsightsService, Depends(get_insights_service)]


# --- Phase 8 dependencies (matching + price intelligence) ---
def get_match_repository(session: DbSessionDep) -> SqlAlchemyMatchRepository:
    return SqlAlchemyMatchRepository(session)


def get_match_candidate_reader(session: DbSessionDep) -> SqlAlchemyMatchCandidateReader:
    return SqlAlchemyMatchCandidateReader(session)


def get_match_service(
    session: DbSessionDep,
    audit: Annotated[AuditService, Depends(get_audit_service)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> MatchService:
    """The 10.1 pipeline: propose / review queue / human decisions."""
    return MatchService(
        matches=SqlAlchemyMatchRepository(session),
        reader=SqlAlchemyMatchCandidateReader(session),
        audit=audit,
        clock=clock,
    )


MatchServiceDep = Annotated[MatchService, Depends(get_match_service)]


def get_price_intelligence_service(
    session: DbSessionDep,
    match_service: MatchServiceDep,
) -> PriceIntelligenceService:
    """Currency-safe reads over the append-only history (10.2/9.3)."""
    return PriceIntelligenceService(
        products=SqlAlchemyProductRepository(session),
        sources=SqlAlchemySourceRepository(session),
        categories=SqlAlchemyCategoryRepository(session),
        matches=SqlAlchemyMatchRepository(session),
        reader=SqlAlchemyMatchCandidateReader(session),
    )


PriceIntelligenceServiceDep = Annotated[
    PriceIntelligenceService, Depends(get_price_intelligence_service)
]


# --- Phase 9 dependencies (alerts + notification center) ---
def get_alert_service(
    session: DbSessionDep,
    clock: Annotated[Clock, Depends(get_clock)],
) -> AlertService:
    """The §12.1 pipeline: evaluate → dedupe/cooldown → persist → gate."""
    return AlertService(
        alerts=SqlAlchemyAlertRepository(session),
        rules=SqlAlchemyAlertRuleRepository(session),
        deliveries=SqlAlchemyDeliveryRepository(session),
        prefs=SqlAlchemyPreferenceRepository(session),
        clock=clock,
    )


AlertServiceDep = Annotated[AlertService, Depends(get_alert_service)]


def get_delivery_service(
    session: DbSessionDep,
    clock: Annotated[Clock, Depends(get_clock)],
) -> DeliveryService:
    """The §12.5 send path: provider attempt + FR-084 records."""
    return DeliveryService(
        alerts=SqlAlchemyAlertRepository(session),
        deliveries=SqlAlchemyDeliveryRepository(session),
        prefs=SqlAlchemyPreferenceRepository(session),
        recipients=SqlAlchemyRecipientReader(session),
        email=None,  # ADR-012: the unconfigured adapter refuses honestly
        clock=clock,
    )


DeliveryServiceDep = Annotated[DeliveryService, Depends(get_delivery_service)]


# --- Phase 10 dependencies (global trends + customer voice) ---
def get_trends_service(
    session: DbSessionDep,
    clock: Annotated[Clock, Depends(get_clock)],
    audit: Annotated[AuditService, Depends(get_audit_service)],
) -> TrendsService:
    """§10.4 ingestion + reads: validated, idempotent, methodology attached."""
    return TrendsService(
        trends=SqlAlchemyTrendRepository(session),
        audit=audit,
        clock=clock,
    )


TrendsServiceDep = Annotated[TrendsService, Depends(get_trends_service)]


def get_feedback_service(
    session: DbSessionDep,
    clock: Annotated[Clock, Depends(get_clock)],
    audit: Annotated[AuditService, Depends(get_audit_service)],
) -> FeedbackService:
    """§10.3 pipeline: sanitized ingestion + deterministic theme extraction."""
    return FeedbackService(
        items=SqlAlchemyFeedbackItemRepository(session),
        themes=SqlAlchemyFeedbackThemeRepository(session),
        audit=audit,
        clock=clock,
    )


FeedbackServiceDep = Annotated[FeedbackService, Depends(get_feedback_service)]


# --- Phase 11 dependency (opportunity engine) ---
def get_opportunity_service(
    session: DbSessionDep,
    clock: Annotated[Clock, Depends(get_clock)],
    audit: Annotated[AuditService, Depends(get_audit_service)],
) -> OpportunityService:
    """§10.5 engine: deterministic scoring over REAL inputs, owner-reviewed."""
    return OpportunityService(
        opportunities=SqlAlchemyOpportunityRepository(session),
        settings=SqlAlchemyOpportunitySettingsRepository(session),
        inputs=SqlAlchemyOpportunityInputsProvider(session),
        audit=audit,
        clock=clock,
    )


OpportunityServiceDep = Annotated[OpportunityService, Depends(get_opportunity_service)]


# --- Phase 12 dependencies (AI analyst + Tool Gateway) ---
def get_report_service(
    session: DbSessionDep,
    audit: Annotated[AuditService, Depends(get_audit_service)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> ReportService:
    """The Phase 13 report use cases (§14 Reports + §11.3's create_report_draft)."""
    return ReportService(
        reports=SqlAlchemyReportRepository(session),
        inputs=SqlAlchemyReportInputsProvider(session),
        audit=audit,
        clock=clock,
    )


ReportServiceDep = Annotated[ReportService, Depends(get_report_service)]


#: v10.3: the analyst's model fallback chain (same provider, same key). The
#: v10.4: the analyst's model fallback chain (same provider, same key), rebuilt
#: from the provider's own 2026 deprecations. Groq shut down llama-3.1-8b-instant
#: and llama-3.3-70b-versatile on 2026-08-16 and moved them behind Enterprise
#: access — the previous chain's IDs decommissioned, so every fallback died on
#: the wire. The free/Developer tier now ships openai/gpt-oss-120b (quality),
#: openai/gpt-oss-20b (fast reasoning) and qwen/qwen3.8-27b; the chain falls
#: back through the survivors. NOTE: the whole LLM capability is OFF by default
#: (MP_ANALYST_LLM_ENABLED) — this chain only matters when an operator re-enables
#: it with a funded provider.
_ANALYST_FALLBACK_MODELS = ("openai/gpt-oss-20b", "qwen/qwen3.8-27b")


def _resolve_analyst_agent(
    gateway: ToolGateway,
    *,
    provider_name: str,
    model_name: str,
    api_key: str | None,
    base_url: str | None,
    llm_enabled: bool = True,
) -> tuple[AnalystAgent, str, str]:
    """The provider→agent decision, extracted for direct unit testing (v8.1).

    Rules, in order:
    0. v10.4: the master switch. ``llm_enabled=False`` (the shipped default via
       MP_ANALYST_LLM_ENABLED) means the deterministic analyst serves EVERY
       turn — instant, cited, zero provider dependency. The live 2026 probes
       showed free-tier providers failing whole classes of reasoning turns;
       a professional product must not lean on a provider it cannot rely on.
    1. ``auto`` (the shipped provider default): a non-blank key activates the
       OpenAI-compatible LLM path with the shipped Groq default model; no
       key means "not configured" and the deterministic agent serves.
    2. ``stub`` is an EXPLICIT opt-out: the deterministic agent serves even
       when a key is set, labeled honestly.
    3. A named provider without a usable key is "not configured": the
       deterministic agent serves and the label SAYS so — a blank key must
       never ship as an active provider (the v8 template bug).
    4. Any other provider runs the PydanticAI path when the library is
       importable; otherwise the deterministic fallback keeps the service alive.
    Returns (agent, honest provider label, model name).
    """
    if not llm_enabled:
        return (
            DeterministicAnalyst(gateway),
            "deterministic (LLM reasoning disabled by configuration)",
            "deterministic-stub",
        )
    key_configured = bool((api_key or "").strip())
    effective_provider = provider_name
    effective_model = model_name
    if provider_name == "auto":
        if not key_configured:
            return (
                DeterministicAnalyst(gateway),
                "auto (no API key set - deterministic fallback)",
                "deterministic-stub",
            )
        effective_provider = "openai_compatible"
        effective_model = (
            model_name if model_name not in ("", "deterministic-stub") else "openai/gpt-oss-120b"
        )
    if effective_provider != "stub" and not key_configured:
        return (
            DeterministicAnalyst(gateway),
            f"{provider_name} (no API key set - deterministic fallback)",
            "deterministic-stub",
        )
    if effective_provider == "stub":
        return (
            DeterministicAnalyst(gateway),
            provider_name,
            model_name or "deterministic-stub",
        )
    if _pydantic_ai_available():
        # v9.7.6: the owner's directive — the analyst carries BOTH capabilities
        # per task, "not only deterministic": lookups are served by the
        # deterministic router (fast, zero tokens), reasoning goes to the LLM,
        # and an LLM provider failure falls back to the deterministic answer
        # instead of ending the turn with nothing.
        return (
            HybridAnalyst(
                DeterministicAnalyst(gateway),
                PydanticAIAnalyst(
                    gateway,
                    provider_name=effective_provider,
                    model_name=effective_model,
                    api_key=api_key,
                    base_url=base_url,
                    # v10.3: same-provider model fallback chain (the owner's
                    # "no more guessing" directive). The live failure taxonomy
                    # is model-shaped (gpt-oss reasoning-channel overflow,
                    # structured-output rejections) while other models on the
                    # SAME key and wire succeed — so a failed model routes to
                    # the next one instead of killing the turn.
                    fallback_models=tuple(
                        name for name in _ANALYST_FALLBACK_MODELS if name != effective_model
                    ),
                ),
            ),
            effective_provider,
            effective_model,
        )
    return (
        DeterministicAnalyst(gateway),
        f"{effective_provider} (PydanticAI unavailable - deterministic fallback)",
        effective_model or "deterministic-stub",
    )


def get_analyst_service(
    session: DbSessionDep,
    clock: Annotated[Clock, Depends(get_clock)],
    audit: Annotated[AuditService, Depends(get_audit_service)],
    settings: SettingsDep,
    report_service: ReportServiceDep,
) -> AnalystService:
    """The §11.2 pipeline: gateway-guarded tools, deterministic default agent.

    The configured provider (stub by default) only matters for the LLM path;
    the deterministic agent needs no key and keeps the exit-gate guarantees.
    The Phase 13 tool catalogue shares the caller's ReportService so the §11.3
    write tool runs the same validated path as POST /reports. The optional
    daily quota (§11.4 check 7) is config-gated and OFF by default.
    """
    catalog = SqlAlchemyAnalystToolCatalog(session, reports=report_service, settings=settings)
    gateway = ToolGateway(catalog=catalog, audit=audit)
    agent, provider_name, model_name = _resolve_analyst_agent(
        gateway,
        provider_name=settings.llm_provider,
        model_name=settings.llm_model,
        api_key=settings.llm_api_key,
        base_url=settings.llm_base_url,
        # v10.4: the master switch — the deterministic analyst is the shipped
        # default; MP_ANALYST_LLM_ENABLED=true re-enables the LLM capability.
        llm_enabled=settings.analyst_llm_enabled,
    )
    return AnalystService(
        agent=agent,
        conversations=SqlAlchemyConversationRepository(session),
        runs=SqlAlchemyAgentRunRepository(session),
        memories=SqlAlchemyWorkspaceMemoryRepository(session),
        audit=audit,
        clock=clock,
        provider_name=provider_name,
        model_name=model_name or "deterministic-stub",
        daily_run_quota=settings.analyst_daily_run_quota,
        # v10.3: the deterministic rescue capability — an LLM answer that
        # cannot pass the grounding check no longer ends the turn as the old
        # NOT_GROUNDED wall when the deterministic router can answer instead.
        rescue_agent=DeterministicAnalyst(gateway),
    )


AnalystServiceDep = Annotated[AnalystService, Depends(get_analyst_service)]


# --- Phase 13 dependencies (reports + monitoring center) ---
def get_ops_service(
    session: DbSessionDep,
    clock: Annotated[Clock, Depends(get_clock)],
) -> OpsService:
    """The §13.9 monitoring center's read models (never mutates what it watches)."""
    return OpsService(
        ops=SqlAlchemyOpsReader(session),
        usage=SqlAlchemyUsageReader(session),
        clock=clock,
        health=SqlAlchemyHealthReader(session),
    )


OpsServiceDep = Annotated[OpsService, Depends(get_ops_service)]
