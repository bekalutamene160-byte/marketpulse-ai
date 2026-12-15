"""Composition root: the single place concrete adapters are wired to the application.

Run locally from the backend folder:

    uv run uvicorn marketpulse.main:create_app --factory --reload

``--factory`` makes uvicorn call ``create_app()`` itself, so importing this module
has no side effects (no settings read, no logging configured, no engine created).
That keeps tests and tooling predictable.

Phase 2 wires the authentication slice: a narrow provisioning manager for signup,
a separate column-limited webhook lookup manager, the auth-backed tenant resolver
(replacing the dev header as the default), and the fixed-window rate limiter for
login/register. The dev header resolver stays available for local/test tooling
behind the explicit ``MP_ENABLE_DEV_TENANT_HEADER`` flag (ADR-0024). With no
database configured the resolver is ``None`` and every tenant-scoped endpoint fails
closed with 401 — in staging/production ``Settings`` already refuses the dev header,
so there is no tenant path that bypasses authentication.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text as sql_text

from marketpulse import __build__, __version__
from marketpulse.api.error_handlers import register_error_handlers
from marketpulse.api.middleware import REQUEST_ID_HEADER, RequestContextMiddleware
from marketpulse.api.root import root_router
from marketpulse.api.v1.router import api_router
from marketpulse.application.ports.evidence import EvidenceStorage
from marketpulse.application.ports.tenancy import TenantContextResolver
from marketpulse.application.services.readiness import ReadinessService
from marketpulse.config import Settings, get_settings
from marketpulse.core.clock import Clock, SystemClock
from marketpulse.core.logging import configure_logging
from marketpulse.core.ratelimit import FixedWindowRateLimiter
from marketpulse.infrastructure.db.probe import PostgresProbe
from marketpulse.infrastructure.db.session import DatabaseSessionManager
from marketpulse.infrastructure.queue.probe import RedisProbe
from marketpulse.infrastructure.storage.local_evidence import LocalEvidenceStorage
from marketpulse.infrastructure.tenancy.header_resolver import HeaderTenantContextResolver
from marketpulse.infrastructure.tenancy.session_resolver import SessionTenantContextResolver

logger = logging.getLogger("marketpulse")


def _run_boot_migrations(settings: Settings) -> None:
    """v10: one-shot `alembic upgrade head` at boot (MP_AUTO_MIGRATE=true).

    A fresh Render deploy against an empty cloud database used to 500 on every
    request until migrations were run by hand from a shell. With the flag on,
    the API migrates with the OWNER-role direct URL BEFORE opening pooled
    application connections, then serves. Fail fast: a failed migration raises
    so the platform restarts the service instead of serving errors forever."""
    dsn = settings.database_direct_dsn or settings.database_dsn
    if dsn is None:
        raise RuntimeError("MP_AUTO_MIGRATE=true requires MP_DATABASE_DIRECT_URL (owner role)")
    from alembic import command
    from alembic.config import Config

    root = Path(__file__).resolve().parents[2]
    cfg = Config(str(root / "alembic.ini"))
    cfg.set_main_option("script_location", str(root / "migrations"))
    cfg.set_main_option("sqlalchemy.url", dsn)
    command.upgrade(cfg, "head")


def create_app(
    settings: Settings | None = None,
    readiness_service: ReadinessService | None = None,
    db_manager: DatabaseSessionManager | None = None,
    priv_db_manager: DatabaseSessionManager | None = None,
    webhook_db_manager: DatabaseSessionManager | None = None,
    tenant_resolver: TenantContextResolver | None = None,
    clock: Clock | None = None,
    evidence_storage: EvidenceStorage | None = None,
) -> FastAPI:
    """Build the application. Every argument exists so tests can inject doubles.

    Leave an argument unset to build its default from ``settings``: the app DB
    manager from the pooled URL, a narrow provisioning manager for signup, and a
    narrow webhook-lookup manager for signed deliveries. Local/test may fall back
    to the direct URL for backward-compatible development; staging/production
    require the two separate runtime-role URLs. The tenant resolver is
    session-backed when a database exists (dev header only where the flag
    allows it); then the rate limiter, the system clock, and evidence storage
    (local filesystem under ``settings.evidence_dir``).
    """
    settings = settings or get_settings()
    if settings.auto_migrate:
        _run_boot_migrations(settings)
    configure_logging(
        settings.log_level, settings.log_json, "marketpulse-api", settings.environment
    )

    if readiness_service is None:
        readiness_service = ReadinessService(
            probes=[
                PostgresProbe(settings.database_dsn, settings.probe_timeout_seconds, required=True),
                RedisProbe(settings.redis_dsn, settings.probe_timeout_seconds, required=False),
            ],
            # A little above the probe's own timeout so probes report their own failures first.
            timeout_seconds=settings.probe_timeout_seconds + 2,
        )

    if clock is None:
        clock = SystemClock()
    # Build defaults from settings only when the caller did not inject one.
    if db_manager is None:
        db_manager = DatabaseSessionManager.from_settings(settings)
    if priv_db_manager is None:
        provision_dsn = settings.database_provision_dsn
        if provision_dsn is None and settings.environment in ("local", "test"):
            # Backward-compatible local setup only. Production must use the
            # dedicated NOBYPASSRLS provisioning role created by migration 0015.
            provision_dsn = settings.database_direct_dsn
        if provision_dsn is not None:
            priv_db_manager = DatabaseSessionManager.from_dsn(provision_dsn)
    if webhook_db_manager is None:
        webhook_dsn = settings.database_webhook_dsn
        if webhook_dsn is None and settings.environment in ("local", "test"):
            # Backward-compatible local setup only. Production must use the
            # column-limited webhook lookup role created by migration 0015.
            webhook_dsn = settings.database_direct_dsn
        if webhook_dsn is not None:
            webhook_db_manager = DatabaseSessionManager.from_dsn(webhook_dsn)
    if tenant_resolver is None:
        if db_manager is not None:
            # Real authentication ALWAYS wins when a database exists: cookie/Bearer
            # -> session row -> tenant context (Phase 2). The dev header resolver is
            # for the pre-database Phase 1 shape ONLY. The previous order (dev flag
            # checked first) was a live bug: .env.example shipped
            # MP_ENABLE_DEV_TENANT_HEADER=true, so real deployments wired the dev
            # resolver and every /auth/me answered 401 because the SPA sends no
            # X-MP-* headers - login "succeeded" while nothing ever loaded.
            tenant_resolver = SessionTenantContextResolver(db_manager.session_factory, clock)
        elif settings.enable_dev_tenant_header:
            # Dev/test tooling only; Settings refuses this outside local/test, and
            # with a database configured the branch above has already won.
            tenant_resolver = HeaderTenantContextResolver()
        else:
            tenant_resolver = None
    rate_limiter = FixedWindowRateLimiter(
        max_attempts=settings.auth_rate_limit_attempts,
        window_seconds=settings.auth_rate_limit_window_seconds,
    )
    # Phase 13 (§14.2): the agent ask routes share the same fixed-window shape,
    # keyed per org+user (an authenticated caller cannot wear out the analyst).
    analyst_rate_limiter = FixedWindowRateLimiter(
        max_attempts=settings.analyst_rate_limit_attempts,
        window_seconds=settings.analyst_rate_limit_window_seconds,
    )
    # v9.5: the page-summary route shares the analyst's fixed-window shape.
    insights_rate_limiter = FixedWindowRateLimiter(
        max_attempts=settings.insights_summary_rate_attempts,
        window_seconds=settings.insights_summary_rate_window_seconds,
    )
    if evidence_storage is None:
        # Raw evidence bytes (blueprint 7.8). S3-compatible adapter when a
        # bucket is configured (final directive §6.5); local filesystem is the
        # development default and is never presented as multi-instance storage.
        if settings.evidence_s3_bucket:
            from marketpulse.infrastructure.storage.s3_evidence import S3EvidenceStorage

            evidence_storage = S3EvidenceStorage(
                bucket=settings.evidence_s3_bucket,
                access_key_id=settings.evidence_s3_access_key_id or "",
                secret_access_key=settings.evidence_s3_secret_access_key or "",
                region=settings.evidence_s3_region,
                endpoint_url=settings.evidence_s3_endpoint_url,
                prefix=settings.evidence_s3_prefix,
                timeout_seconds=settings.evidence_s3_timeout_seconds,
            )
            logger.info("evidence storage: S3-compatible bucket %s", settings.evidence_s3_bucket)
        else:
            evidence_storage = LocalEvidenceStorage(Path(settings.evidence_dir))
            logger.info("evidence storage: local filesystem under %s", settings.evidence_dir)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        logger.info(
            "starting marketpulse-api v%s build %s environment=%s",
            __version__,
            __build__,
            settings.environment,
        )
        # v9.7.2 (request-path import stall): PydanticAIAnalyst.answer() imports
        # pydantic_ai lazily INSIDE the first analyst request. On Windows the
        # first import pays a ~30 s Defender scan of the whole package family
        # (observed live at 01:09: a POST .../analyst/conversations sat 30 s,
        # then the pydantic-ai banner printed and every queued request unblocked
        # at once). v9.7.4: the import now runs on a daemon thread instead of
        # blocking lifespan — the owner's 2026-12-10 boot shows the eager
        # import holding startup from 11:24:15 to 11:25:26 (71 s) while
        # start_demo's readiness window expired right as the app finished
        # starting. Startup (and /health) completes immediately; first-request
        # stall protection is kept because any analyst request racing the
        # background import simply waits on the import lock, as before.
        if (settings.llm_api_key or "").strip():

            def _preimport_llm_stack() -> None:
                try:
                    import pydantic_ai  # noqa: F401, PLC0415 — eager background import

                    logger.info(
                        "LLM stack pre-imported in the background (pydantic-ai %s) — "
                        "first-request import stall eliminated without blocking startup",
                        getattr(pydantic_ai, "__version__", "?"),
                    )
                except ImportError:
                    logger.info(
                        "pydantic-ai is not installed — the analyst runs its deterministic "
                        "fallback (no request-path import to wait for)"
                    )

            threading.Thread(target=_preimport_llm_stack, name="llm-preimport", daemon=True).start()
        keepalive_stop = threading.Event()
        keepalive_thread: threading.Thread | None = None
        if db_manager is not None:
            # v9.2 (cold starts): the FIRST request after boot or an idle period
            # paid Neon's scale-to-zero wake-up as 27-59 s (observed live on the
            # owner's deployment). Two defenses:
            #   1. a startup SELECT 1 warms the pool while the app boots, so the
            #      first real request finds an awake database (and a dead DB
            #      fails loudly HERE instead of in someone's browser);
            #   2. a bounded keep-alive thread SELECTs 1 every
            #      MP_DB_KEEPALIVE_SECONDS (0 disables) so a demo session is
            #      never again interrupted by a cold start. Logging is
            #      state-change-only: one line when the DB stops answering and
            #      one when it recovers, never a spam line per ping.
            def _ping() -> bool:
                with db_manager.session_factory() as session:
                    return session.execute(sql_text("SELECT 1")).scalar() == 1

            try:
                warm = await asyncio.to_thread(_ping)
            except Exception as exc:  # noqa: BLE001 — boot must not depend on the DB
                logger.warning(
                    "database warm-up ping failed (%s: %.140s); the first request "
                    "will pay the cold start instead — check Monitoring > System status",
                    type(exc).__name__,
                    str(exc),
                )
            else:
                if warm:
                    logger.info("database warm-up ping OK (pool primed)")

            if settings.db_keepalive_seconds > 0:
                interval = settings.db_keepalive_seconds

                def _keepalive() -> None:
                    healthy = True
                    while not keepalive_stop.wait(timeout=interval):
                        try:
                            ok = _ping()
                        except Exception as exc:  # noqa: BLE001
                            ok = False
                            if healthy:
                                logger.warning(
                                    "DB keep-alive failed (%s) — Neon may have suspended; "
                                    "the next request will absorb the cold start",
                                    type(exc).__name__,
                                )
                        if ok != healthy:
                            logger.info(
                                "DB keep-alive %s",
                                "recovered" if ok else "failing",
                            )
                        healthy = ok

                keepalive_thread = threading.Thread(
                    target=_keepalive,
                    name="db-keepalive",
                    daemon=True,
                )
                keepalive_thread.start()

        # v10 (Render FREE tier): optionally run the SAME thread-mode worker
        # inside the API process (MP_WORKER_INPROCESS=true). Render Free has no
        # Background Worker product; the PostgreSQL-driven outbox, claims and
        # leases make an in-process worker safe for a single instance — jobs
        # are claimed in the database, retries/backoff are DB-driven, and a
        # crash recovers on restart. Config validation refuses this flag
        # together with MP_REDIS_URL. Worker failures are logged and never
        # block HTTP: the runtime owns its own threads; the API keeps serving.
        inprocess_worker_started = False
        if settings.worker_inprocess and db_manager is not None:
            from marketpulse.worker import app as _worker_app

            _worker_app.get_thread_runtime().start()
            inprocess_worker_started = True
            logger.info(
                "in-process worker started (MP_WORKER_INPROCESS): outbox dispatcher "
                "+ consumer threads share this web service (free-tier arrangement)"
            )
        elif settings.worker_inprocess and db_manager is None:
            logger.warning(
                "MP_WORKER_INPROCESS=true but no database is configured - "
                "no in-process worker was started (test/injection setup?)"
            )

        try:
            yield
        finally:
            keepalive_stop.set()
            if keepalive_thread is not None:
                keepalive_thread.join(timeout=2)
            if inprocess_worker_started:
                from marketpulse.worker import app as _worker_app

                try:
                    _worker_app.get_thread_runtime().stop(timeout=8.0)
                except Exception:  # noqa: BLE001 — shutdown must complete
                    logger.warning("in-process worker stop raised", exc_info=True)
            # Release the connection pools cleanly on shutdown (Neon returns pooled conns).
            if db_manager is not None:
                db_manager.dispose()
            if priv_db_manager is not None:
                priv_db_manager.dispose()
            if webhook_db_manager is not None:
                webhook_db_manager.dispose()
            logger.info("shutting down marketpulse-api")

    is_production = settings.environment == "production"
    app = FastAPI(
        title="MarketPulse AI API",
        version=__version__,
        lifespan=lifespan,
        # Do not advertise the API surface in production.
        docs_url=None if is_production else "/docs",
        redoc_url=None,
        openapi_url=None if is_production else "/openapi.json",
    )
    app.state.settings = settings
    app.state.readiness_service = readiness_service
    app.state.db_manager = db_manager
    app.state.priv_db_manager = priv_db_manager
    app.state.webhook_db_manager = webhook_db_manager
    # Which tenant resolver the composition root chose - exposed so tests and ops
    # can assert "is real authentication actually wired?" instead of inferring it
    # from 401s (the v6 incident was exactly such an inference problem).
    app.state.tenant_resolver = tenant_resolver
    app.state.clock = clock
    app.state.auth_rate_limiter = rate_limiter
    app.state.analyst_rate_limiter = analyst_rate_limiter
    app.state.insights_rate_limiter = insights_rate_limiter
    app.state.evidence_storage = evidence_storage

    # The LAST middleware added is the OUTERMOST: request IDs wrap everything, CORS included.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["*"],
        expose_headers=[REQUEST_ID_HEADER],
        # The production SPA and the API are DIFFERENT origins and apiFetch sends
        # credentials: "include" on every call (cookie session transport). Without
        # allow_credentials the middleware never emits Access-Control-Allow-Credentials,
        # and browsers discard every such response - the app shows
        # "Could not reach the API" while the backend is perfectly healthy.
        # (The wildcard-origin shortcut stays refused by the Settings validator.)
        allow_credentials=True,
    )
    app.add_middleware(RequestContextMiddleware)

    register_error_handlers(app)
    app.include_router(root_router)  # "/" banner: the API itself lives under /api/v1
    app.include_router(api_router)  # versioned prefix: /api/v2 can coexist later
    return app


__all__ = ["create_app"]
