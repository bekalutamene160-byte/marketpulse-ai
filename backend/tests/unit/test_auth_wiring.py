"""Composition-root wiring tests: WHICH tenant resolver does create_app choose?

The v6 incident was a wiring bug, not a service bug: with a database configured,
create_app checked MP_ENABLE_DEV_TENANT_HEADER FIRST and wired the dev header
resolver, silently replacing real session authentication (every /auth/me 401'd
while login kept working). These tests pin the precedence so it can never flip
back: a database ALWAYS means session-backed authentication; the dev header
resolver is only for the pre-database Phase 1 shape.
"""

from __future__ import annotations

import pytest

from marketpulse.config import Settings
from marketpulse.infrastructure.db.session import DatabaseSessionManager
from marketpulse.infrastructure.tenancy.header_resolver import HeaderTenantContextResolver
from marketpulse.infrastructure.tenancy.session_resolver import SessionTenantContextResolver
from marketpulse.main import create_app


@pytest.fixture(autouse=True)
def _hermetic_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """v9.5: the operator's session may carry MP_EXPOSE_SESSION_TOKEN=true
    (the v9.4.3 leak) - it must not fail a production-settings test on a rule
    the test never set. _env_file=None stops .env leaks; deleting the real
    environment variables stops session leaks."""
    monkeypatch.delenv("MP_EXPOSE_SESSION_TOKEN", raising=False)
    monkeypatch.delenv("MP_ENABLE_DEV_TENANT_HEADER", raising=False)
    monkeypatch.delenv("MP_CORS_ORIGINS", raising=False)


def _settings(**kwargs: object) -> Settings:
    return Settings(
        _env_file=None,
        environment="test",
        log_level="WARNING",
        database_url=None,
        redis_url=None,
        **kwargs,
    )


def test_database_configured_wins_over_the_dev_header_flag() -> None:
    """THE v6 regression guard: flag true AND a database present MUST wire the
    session resolver - real authentication, never the dev header shortcut."""
    manager = DatabaseSessionManager.from_dsn("postgresql://u:p@localhost:5432/db")
    try:
        app = create_app(
            _settings(enable_dev_tenant_header=True),
            db_manager=manager,
        )
        assert isinstance(app.state.tenant_resolver, SessionTenantContextResolver)
    finally:
        manager.dispose()


def test_dev_header_resolver_only_without_a_database() -> None:
    """No database + explicit flag = the pre-auth Phase 1 shape (local tooling)."""
    app = create_app(_settings(enable_dev_tenant_header=True))
    assert isinstance(app.state.tenant_resolver, HeaderTenantContextResolver)


def test_no_database_and_no_flag_fails_closed() -> None:
    """No database + no flag: no resolver at all -> every tenant call is 401."""
    app = create_app(_settings())
    assert app.state.tenant_resolver is None


def test_database_configured_ignores_the_absent_flag() -> None:
    manager = DatabaseSessionManager.from_dsn("postgresql://u:p@localhost:5432/db")
    try:
        app = create_app(_settings(), db_manager=manager)
        assert isinstance(app.state.tenant_resolver, SessionTenantContextResolver)
    finally:
        manager.dispose()


def test_production_refuses_the_bearer_fallback() -> None:
    """A body-borne session token is readable by any script on the page; the
    HttpOnly cookie exists precisely to avoid that. Only local may enable it."""
    with pytest.raises(ValueError, match="expose_session_token_in_body"):
        Settings(
            _env_file=None,
            environment="production",
            database_url="postgresql://marketpulse_app:p@db.example:5432/db?sslmode=require",
            database_provision_url="postgresql://marketpulse_provisioner:p@db.example:5432/db?sslmode=require",
            database_webhook_url="postgresql://marketpulse_webhook:p@db.example:5432/db?sslmode=require",
            redis_url="rediss://upstash.example:6379",
            expose_session_token_in_body=True,
        )


def test_production_wires_narrow_runtime_roles_not_the_owner_url() -> None:
    settings = Settings(
        _env_file=None,
        environment="production",
        database_url="postgresql://marketpulse_app:app@db.example:5432/db?sslmode=require",
        database_direct_url="postgresql://database_owner:owner@db.example:5432/db?sslmode=require",
        database_provision_url="postgresql://marketpulse_provisioner:provision@db.example:5432/db?sslmode=require",
        database_webhook_url="postgresql://marketpulse_webhook:webhook@db.example:5432/db?sslmode=require",
        redis_url="rediss://:redis@redis.example:6379",
        evidence_s3_bucket="evidence-prod",
        evidence_s3_access_key_id="AKIAPROD",
        evidence_s3_secret_access_key="prod-secret",
    )
    app = create_app(settings)
    try:
        assert app.state.db_manager.engine.url.username == "marketpulse_app"
        assert app.state.priv_db_manager.engine.url.username == "marketpulse_provisioner"
        assert app.state.webhook_db_manager.engine.url.username == "marketpulse_webhook"
    finally:
        app.state.db_manager.dispose()
        app.state.priv_db_manager.dispose()
        app.state.webhook_db_manager.dispose()
