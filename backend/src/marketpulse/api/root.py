"""The root endpoint: a friendly banner instead of a confusing 404.

The API lives under ``/api/v1`` (health probes at ``/api/v1/health/live`` and
``.../ready``). Until Phase 4 there was NO route at ``/``, so opening
``http://localhost:8000/`` in a browser returned a bare ``404 Not Found`` that
looked like the server was broken even though it had started perfectly. The
banner answers with the service name, version, and where to go next — one less
"is this an error?" moment during setup.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

from marketpulse import __version__

root_router = APIRouter(tags=["system"])


@root_router.get("/", include_in_schema=False)
def root_banner(request: Request) -> dict[str, Any]:
    """A short, honest map of the server — never claims anything that 404s."""
    settings = getattr(request.app.state, "settings", None)
    is_production = getattr(settings, "environment", None) == "production"
    body: dict[str, Any] = {
        "service": "marketpulse-api",
        "version": __version__,
        "status": "alive",
        "environment": getattr(settings, "environment", "unknown"),
        "api": "/api/v1",
        "health": "/api/v1/health/ready",
        "hint": "This API lives under /api/v1 — sign in through the frontend to use it.",
    }
    if not is_production:
        body["docs"] = "/docs"  # production serves no docs (see main.py); don't promise it
    return body
