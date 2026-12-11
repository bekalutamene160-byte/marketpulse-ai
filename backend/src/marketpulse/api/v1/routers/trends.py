"""The trends + customer voice API contracts (Phase 10, blueprint §13.6 + §14).

Reads are for any authenticated member (the evidence is theirs to act on);
INGESTION is owner/admin only — bringing external data into the workspace is a
decision (§14's "privacy and permission controls" start at the write path).
The two POST endpoints are the v1 adapter seam: their payloads ARE the
normalized contracts (ADR-011), so a real external connector plugs in later
without touching this layer. The GET contracts follow §14 exactly: /trends,
/trends/{id}, /feedback/themes, /feedback/items.
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field

from marketpulse.api.deps import (
    FeedbackServiceDep,
    TenantContextDep,
    TrendsServiceDep,
    WriteRoleDep,
    require_write_role,
)
from marketpulse.config import Settings
from marketpulse.core.errors import AppError, ErrorCode
from marketpulse.domain.feedback import FeedbackItemPayload
from marketpulse.domain.trends import (
    NEWS_COVERAGE_LABEL,
    NOT_SALES_LABEL,
    TrendSignalPayload,
)
from marketpulse.infrastructure.discovery.registry import run_discovery

router = APIRouter(prefix="/trends", tags=["trends"])
feedback_router = APIRouter(prefix="/feedback", tags=["customer voice"])


class TrendResponse(BaseModel):
    """One trend signal — EVERY §13.6 field travels with the number."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    topic: str
    geography: str
    period_start: date
    period_end: date
    source_name: str
    source_url: str | None
    measure: str
    unit: str
    value: Decimal
    methodology: str
    limitations: str
    sample_metadata: dict[str, Any] | None
    is_small_sample: bool
    collected_at: datetime


class TrendIngestItem(BaseModel):
    """One normalized payload (ADR-011) — methodology/limitations required."""

    topic: str = Field(min_length=1, max_length=200)
    geography: str = Field(min_length=1, max_length=8)
    period_start: date
    period_end: date
    source_name: str = Field(min_length=1, max_length=200)
    source_url: str | None = None
    measure: str
    unit: str
    value: Decimal
    methodology: str = Field(min_length=1)
    limitations: str = Field(min_length=1)
    sample_metadata: dict[str, Any] | None = None


class TrendIngestRequest(BaseModel):
    signals: list[TrendIngestItem] = Field(min_length=1, max_length=200)


class IngestResponse(BaseModel):
    """The honest outcome: created / duplicates / rejected counts."""

    created: int
    duplicates: int
    rejected: int


class ThemeResponse(BaseModel):
    """One DERIVED theme (FR-052): stance, sample, method, evidence links."""

    id: uuid.UUID
    theme: str
    stance: str
    sample_size: int
    method: str
    extractor_version: int
    evidence_item_ids: list[str]
    confidence: str
    is_small_sample: bool
    limitations: str
    product_id: uuid.UUID | None
    category_slug: str | None


class FeedbackItemResponse(BaseModel):
    """One OBSERVED item (FR-053) — text only where reuse is permitted."""

    id: str
    external_ref: str
    source_name: str
    source_url: str | None
    published_at: date
    permission_basis: str
    reuse_permitted: bool
    text_included: bool
    text: str | None
    product_id: str | None
    category_slug: str | None


class FeedbackIngestItem(BaseModel):
    """One feedback payload — permission basis and association required."""

    source_name: str = Field(min_length=1, max_length=200)
    source_url: str | None = None
    external_ref: str = Field(min_length=1, max_length=300)
    published_at: date
    text: str = Field(min_length=1)
    permission_basis: str = Field(min_length=1)
    reuse_permitted: bool = False
    product_id: uuid.UUID | None = None
    category_slug: str | None = Field(default=None, max_length=64)


class FeedbackIngestRequest(BaseModel):
    items: list[FeedbackIngestItem] = Field(min_length=1, max_length=200)


class ThemeRegenerateRequest(BaseModel):
    product_id: uuid.UUID | None = None
    category_slug: str | None = Field(default=None, max_length=64)


class ThemeRegenerateResponse(BaseModel):
    scope_key: str
    items_considered: int
    themes: int
    extractor_version: int


@router.get("", response_model=list[TrendResponse])
def list_trends(
    ctx: TenantContextDep,
    svc: TrendsServiceDep,
    topic: str | None = None,
    geography: str | None = None,
) -> list[TrendResponse]:
    """The Global Trends list (§14's GET /trends)."""
    rows = svc.list(ctx, topic=topic, geography=geography)
    return [TrendResponse.model_validate(row, from_attributes=True) for row in rows]


@router.get("/label")
def not_sales_label() -> dict[str, str]:
    """The stable §13.6 honesty label the UI must show next to trend charts."""
    return {"label": NOT_SALES_LABEL}


@router.get("/{signal_id}", response_model=TrendResponse)
def get_trend(signal_id: uuid.UUID, ctx: TenantContextDep, svc: TrendsServiceDep) -> TrendResponse:
    """One signal with its full provenance (§14's GET /trends/{id})."""
    return TrendResponse.model_validate(svc.get(ctx, signal_id), from_attributes=True)


@router.delete("/{signal_id}", status_code=204)
def delete_trend(
    signal_id: uuid.UUID,
    ctx: TenantContextDep,
    svc: TrendsServiceDep,
    role: WriteRoleDep,
) -> None:
    """v9.2: remove one trend signal (owner/admin; audited)."""
    require_write_role(role)
    svc.delete(ctx, signal_id)


@router.post("/ingest", response_model=IngestResponse)
def ingest_trends(
    body: TrendIngestRequest,
    ctx: TenantContextDep,
    svc: TrendsServiceDep,
    role: WriteRoleDep,
) -> IngestResponse:
    """Owner-only ingestion (the v1 adapter seam; ADR-011 normalized payloads)."""
    require_write_role(role)
    outcome = svc.ingest(ctx, [_trend_payload(item) for item in body.signals])
    return IngestResponse(
        created=outcome.created, duplicates=outcome.duplicates, rejected=outcome.rejected
    )


def _trend_payload(item: TrendIngestItem) -> TrendSignalPayload:
    return TrendSignalPayload(
        topic=item.topic,
        geography=item.geography,
        period_start=item.period_start,
        period_end=item.period_end,
        source_name=item.source_name,
        source_url=item.source_url,
        measure=item.measure,
        unit=item.unit,
        value=item.value,
        methodology=item.methodology,
        limitations=item.limitations,
        sample_metadata=item.sample_metadata,
    )


@feedback_router.get("/themes", response_model=list[ThemeResponse])
def list_themes(
    ctx: TenantContextDep,
    svc: FeedbackServiceDep,
    product_id: uuid.UUID | None = None,
    category_slug: str | None = None,
) -> list[ThemeResponse]:
    """The DERIVED themes (§14's GET /feedback/themes) — inference, labelled."""
    rows = svc.list_themes(ctx, product_id=product_id, category_slug=category_slug)
    return [
        ThemeResponse(
            id=row.id,
            theme=row.theme,
            stance=row.stance,
            sample_size=row.sample_size,
            method=row.method,
            extractor_version=row.extractor_version,
            evidence_item_ids=row.evidence_item_ids,
            confidence=row.confidence,
            is_small_sample=row.is_small_sample,
            limitations=row.limitations,
            product_id=row.product_id,
            category_slug=row.category_slug,
        )
        for row in rows
    ]


@feedback_router.get("/items", response_model=list[FeedbackItemResponse])
def list_items(
    ctx: TenantContextDep,
    svc: FeedbackServiceDep,
    product_id: uuid.UUID | None = None,
    category_slug: str | None = None,
) -> list[FeedbackItemResponse]:
    """The OBSERVED evidence (§14's GET /feedback/items) with privacy controls."""
    return [
        FeedbackItemResponse(**row)
        for row in svc.list_items(ctx, product_id=product_id, category_slug=category_slug)
    ]


@feedback_router.delete("/items/{item_id}", status_code=204)
def delete_feedback_item(
    item_id: uuid.UUID,
    ctx: TenantContextDep,
    svc: FeedbackServiceDep,
    role: WriteRoleDep,
) -> None:
    """v9.2: remove one customer-voice item (owner/admin; audited)."""
    require_write_role(role)
    svc.delete_item(ctx, item_id)


@feedback_router.post("/ingest", response_model=IngestResponse)
def ingest_feedback(
    body: FeedbackIngestRequest,
    ctx: TenantContextDep,
    svc: FeedbackServiceDep,
    role: WriteRoleDep,
) -> IngestResponse:
    """Owner-only ingestion (sanitized + validated; FR-051's permission basis)."""
    require_write_role(role)
    outcome = svc.ingest(ctx, [_feedback_payload(item) for item in body.items])
    return IngestResponse(
        created=outcome.created, duplicates=outcome.duplicates, rejected=outcome.rejected
    )


@feedback_router.post("/themes/regenerate", response_model=ThemeRegenerateResponse)
def regenerate_themes(
    body: ThemeRegenerateRequest,
    ctx: TenantContextDep,
    svc: FeedbackServiceDep,
    role: WriteRoleDep,
) -> ThemeRegenerateResponse:
    """Deterministic re-extraction for one scope (ADR-009; FR-052's links)."""
    require_write_role(role)
    if body.product_id is None and body.category_slug is None:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Give a product_id or a category_slug for the scope.",
            status_code=422,
            diagnostic="FEEDBACK_SCOPE_REQUIRED",
        )
    outcome = svc.regenerate_themes(
        ctx, product_id=body.product_id, category_slug=body.category_slug
    )
    return ThemeRegenerateResponse(**outcome)


def _feedback_payload(item: FeedbackIngestItem) -> FeedbackItemPayload:
    return FeedbackItemPayload(
        source_name=item.source_name,
        source_url=item.source_url,
        external_ref=item.external_ref,
        published_at=item.published_at,
        text=item.text,
        permission_basis=item.permission_basis,
        reuse_permitted=item.reuse_permitted,
        product_id=item.product_id,
        category_slug=item.category_slug,
    )


# --- v8.2: external discovery -------------------------------------------------
#
# The two POST ingest endpoints above were the v1 adapter seam (ADR-011): the
# payload contracts existed, the connectors did not — the pages could only show
# what a human pasted in. These discover endpoints fill the seam with FREE,
# keyless providers behind env-driven fallback chains; they return PREVIEWS
# (normalized payloads + honest provenance) and never persist anything: the
# owner brings data in deliberately through the ingest endpoints above.


class DiscoverRequest(BaseModel):
    """One bounded discovery query (the same philosophy as §8.6 discovery)."""

    query: str = Field(min_length=2, max_length=200)
    geography: str = Field(default="US", min_length=2, max_length=8)
    limit: int = Field(default=10, ge=1, le=50)
    # v9.8: the scope the owner is browsing (Customer Voice's category
    # filter). Without it every discovered payload carried category_slug=None
    # AND product_id=None, so the ingest validator rejected ALL of them —
    # "save" on the discovery results could never succeed (the owner's
    # report). Stamping the scope here keeps provenance honest: the payload
    # says which category the owner associated it with at save time.
    category_slug: str | None = Field(default=None, max_length=64)


class DiscoverProvenance(BaseModel):
    """Which free source answered and what was tried first (honesty first)."""

    served_by: str | None
    attempted: list[str]
    notes: list[str]
    degraded: bool
    note: str | None


class TrendDiscoverResponse(BaseModel):
    payloads: list[TrendIngestItem]
    honesty_label: str
    provenance: DiscoverProvenance


class FeedbackDiscoverResponse(BaseModel):
    payloads: list[FeedbackIngestItem]
    provenance: DiscoverProvenance


def _settings_from_request(request: Request) -> Settings:
    # create_app stores the resolved Settings on app.state (typed Any by
    # Starlette; the annotation is the honest boundary).
    settings: Settings = request.app.state.settings
    return settings


@router.post("/discover", response_model=TrendDiscoverResponse)
def discover_trends(
    body: DiscoverRequest,
    http_request: Request,
    ctx: TenantContextDep,
    _: WriteRoleDep,
) -> TrendDiscoverResponse:
    """Search FREE news APIs for coverage-volume trends about ``query``.

    Returns weekly ``news_coverage`` payloads (articles/week — NOT interest,
    NOT sales) ready for the owner to persist via ``POST /trends`` ingest.
    """
    settings: Settings = _settings_from_request(http_request)
    run = run_discovery(
        settings,
        "trends",
        body.query,
        limit=max(body.limit, 12),
        geography=body.geography,
    )
    payloads: list[TrendIngestItem] = []
    for item in run.items:
        value = item.extra.get("value")
        week_start = item.published_at
        if value is None or week_start is None:
            continue  # a bucket without a number is not a trend point
        payloads.append(
            TrendIngestItem(
                topic=body.query.strip()[:200],
                geography=body.geography.upper(),
                period_start=week_start,
                period_end=week_start + timedelta(days=6),
                source_name=item.source_name,
                source_url=item.url,
                measure="news_coverage",
                unit="articles/week",
                value=Decimal(value),
                methodology=(
                    "Weekly aggregation of matching articles from the source's "
                    "free public search API; publication dates bucketed by week."
                ),
                limitations=(
                    "Coverage volume is not demand and not sales. Free public "
                    "indexes miss non-indexed outlets and count sources, not people."
                ),
                sample_metadata={
                    "source": item.source_name,
                    "query": body.query,
                    "sample_size": item.extra.get("sample_size"),
                    "sample_unit": item.extra.get("sample_unit", "source-defined sample"),
                    "article_links": item.extra.get("article_links", []),
                },
            )
        )
    provenance = DiscoverProvenance(
        served_by=run.served_by,
        attempted=list(run.attempted),
        notes=list(run.notes),
        degraded=run.degraded,
        note=run.summary_note(),
    )
    return TrendDiscoverResponse(
        payloads=payloads,
        honesty_label=NEWS_COVERAGE_LABEL,
        provenance=provenance,
    )


@feedback_router.post("/discover", response_model=FeedbackDiscoverResponse)
def discover_feedback(
    body: DiscoverRequest,
    http_request: Request,
    ctx: TenantContextDep,
    _: WriteRoleDep,
) -> FeedbackDiscoverResponse:
    """Search FREE public forums for complaints/discussions about ``query``.

    Returns ``FeedbackItemPayload`` previews (permission basis filled with the
    honest public-API basis, reuse NOT permitted by default) ready for the
    owner to persist via ``POST /feedback`` ingest.
    """
    settings: Settings = _settings_from_request(http_request)
    run = run_discovery(
        settings,
        "complaints",
        body.query,
        limit=body.limit,
        geography=body.geography,
    )
    payloads: list[FeedbackIngestItem] = []
    today = date.today()
    for item in run.items:
        # v9.7.4: Google News redirect URLs exceed the 300-char external_ref
        # cap (the owner's live log 500'd EVERY Customer Voice discovery on
        # news.google.com/rss/articles/... links). The ref is a dedup key, not
        # the display URL (source_url keeps the full link), so an over-long
        # ref is stably hashed — truncation could collide two distinct URLs.
        raw_ref = (
            item.external_ref or hashlib.sha256((item.url or item.title).encode()).hexdigest()[:32]
        )
        payloads.append(
            FeedbackIngestItem(
                source_name=item.source_name,
                source_url=item.url,
                external_ref=(
                    raw_ref
                    if len(raw_ref) <= 300
                    else hashlib.sha256(raw_ref.encode()).hexdigest()[:32]
                ),
                published_at=item.published_at or today,
                text=f"{item.title}\n{item.snippet}".strip()[:4000],
                permission_basis=(
                    "Public forum post retrieved via the source's public read API; "
                    "collected for internal market analysis."
                ),
                reuse_permitted=False,
                product_id=None,
                category_slug=(
                    body.category_slug.strip().casefold()
                    if body.category_slug and body.category_slug.strip()
                    else None
                ),
            )
        )
    provenance = DiscoverProvenance(
        served_by=run.served_by,
        attempted=list(run.attempted),
        notes=list(run.notes),
        degraded=run.degraded,
        note=run.summary_note(),
    )
    return FeedbackDiscoverResponse(payloads=payloads, provenance=provenance)
