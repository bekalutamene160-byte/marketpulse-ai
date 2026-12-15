"""Unit tests for the PRODUCTION cross-site browser contract.

The deployed SPA (Render static site) and the API (Render web service) are
different origins AND — because onrender.com is a Public Suffix List entry —
different SITES for cookie purposes, even though both sit under *.onrender.com.
apiFetch sends EVERY request with credentials: "include" and the production
session lives in cookies (MP_EXPOSE_SESSION_TOKEN is refused in production), so
two pieces of the browser contract must hold:

  1. the CORS middleware must emit Access-Control-Allow-Credentials for
     allowlisted origins — without it the browser discards every response and
     the app reports "Could not reach the API" while the backend is healthy
     (the December 2026 production incident);
  2. session/CSRF cookies must be SameSite=None; Secure in staging/production:
     SameSite=Lax cookies cannot be stored from, or sent on, cross-site
     subresource requests, so register/login would "succeed" while /auth/me
     stayed 401 forever.

Local development keeps SameSite=Lax: SameSite=None without Secure is rejected
by browsers, and the Vite dev proxy makes local requests same-origin anyway.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import cast

import pytest
from fastapi import Response
from fastapi.testclient import TestClient

from marketpulse.api.v1.routers.auth import _set_session_cookies
from marketpulse.application.services.auth import SessionTokens
from marketpulse.config import Settings
from marketpulse.core.cookies import CSRF_COOKIE, SESSION_COOKIE
from marketpulse.main import create_app

ORIGIN = "https://marketpulse-frontend.onrender.com"


@pytest.fixture(autouse=True)
def _hermetic_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ambient MP_* variables must not leak into Settings here — the same leak
    class that broke test_check_setup in CI (the backend CI job exports
    MP_DATABASE_* at job level for its integration steps)."""
    for name in (
        "MP_ENVIRONMENT",
        "MP_ENABLE_DEV_TENANT_HEADER",
        "MP_EXPOSE_SESSION_TOKEN",
        "MP_CORS_ORIGINS",
        "MP_DATABASE_URL",
        "MP_DATABASE_DIRECT_URL",
        "MP_DATABASE_PROVISION_URL",
        "MP_DATABASE_WEBHOOK_URL",
        "MP_REDIS_URL",
        "MP_WORKER_INPROCESS",
    ):
        monkeypatch.delenv(name, raising=False)


def _settings(**kwargs: object) -> Settings:
    return Settings(
        _env_file=None,
        environment="test",
        log_level="WARNING",
        database_url=None,
        redis_url=None,
        cors_origins=[ORIGIN],
        **kwargs,
    )


def _production_settings() -> Settings:
    """A validator-clean production Settings (TLS + least-privilege role URLs)."""
    return Settings(
        _env_file=None,
        environment="production",
        log_level="WARNING",
        database_url="postgresql://marketpulse_app:pw@app.example.com:5432/db?sslmode=require",
        database_provision_url="postgresql://marketpulse_provisioner:pw@app.example.com:5432/db?sslmode=require",
        database_webhook_url="postgresql://marketpulse_webhook:pw@app.example.com:5432/db?sslmode=require",
        redis_url=None,
        cors_origins=[ORIGIN],
        evidence_local_ok_in_production=True,
        worker_inprocess=True,  # the deployed free-tier shape (render.yaml)
    )


def _cookie_tokens() -> SessionTokens:
    # Only session_token/csrf_token are read by _set_session_cookies; the
    # AuthSession row itself is irrelevant to the header shape under test.
    return cast(
        SessionTokens,
        SimpleNamespace(session=None, session_token="st-token", csrf_token="ct-token"),
    )


def _set_cookie_values(response: Response) -> list[str]:
    return [value.decode("latin-1") for key, value in response.headers.raw if key == b"set-cookie"]


def test_cors_emits_allow_credentials_for_allowlisted_origins() -> None:
    app = create_app(_settings())
    client = TestClient(app)

    live = client.get("/api/v1/health/live", headers={"Origin": ORIGIN})
    assert live.status_code == 200
    assert live.headers["access-control-allow-origin"] == ORIGIN
    assert live.headers["access-control-allow-credentials"] == "true"

    preflight = client.options(
        "/api/v1/auth/login",
        headers={
            "Origin": ORIGIN,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type",
        },
    )
    assert preflight.status_code == 200
    assert preflight.headers["access-control-allow-origin"] == ORIGIN
    assert preflight.headers["access-control-allow-credentials"] == "true"
    assert "content-type" in preflight.headers["access-control-allow-headers"].lower()


def test_cors_stays_silent_for_unknown_origins() -> None:
    app = create_app(_settings())
    client = TestClient(app)

    stranger = client.get("/api/v1/health/live", headers={"Origin": "https://stranger.example.net"})
    assert stranger.status_code == 200
    # Origin allowlisting still holds: no Access-Control-Allow-Origin for a
    # stranger means the browser discards the response, credentials flag or not.
    assert "access-control-allow-origin" not in stranger.headers


def test_production_session_cookies_are_same_site_none_and_secure() -> None:
    response = Response()
    _set_session_cookies(response, _cookie_tokens(), _production_settings())
    cookies = _set_cookie_values(response)
    assert len(cookies) == 2

    session_cookie = next(c for c in cookies if c.startswith(f"{SESSION_COOKIE}="))
    assert "samesite=none" in session_cookie.lower()
    assert "secure" in session_cookie.lower()
    assert "httponly" in session_cookie.lower()

    csrf_cookie = next(c for c in cookies if c.startswith(f"{CSRF_COOKIE}="))
    assert "samesite=none" in csrf_cookie.lower()
    assert "secure" in csrf_cookie.lower()
    assert "httponly" not in csrf_cookie.lower()  # the SPA must read it for X-CSRF-Token


def test_local_session_cookies_stay_lax_without_secure() -> None:
    settings = Settings(
        _env_file=None,
        environment="local",
        log_level="WARNING",
        database_url=None,
        redis_url=None,
        cors_origins=[ORIGIN],
    )
    response = Response()
    _set_session_cookies(response, _cookie_tokens(), settings)
    cookies = _set_cookie_values(response)
    assert len(cookies) == 2
    for cookie in cookies:
        assert "samesite=lax" in cookie.lower()
        assert "secure" not in cookie.lower()  # SameSite=None without Secure would be rejected
