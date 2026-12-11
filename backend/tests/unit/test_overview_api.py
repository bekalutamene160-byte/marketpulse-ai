"""Business Overview dashboard API tests (final directive §9.6).

The endpoint reads live tenant-scoped database totals, so the substantive
shape checks live in the integration suite (test_overview_live.py) against
real PostgreSQL. Here we verify the wiring-level contract that does not need
a database: the route exists under /api/v1 and refuses unauthenticated calls.
"""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from marketpulse.config import Settings
from marketpulse.main import create_app


def _make_dbless_app() -> FastAPI:
    settings = Settings(_env_file=None, environment="test", log_level="WARNING")
    return create_app(settings)


def test_overview_route_exists_and_refuses_anonymous() -> None:
    client = TestClient(_make_dbless_app())
    response = client.get("/api/v1/overview")
    # Without a tenant context the dependency chain refuses before any query.
    assert response.status_code in (401, 403, 422)


def test_overview_documented_in_openapi() -> None:
    client = TestClient(_make_dbless_app())
    spec = client.get("/openapi.json").json()
    assert "/api/v1/overview" in spec["paths"]
    assert spec["paths"]["/api/v1/overview"]["get"]["responses"]["200"]
