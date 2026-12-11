"""Step executors: the worker-side registry from step NAME to code (Phase 5+6).

The DOMAIN holds the step PLANS (names per run kind, ``domain.workflows``);
this module holds the CODE. Keeping executors framework-free (no dramatiq here)
means the whole run-processing runtime is unit-testable without a broker.

Phase 5 shipped the machinery plus three demonstration kinds the exit gate
needs: ``system.ping`` proves enqueue -> dispatch -> process end to end;
``system.fail`` proves permanent failures are NOT retried and land inspectable;
``system.fail_transient`` proves transient failures retry with backoff until
max_attempts and then fail with ``WORKFLOW_RETRY_EXHAUSTED``.

Phase 6 adds the first real collection kind: ``web_collect`` executes one
bounded website collection through :class:`WebCollectionService` — fetch
(SSRF-checked, robots-aware, rate-limited), normalize, persist through the
CENTRAL import path, evidence, collection-run report, source health.

I/O-capable executors receive an :class:`ExecutorEnv` built ONCE by
``worker.app`` (session factory, settings, evidence storage); it threads
through the runtime into :class:`StepContext`. No hidden module globals: a
missing env where one is required is a PERMANENT configuration error.
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import event
from sqlalchemy.orm import Session, sessionmaker

from marketpulse.application.ports.evidence import EvidenceStorage
from marketpulse.application.ports.web_collection import policy_from_budgets
from marketpulse.application.services.alerts import DeliveryService
from marketpulse.application.services.audit import AuditService
from marketpulse.application.services.fixtures import FixtureImportService
from marketpulse.application.services.web_collection import (
    WEB_CATEGORY_MISSING,
    WebCollectionService,
)
from marketpulse.config import Settings
from marketpulse.core.clock import SystemClock
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.entities import WorkflowRun
from marketpulse.domain.workflows import (
    PermanentWorkflowError,
    RunKind,
    TransientWorkflowError,
    step_plan_for,
)
from marketpulse.infrastructure.connectors.domain_rate_limiter import DomainRateLimiter
from marketpulse.infrastructure.connectors.http_fetcher import PublicHttpFetcher
from marketpulse.infrastructure.connectors.web_connector import WebsiteConnector
from marketpulse.infrastructure.db.audit import SqlAlchemyAuditWriter
from marketpulse.infrastructure.db.catalogue_repositories import (
    SqlAlchemyCategoryRepository,
    SqlAlchemyProductRepository,
    SqlAlchemySourceRepository,
)
from marketpulse.infrastructure.db.import_repositories import (
    SqlAlchemyCollectionRunRepository,
    SqlAlchemyEvidenceRepository,
)
from marketpulse.infrastructure.db.session import set_tenant_context
from marketpulse.infrastructure.db.web_repositories import SqlAlchemyWebSourceRepository
from marketpulse.infrastructure.storage.local_evidence import LocalEvidenceStorage

_logger = logging.getLogger("marketpulse.worker")


@dataclass(frozen=True, slots=True)
class StepContext:
    """What a step executor may look at: the durable run row (payload included)
    plus the executor environment when the worker supplied one."""

    run: WorkflowRun
    env: ExecutorEnv | None = None


#: A step returns its (small, JSON) result or raises Permanent/TransientWorkflowError.
Executor = Callable[[StepContext], dict[str, Any]]


@dataclass(frozen=True, slots=True)
class ExecutorEnv:
    """What I/O-capable executors need, built ONCE by worker.app.

    ``session_factory``/``settings`` come from the worker process; ``storage``
    defaults to the local evidence directory from settings (deployment swaps
    the adapter, not the port).
    """

    session_factory: sessionmaker[Session] | None = None
    settings: Settings | None = None
    storage: EvidenceStorage | None = None

    def build_delivery_service(self, session: Session) -> DeliveryService:
        """The Phase 9 send path on ONE session (FR-084 attempt records)."""
        if self.session_factory is None:
            raise PermanentWorkflowError(
                "email_deliver requires an executor env (session factory); "
                "the worker was built without one.",
                error_code="WORKFLOW_STEP_FAILED",
            )
        from marketpulse.application.services.alerts import DeliveryService
        from marketpulse.infrastructure.db.alert_repositories import (
            SqlAlchemyAlertRepository,
            SqlAlchemyDeliveryRepository,
            SqlAlchemyPreferenceRepository,
            SqlAlchemyRecipientReader,
        )

        return DeliveryService(
            alerts=SqlAlchemyAlertRepository(session),
            deliveries=SqlAlchemyDeliveryRepository(session),
            prefs=SqlAlchemyPreferenceRepository(session),
            recipients=SqlAlchemyRecipientReader(session),
            email=None,  # ADR-012: the unconfigured adapter refuses honestly
            clock=SystemClock(),
        )

    def build_web_collection_service(
        self, session: Session, *, organization_id: uuid.UUID
    ) -> WebCollectionService:
        """The Phase 6 collection engine on ONE session, phase-scoped txs.

        Every tx re-sets the tenant GUC (see :func:`_org_session_tx`) — the
        worker runs under the app role (NOBYPASSRLS), so the GUC is required
        for every single statement.
        """
        settings = self.settings
        if self.session_factory is None or settings is None:
            raise PermanentWorkflowError(
                "web_collect requires an executor env (session factory + settings); "
                "the worker was built without one.",
                error_code="WORKFLOW_STEP_FAILED",
            )
        collection_policy, _ = policy_from_budgets(
            max_pages=settings.web_max_pages,
            inspect_max_pages=settings.web_inspect_max_pages,
            max_page_bytes=settings.web_max_page_bytes,
            timeout_seconds=settings.web_timeout_seconds,
            per_domain_interval_seconds=settings.web_per_domain_interval_seconds,
            max_redirects=settings.web_max_redirects,
            user_agent=settings.web_user_agent,
        )
        storage = self.storage or LocalEvidenceStorage(Path(settings.evidence_dir))
        fetcher = PublicHttpFetcher(collection_policy)
        limiter = DomainRateLimiter(
            interval_seconds=collection_policy.per_domain_interval_seconds,
            monotonic=time.monotonic,
            sleep=_sleep,
        )
        connector = WebsiteConnector(fetcher, collection_policy, pace=limiter.wait_turn)
        categories = SqlAlchemyCategoryRepository(session)
        return WebCollectionService(
            web_sources=SqlAlchemyWebSourceRepository(session),
            categories=categories,
            runs=SqlAlchemyCollectionRunRepository(session),
            evidence=SqlAlchemyEvidenceRepository(session),
            storage=storage,
            fixtures=FixtureImportService(
                categories=SqlAlchemyCategoryRepository(session),
                sources=SqlAlchemySourceRepository(session),
                products=SqlAlchemyProductRepository(session),
            ),
            audit=AuditService(SqlAlchemyAuditWriter(session)),
            clock=SystemClock(),
            policy=collection_policy,
            connector=connector,
            transaction_factory=_org_session_tx(session, organization_id),
        )

    def build_api_reconciliation_service(
        self, session: Session, *, organization_id: uuid.UUID
    ) -> Any:  # noqa: ANN401
        """The Phase 14 authorized-API engine on ONE session, phase-scoped txs
        that each re-set the tenant GUC (see :func:`_org_session_tx`)."""
        settings = self.settings
        if self.session_factory is None or settings is None:
            raise PermanentWorkflowError(
                "api steps require an executor env (session factory + settings); "
                "the worker was built without one.",
                error_code="WORKFLOW_STEP_FAILED",
            )
        from marketpulse.application.services.api_collection import ApiReconciliationService
        from marketpulse.core.crypto import CredentialCrypto
        from marketpulse.infrastructure.connectors.woocommerce_client import WooCommerceClient
        from marketpulse.infrastructure.db.webhook_repositories import (
            SqlAlchemySourceCredentialRepository,
        )

        key = settings.credentials_key.get_secret_value() if settings.credentials_key else None
        storage = self.storage or LocalEvidenceStorage(Path(settings.evidence_dir))
        credentials = SqlAlchemySourceCredentialRepository(session)
        return ApiReconciliationService(
            web_sources=SqlAlchemyWebSourceRepository(session),
            categories=SqlAlchemyCategoryRepository(session),
            runs=SqlAlchemyCollectionRunRepository(session),
            evidence=SqlAlchemyEvidenceRepository(session),
            storage=storage,
            fixtures=FixtureImportService(
                categories=SqlAlchemyCategoryRepository(session),
                sources=SqlAlchemySourceRepository(session),
                products=SqlAlchemyProductRepository(session),
            ),
            audit=AuditService(SqlAlchemyAuditWriter(session)),
            clock=SystemClock(),
            client=WooCommerceClient(timeout_seconds=settings.web_timeout_seconds),
            crypto=CredentialCrypto(key),
            encrypted_payload_for=lambda ctx, source_id: (
                credential.encrypted_payload
                if (credential := credentials.get_by_source(source_id, ctx.organization_id))
                is not None
                else None
            ),
            transaction_factory=_org_session_tx(session, organization_id),
        )


def _sleep(seconds: float) -> None:
    """time.sleep under the SleepFn protocol shape (float -> None)."""
    time.sleep(seconds)


def _attach_tenant_guc(session: Session, organization_id: uuid.UUID) -> None:
    """Ensure EVERY transaction on this worker session carries the tenant GUC.

    Worker sessions run under the app role (NOBYPASSRLS). ``SET LOCAL`` dies
    with each commit and implicit single-statement reads autobegin their own
    transactions, so the GUC is re-applied on every ``after_begin`` — a
    connection-level, parameterized, idempotent statement (no session
    recursion; the runtime applies the same rule for its own short txs).
    """
    org = str(organization_id)

    def _set_guc(dbapi_session: Session, transaction: Any, connection: Any) -> None:
        connection.exec_driver_sql(
            "SELECT set_config('app.tenant_id', %s, true)",
            (org,),
        )

    event.listen(session, "after_begin", _set_guc)


def _org_session_tx(
    session: Session, organization_id: uuid.UUID
) -> Callable[[], AbstractContextManager[None]]:
    """A transaction factory that re-sets the tenant GUC INSIDE every tx.

    ``set_config(..., true)`` is transaction-local: it dies with each commit,
    so a MULTI-transaction executor must re-apply it per tx — the same rule
    the runtime follows for its own short txs. Without this, every executor
    statement after the first commit runs with no tenant GUC and RLS (the
    app role is NOBYPASSRLS) hides all tenant rows.
    """

    @contextmanager
    def _tx() -> Iterator[None]:
        # The listener re-applies the GUC on every begin (explicit or the
        # implicit autobegin a first read triggers); commit/rollback cleanly
        # either way so multi-statement writes stay atomic.
        if not session.in_transaction():
            session.begin()
        try:
            set_tenant_context(session, TenantContext(organization_id=organization_id))
            yield
            session.commit()
        except Exception:
            session.rollback()
            raise

    return _tx


def _echo(context: StepContext) -> dict[str, Any]:
    """system.ping's step: prove the machinery by echoing what it was given."""
    return {
        "echoed_payload": context.run.payload,
        "executed_at": datetime.now(UTC).isoformat(),
    }


def _explode(context: StepContext) -> dict[str, Any]:
    """The deliberate failure steps — one permanent flavor, one transient.

    The failure text is stable so integration tests can assert on it, and it
    says explicitly that the failure is intentional (an operator who sees it in
    /admin/failed-jobs is looking at proof, not a bug).
    """
    if context.run.run_kind == RunKind.SYSTEM_FAIL.value:
        raise PermanentWorkflowError(
            "deliberate permanent failure (system.fail): the step refuses to run "
            "so the failure path can be inspected — no retry is spent",
            error_code="WORKFLOW_STEP_FAILED",
        )
    raise TransientWorkflowError(
        "deliberate transient failure (system.fail_transient): simulates a "
        "network/provider hiccup; retried with backoff until max_attempts",
        error_code="WORKFLOW_RETRY_EXHAUSTED",
    )


def _web_collect(context: StepContext) -> dict[str, Any]:
    """One bounded website collection (Phase 6, blueprint 8.5 + 9.2)."""
    payload = context.run.payload or {}
    raw_source = payload.get("source_id")
    category_slug = str(payload.get("category_slug") or "")
    if not raw_source or not category_slug:
        raise PermanentWorkflowError(
            "web_collect payload needs source_id and category_slug.",
            error_code=WEB_CATEGORY_MISSING,
        )
    try:
        source_id = uuid.UUID(str(raw_source))
    except ValueError as exc:
        raise PermanentWorkflowError(
            "web_collect payload source_id is not a UUID.",
            error_code=WEB_CATEGORY_MISSING,
        ) from exc
    if context.env is None:
        raise PermanentWorkflowError(
            "web_collect requires an executor env; the worker was built without one.",
            error_code="WORKFLOW_STEP_FAILED",
        )
    session = context.env.session_factory
    if session is None:
        raise PermanentWorkflowError(
            "web_collect requires a session factory in the executor env.",
            error_code="WORKFLOW_STEP_FAILED",
        )
    db = session()
    _attach_tenant_guc(db, context.run.organization_id)
    try:
        service = context.env.build_web_collection_service(
            db, organization_id=context.run.organization_id
        )
        try:
            result = service.collect(
                TenantContext(organization_id=context.run.organization_id),
                source_id=source_id,
                category_slug=category_slug,
            )
        except Exception:
            # Phase 9 (exit gate): a failed collection produces a HEALTH alert,
            # never a fake market change. Alerting must not mask the original
            # error: a failure here is recorded and the collection error
            # re-raises for the Phase 5 retry machinery.
            _fire_health_alert(context, session, source_id)
            raise
    finally:
        db.close()
    # Phase 8: propose matches for the freshly collected listings. Matching is
    # deterministic, in-memory + DB only, and MUST NOT fail the collection:
    # a failure is recorded honestly in the step output and re-runnable via
    # the API (propose on demand).
    matching_outcome: dict[str, Any] = {"matches_proposed": None, "matches_error": None}
    if result.records_accepted > 0:
        match_db = session()
        try:
            from marketpulse.application.services.matching import MatchService
            from marketpulse.infrastructure.db.audit import SqlAlchemyAuditWriter
            from marketpulse.infrastructure.db.matching_repositories import (
                SqlAlchemyMatchCandidateReader,
                SqlAlchemyMatchRepository,
            )

            matches = MatchService(
                matches=SqlAlchemyMatchRepository(match_db),
                reader=SqlAlchemyMatchCandidateReader(match_db),
                audit=AuditService(SqlAlchemyAuditWriter(match_db)),
                clock=SystemClock(),
            )
            with match_db.begin():
                set_tenant_context(
                    match_db, TenantContext(organization_id=context.run.organization_id)
                )
                outcome = matches.propose_for_source(
                    TenantContext(organization_id=context.run.organization_id),
                    source_id,
                )
            matching_outcome["matches_proposed"] = outcome["proposed"]
            matching_outcome["matches_auto_confirmed"] = outcome["auto_confirmed"]
            matching_outcome["matches_pending"] = outcome["pending"]
        except Exception as exc:  # noqa: BLE001 - matching never fails collection
            matching_outcome["matches_error"] = f"{exc.__class__.__name__}"
    return {
        "collection_run_id": str(result.run_id),
        "pages_fetched": result.pages_fetched,
        "records_seen": result.records_seen,
        "records_accepted": result.records_accepted,
        "records_rejected": result.records_rejected,
        "evidence_count": len(result.evidence_ids),
        **matching_outcome,
    }


def _fire_health_alert(
    context: StepContext,
    session_factory: Any,
    source_id: uuid.UUID,
    *,
    error_code: str = "WEB_COLLECTION_FAILED",
) -> None:
    """Record one source-health alert for a failed collection (best effort)."""
    db = session_factory()
    _attach_tenant_guc(db, context.run.organization_id)
    try:
        from marketpulse.application.services.alerts import AlertService
        from marketpulse.infrastructure.db.alert_repositories import (
            SqlAlchemyAlertRepository,
            SqlAlchemyAlertRuleRepository,
            SqlAlchemyDeliveryRepository,
            SqlAlchemyPreferenceRepository,
        )

        alerts = AlertService(
            alerts=SqlAlchemyAlertRepository(db),
            rules=SqlAlchemyAlertRuleRepository(db),
            deliveries=SqlAlchemyDeliveryRepository(db),
            prefs=SqlAlchemyPreferenceRepository(db),
            clock=SystemClock(),
        )
        from marketpulse.infrastructure.db.web_repositories import (
            SqlAlchemyWebSourceRepository,
        )

        # The Phase-3 domain Source entity carries only identity fields; the
        # web-lifecycle snapshot (with source_url) lives behind the web
        # repository. Use it so the alert evidence keeps the real source URL.
        snapshot = SqlAlchemyWebSourceRepository(db).get_snapshot(
            source_id, context.run.organization_id
        )
        ctx = TenantContext(organization_id=context.run.organization_id)
        with db.begin():
            set_tenant_context(db, ctx)
            alerts.evaluate_source_failure(
                ctx,
                source_id=source_id,
                source_name=snapshot.name if snapshot is not None else str(source_id),
                source_url=snapshot.source_url if snapshot is not None else None,
                run_id=context.run.id,
                error_code=error_code,
            )
    except Exception:  # noqa: BLE001 - alerting never masks the collection error
        _logger.debug(
            "source-health alert could not be recorded for run %s",
            context.run.id,
            exc_info=True,
        )
    finally:
        db.close()


# --- Phase 14: authorized-API steps (§8.8 + §9.2) ------------------------------

_MAX_PRODUCTS_ALERTED = 5


def _api_payload(context: StepContext) -> tuple[uuid.UUID, str | None]:
    """source_id (+ optional category override) from the run payload."""
    payload = context.run.payload or {}
    raw_source = payload.get("source_id")
    if not raw_source:
        raise PermanentWorkflowError(
            "api payload needs source_id.",
            error_code="API_SOURCE_MISSING",
        )
    try:
        source_id = uuid.UUID(str(raw_source))
    except ValueError as exc:
        raise PermanentWorkflowError(
            "api payload source_id is not a UUID.",
            error_code="API_SOURCE_MISSING",
        ) from exc
    return source_id, (str(payload["category_slug"]) if payload.get("category_slug") else None)


def _open_api_service(context: StepContext) -> tuple[Any, Any]:
    if context.env is None:
        raise PermanentWorkflowError(
            "api steps require an executor env; the worker was built without one.",
            error_code="WORKFLOW_STEP_FAILED",
        )
    session = context.env.session_factory
    if session is None:
        raise PermanentWorkflowError(
            "api steps require a session factory in the executor env.",
            error_code="WORKFLOW_STEP_FAILED",
        )
    db = session()
    _attach_tenant_guc(db, context.run.organization_id)
    return (
        context.env.build_api_reconciliation_service(
            db, organization_id=context.run.organization_id
        ),
        db,
    )


def _propose_matches(
    context: StepContext, session_factory: Any, source_id: uuid.UUID
) -> dict[str, Any]:
    """Phase 8 matching for the freshly landed listings (never fails the run)."""
    outcome: dict[str, Any] = {"matches_proposed": None, "matches_error": None}
    db = session_factory()
    _attach_tenant_guc(db, context.run.organization_id)
    try:
        from marketpulse.application.services.matching import MatchService
        from marketpulse.infrastructure.db.audit import SqlAlchemyAuditWriter
        from marketpulse.infrastructure.db.matching_repositories import (
            SqlAlchemyMatchCandidateReader,
            SqlAlchemyMatchRepository,
        )

        matches = MatchService(
            matches=SqlAlchemyMatchRepository(db),
            reader=SqlAlchemyMatchCandidateReader(db),
            audit=AuditService(SqlAlchemyAuditWriter(db)),
            clock=SystemClock(),
        )
        with db.begin():
            set_tenant_context(db, TenantContext(organization_id=context.run.organization_id))
            proposed = matches.propose_for_source(
                TenantContext(organization_id=context.run.organization_id),
                source_id,
            )
        outcome["matches_proposed"] = proposed["proposed"]
        outcome["matches_auto_confirmed"] = proposed["auto_confirmed"]
        outcome["matches_pending"] = proposed["pending"]
    except Exception as exc:  # noqa: BLE001 - matching never fails the collection
        outcome["matches_error"] = f"{exc.__class__.__name__}"
    finally:
        db.close()
    return outcome


def _evaluate_customer_changes(
    context: StepContext, session_factory: Any, result: Any
) -> dict[str, Any]:
    """§12.2 "Customer source data changed": one alert per price fact.

    The evaluation uses the SAME deterministic projection the history endpoint
    shows; the dedupe key is the after-observation id, so retries and
    redeliveries can never multiply alerts. Runs for each accepted product
    (bounded); a failure here never fails the collection.
    """
    outcome: dict[str, Any] = {
        "alerts_created": None,
        "alerts_changes_seen": None,
        "alerts_error": None,
    }
    if not result.product_ids:
        return outcome
    if not result.currency:
        outcome["alerts_error"] = (
            "the store did not state a currency; changes were recorded without evaluation"
        )
        return outcome
    db = session_factory()
    _attach_tenant_guc(db, context.run.organization_id)
    try:
        from marketpulse.application.services.alerts import AlertService
        from marketpulse.application.services.price_intelligence import PriceIntelligenceService
        from marketpulse.infrastructure.db.alert_repositories import (
            SqlAlchemyAlertRepository,
            SqlAlchemyAlertRuleRepository,
            SqlAlchemyDeliveryRepository,
            SqlAlchemyPreferenceRepository,
        )
        from marketpulse.infrastructure.db.catalogue_repositories import (
            SqlAlchemyCategoryRepository,
            SqlAlchemyProductRepository,
            SqlAlchemySourceRepository,
        )
        from marketpulse.infrastructure.db.matching_repositories import (
            SqlAlchemyMatchCandidateReader,
            SqlAlchemyMatchRepository,
        )

        alerts = AlertService(
            alerts=SqlAlchemyAlertRepository(db),
            rules=SqlAlchemyAlertRuleRepository(db),
            deliveries=SqlAlchemyDeliveryRepository(db),
            prefs=SqlAlchemyPreferenceRepository(db),
            clock=SystemClock(),
        )
        price_service = PriceIntelligenceService(
            products=SqlAlchemyProductRepository(db),
            sources=SqlAlchemySourceRepository(db),
            categories=SqlAlchemyCategoryRepository(db),
            matches=SqlAlchemyMatchRepository(db),
            reader=SqlAlchemyMatchCandidateReader(db),
        )
        ctx = TenantContext(organization_id=context.run.organization_id)
        created = 0
        changes_seen = 0
        with db.begin():
            set_tenant_context(db, TenantContext(organization_id=context.run.organization_id))
            for product_id in result.product_ids[:_MAX_PRODUCTS_ALERTED]:
                row = alerts.evaluate_customer_source_changes_for_product(
                    ctx, product_id, price_service, currency=result.currency
                )
                created += int(row["created"])
                changes_seen += int(row["changes_seen"])
        outcome["alerts_created"] = created
        outcome["alerts_changes_seen"] = changes_seen
    except Exception as exc:  # noqa: BLE001 - alerting never fails the collection
        outcome["alerts_error"] = f"{exc.__class__.__name__}"
    finally:
        db.close()
    return outcome


def _api_reconcile(context: StepContext) -> dict[str, Any]:
    """One webhook-named product, re-fetched through the authorized API."""
    payload = context.run.payload or {}
    product_ref = payload.get("product_ref")
    if not product_ref:
        raise PermanentWorkflowError(
            "api_reconcile payload needs product_ref.",
            error_code="API_SOURCE_MISSING",
        )
    source_id, _ = _api_payload(context)
    service, db = _open_api_service(context)
    session_factory = context.env.session_factory if context.env else None
    try:
        try:
            result = service.reconcile(
                TenantContext(organization_id=context.run.organization_id),
                source_id=source_id,
                product_ref=str(product_ref),
            )
        except Exception:
            _fire_health_alert(
                context, session_factory, source_id, error_code="API_RECONCILE_FAILED"
            )
            raise
    finally:
        db.close()
    matching = (
        _propose_matches(context, session_factory, source_id) if result.records_accepted else {}
    )
    alerts_outcome = _evaluate_customer_changes(context, session_factory, result)
    return {
        "collection_run_id": str(result.run_id),
        "records_seen": result.records_seen,
        "records_accepted": result.records_accepted,
        "records_rejected": result.records_rejected,
        "evidence_count": len(result.evidence_ids),
        "is_demo_data": result.is_demo_data,
        "product_ref": str(product_ref),
        **matching,
        **alerts_outcome,
    }


def _api_sync(context: StepContext) -> dict[str, Any]:
    """The initial import / manual full-catalogue fetch (bounded)."""
    source_id, category_override = _api_payload(context)
    service, db = _open_api_service(context)
    session_factory = context.env.session_factory if context.env else None
    try:
        try:
            result = service.sync_catalogue(
                TenantContext(organization_id=context.run.organization_id),
                source_id=source_id,
                category_slug=category_override,
            )
        except Exception:
            _fire_health_alert(context, session_factory, source_id, error_code="API_SYNC_FAILED")
            raise
    finally:
        db.close()
    matching = (
        _propose_matches(context, session_factory, source_id) if result.records_accepted else {}
    )
    alerts_outcome = _evaluate_customer_changes(context, session_factory, result)
    return {
        "collection_run_id": str(result.run_id),
        "records_seen": result.records_seen,
        "records_accepted": result.records_accepted,
        "records_rejected": result.records_rejected,
        "evidence_count": len(result.evidence_ids),
        "is_demo_data": result.is_demo_data,
        **matching,
        **alerts_outcome,
    }


def _email_deliver(context: StepContext) -> dict[str, Any]:
    """One alert-email delivery attempt (Phase 9, blueprint 12.5 + FR-084).

    The payload MAY carry ``delivery_id`` (one delivery per run — inspectable);
    without it the step drains the org's PENDING deliveries (bounded). An
    unconfigured provider records an honest SKIPPED attempt: queued != sent.
    """
    payload = context.run.payload or {}
    if context.env is None:
        raise PermanentWorkflowError(
            "email_deliver requires an executor env; the worker was built without one.",
            error_code="WORKFLOW_STEP_FAILED",
        )
    raw_delivery = payload.get("delivery_id")
    db = context.env.session_factory() if context.env.session_factory else None
    if db is None:
        raise PermanentWorkflowError(
            "email_deliver requires a session factory in the executor env.",
            error_code="WORKFLOW_STEP_FAILED",
        )
    try:
        delivery_service = context.env.build_delivery_service(db)
        ctx = TenantContext(organization_id=context.run.organization_id)
        with db.begin():
            set_tenant_context(db, ctx)
            if raw_delivery:
                outcome = delivery_service.deliver_one(ctx, uuid.UUID(str(raw_delivery)))
                return {
                    "delivery_id": str(outcome.id),
                    "status": outcome.status,
                    "attempts": outcome.attempts,
                }
            drained = delivery_service.deliver_pending(ctx)
        return {"drained": drained}
    finally:
        db.close()


#: step name -> executor. A step name in a domain plan without an executor here
#: is a configuration bug: ``assert_full_coverage`` fails fast at import time.
EXECUTORS: dict[str, Executor] = {
    "echo": _echo,
    "explode": _explode,
    "web_collect": _web_collect,
    "email_deliver": _email_deliver,
    "api_reconcile": _api_reconcile,
    "api_sync": _api_sync,
}


def executor_for(step_name: str) -> Executor | None:
    return EXECUTORS.get(step_name)


def assert_full_coverage() -> None:
    """Every step in every run-kind plan must have an executor."""
    missing = [
        f"{kind}:{step}"
        for kind in _all_kinds()
        for step in step_plan_for(kind)
        if executor_for(step) is None
    ]
    if missing:
        raise RuntimeError(f"executors missing for step plans: {', '.join(missing)}")


def _all_kinds() -> list[str]:
    return [kind.value for kind in RunKind]
