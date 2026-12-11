"""The page-level AI summary API (v9.5).

POST /api/v1/insights/summary — one endpoint every page calls with its own
data payload. The response is mode-labeled (``llm`` or ``deterministic``) so
the UI can always show which writer produced the text. Rate-limited per
org+user like the analyst ask routes; the payload is capped so a page cannot
bill an unbounded summary.

GET /api/v1/insights/capabilities — the mode pill without a summary request.
"""

from __future__ import annotations

import time
from typing import Any, Self, cast

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field, model_validator

from marketpulse.api.deps import InsightsServiceDep, TenantContextDep
from marketpulse.core.errors import AppError, ErrorCode

router = APIRouter(prefix="/insights", tags=["insights"])

#: The summary payload is the page's own data — bounded so a heavy page
#: cannot turn one summary into a giant LLM bill.
_MAX_PAYLOAD_CHARS = 24_000


class SummaryRequest(BaseModel):
    page: str = Field(min_length=1, max_length=64, pattern="^[a-z0-9_-]+$")
    title: str = Field(min_length=1, max_length=160)
    # v9.7: a page's data is whatever that page loaded — an OBJECT of metrics or
    # a plain ARRAY of rows. The old ``dict[str, Any]`` rejected every array
    # payload with 422, which is exactly the "AI summary card broken on every
    # page" live report (catalogue, competitors, trends… all send row arrays).
    # The router normalizes arrays to {"items": [...]} before the writer sees
    # them, so pages can keep passing their loaded data as-is.
    payload: dict[str, Any] | list[Any] | None = Field(default_factory=dict)

    @model_validator(mode="after")
    def _normalize_payload(self) -> Self:
        # Arrays become {"items": [...]}, None becomes {}: after this runs the
        # field is ALWAYS a dict, which is what the route and writer rely on.
        if isinstance(self.payload, list):
            self.payload = {"items": self.payload}
        elif self.payload is None:
            self.payload = {}
        return self


class SummaryResponse(BaseModel):
    page: str
    summary: str
    highlights: list[str]
    evidence_notes: list[str]
    mode: str  # "llm" | "deterministic"
    model: str


class InsightsCapabilitiesResponse(BaseModel):
    mode: str
    model: str


def _enforce_rate_limit(request: Request, ctx: TenantContextDep) -> None:
    limiter = getattr(request.app.state, "insights_rate_limiter", None)
    if limiter is None:
        return
    key = f"insights:{ctx.organization_id}:{ctx.user_id}"
    if not limiter.hit(key, now=time.time()):
        raise AppError(
            ErrorCode.RATE_LIMITED,
            "Too many summary requests in a short time. Please wait a moment.",
            status_code=429,
            diagnostic=f"insights rate limit exceeded for {key}",
        )


def _bounded_payload(payload: dict[str, Any]) -> dict[str, Any]:
    import json

    try:
        encoded = json.dumps(payload, default=str)
    except (TypeError, ValueError):
        return {"note": "payload was not serializable"}
    if len(encoded) <= _MAX_PAYLOAD_CHARS:
        return payload
    return {
        "note": "payload truncated for the summary writer",
        "counts": {
            key: (len(value) if isinstance(value, (list, dict)) else value)
            for key, value in list(payload.items())[:20]
            if isinstance(value, (list, dict, int, float, bool))
        },
    }


@router.get("/capabilities", response_model=InsightsCapabilitiesResponse)
def insights_capabilities(svc: InsightsServiceDep) -> InsightsCapabilitiesResponse:
    """Which summary writer serves this deployment (the UI's mode pill)."""
    info = svc.describe()
    return InsightsCapabilitiesResponse(**info)


@router.post("/summary", response_model=SummaryResponse)
def create_summary(
    body: SummaryRequest,
    request: Request,
    ctx: TenantContextDep,
    svc: InsightsServiceDep,
) -> SummaryResponse:
    """Summarize ONE page's data payload; mode-labeled, bounded, cached."""
    _enforce_rate_limit(request, ctx)
    # the model validator guarantees a dict here; cast for the type checker
    payload = cast(dict[str, Any], body.payload)
    result = svc.summarize(
        ctx,
        page=body.page,
        title=body.title,
        payload=_bounded_payload(payload),
    )
    return SummaryResponse(
        page=body.page,
        summary=result.summary,
        highlights=list(result.highlights),
        evidence_notes=list(result.evidence_notes),
        mode=result.mode,
        model=result.model,
    )
