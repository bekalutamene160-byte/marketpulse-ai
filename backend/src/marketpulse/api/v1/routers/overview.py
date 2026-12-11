"""The business Overview dashboard API (final directive §9.6 / blueprint §13.2).

One authenticated, tenant-scoped GET that returns the business metrics the
Overview page needs — catalogue size, competitor register state, price-change
activity, alerts, freshest evidence, and top opportunities — from persisted
records only. Every number is a live database count with its freshness
timestamp; nothing is projected, sampled, or invented.

The Analyst's ``get_dashboard_overview`` tool answers the SAME totals for the
agent; this router serves the human dashboard and adds the per-section detail
rows (top opportunities, recent alerts, data freshness by surface) that a
page renders but an agent turn does not need.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import func, select

from marketpulse.api.deps import DbSessionDep, TenantContextDep
from marketpulse.infrastructure.db.models import (
    AlertORM,
    CompetitorORM,
    FeedbackThemeORM,
    OpportunityORM,
    ProductObservationORM,
    ProductORM,
    ReportORM,
    SourceORM,
    TrendSignalORM,
)
from marketpulse.infrastructure.db.session import set_tenant_context

router = APIRouter(tags=["overview"])


class FreshnessRow(BaseModel):
    surface: str
    rows: int
    last_collected_at: str | None
    freshness: str  # fresh | aging | stale | empty


class OverviewMetric(BaseModel):
    key: str
    label: str
    value: int
    detail: str


class OverviewResponse(BaseModel):
    generated_at: datetime
    metrics: list[OverviewMetric]
    competitor_states: dict[str, int]
    alerts_by_severity: dict[str, int]
    unread_alerts: int
    freshness: list[FreshnessRow]
    top_opportunities: list[dict[str, Any]]
    note: str


#: Freshness windows (hours) per surface — §9.5's states, simplified to the
#: dashboard's needs: fresh (inside window), aging (double), stale (beyond).
_FRESHNESS_WINDOWS: dict[str, tuple[float, str]] = {
    "product_observations": (48.0, "Product prices & availability"),
    "competitors": (168.0, "Competitor register"),
    "trend_signals": (168.0, "Global trend signals"),
    "customer_voice": (168.0, "Customer voice themes"),
    "reports": (720.0, "Saved reports"),
}


def _freshness(surface: str, rows: int, last_at: datetime | None, now: datetime) -> FreshnessRow:
    window, label = _FRESHNESS_WINDOWS.get(surface, (48.0, surface))
    # v9.7.6 hotfix (found live during the browser E2E walk): timestamps read
    # from TIMESTAMP WITHOUT TIME ZONE columns come back NAIVE while `now` is
    # aware — subtracting them raised TypeError and 500'd the whole Overview
    # once competitors/trends had rows. Normalize FIRST (a naive value is UTC
    # by convention in this codebase's writes), then branch.
    last_aware = (
        last_at if last_at is None or last_at.tzinfo is not None else last_at.replace(tzinfo=UTC)
    )
    if rows == 0 or last_aware is None:
        state = "empty"
    else:
        age_hours = (now - last_aware).total_seconds() / 3600
        if age_hours <= window:
            state = "fresh"
        elif age_hours <= window * 2:
            state = "aging"
        else:
            state = "stale"
    return FreshnessRow(
        surface=surface,
        rows=rows,
        last_collected_at=last_aware.isoformat(timespec="seconds") if last_aware else None,
        freshness=state,
    )


@router.get("/overview", response_model=OverviewResponse)
def overview(ctx: TenantContextDep, session: DbSessionDep) -> OverviewResponse:
    """The business dashboard snapshot — counts, states, freshness, top items."""
    set_tenant_context(session, ctx)
    org_id = ctx.organization_id
    now = datetime.now(tz=UTC)

    active_products = (
        session.scalar(
            select(func.count())
            .select_from(ProductORM)
            .where(
                ProductORM.organization_id == org_id,
                ProductORM.lifecycle_status == "active",
            )
        )
        or 0
    )
    competitors_total = (
        session.scalar(
            select(func.count())
            .select_from(CompetitorORM)
            .where(CompetitorORM.organization_id == org_id)
        )
        or 0
    )
    last_competitor_at = session.scalar(
        select(func.max(CompetitorORM.updated_at)).where(CompetitorORM.organization_id == org_id)
    )
    competitor_states = dict(
        session.execute(
            select(CompetitorORM.lifecycle, func.count())
            .where(CompetitorORM.organization_id == org_id)
            .group_by(CompetitorORM.lifecycle)
        ).all()
    )
    competitor_states = {k: int(v) for k, v in competitor_states.items()}
    sources_total = (
        session.scalar(
            select(func.count()).select_from(SourceORM).where(SourceORM.organization_id == org_id)
        )
        or 0
    )
    observations = (
        session.scalar(
            select(func.count())
            .select_from(ProductObservationORM)
            .where(ProductObservationORM.organization_id == org_id)
        )
        or 0
    )
    last_observation_at = session.scalar(
        select(func.max(ProductObservationORM.observed_at)).where(
            ProductObservationORM.organization_id == org_id
        )
    )
    trends_rows = (
        session.scalar(
            select(func.count())
            .select_from(TrendSignalORM)
            .where(TrendSignalORM.organization_id == org_id)
        )
        or 0
    )
    last_trend_at = session.scalar(
        select(func.max(TrendSignalORM.collected_at)).where(
            TrendSignalORM.organization_id == org_id
        )
    )
    themes_rows = (
        session.scalar(
            select(func.count())
            .select_from(FeedbackThemeORM)
            .where(FeedbackThemeORM.organization_id == org_id)
        )
        or 0
    )
    last_theme_at = session.scalar(
        select(func.max(FeedbackThemeORM.created_at)).where(
            FeedbackThemeORM.organization_id == org_id
        )
    )
    reports_rows = (
        session.scalar(
            select(func.count()).select_from(ReportORM).where(ReportORM.organization_id == org_id)
        )
        or 0
    )
    last_report_at = session.scalar(
        select(func.max(ReportORM.created_at)).where(ReportORM.organization_id == org_id)
    )
    alerts_by_severity_rows = session.execute(
        select(AlertORM.severity, func.count())
        .where(AlertORM.organization_id == org_id)
        .group_by(AlertORM.severity)
    ).all()
    alerts_by_severity = {str(k): int(v) for k, v in alerts_by_severity_rows}
    alerts_total = sum(alerts_by_severity.values())
    unread_alerts = (
        session.scalar(
            select(func.count())
            .select_from(AlertORM)
            .where(
                AlertORM.organization_id == org_id,
                AlertORM.status == "unread",
            )
        )
        or 0
    )
    monitored = int(competitor_states.get("monitored", 0))
    awaiting_review = int(competitor_states.get("candidate", 0))
    opportunities = (
        session.execute(
            select(OpportunityORM)
            .where(OpportunityORM.organization_id == org_id)
            .order_by(OpportunityORM.score.desc())
            .limit(5)
        )
        .scalars()
        .all()
    )
    top_opportunities = [
        {
            "id": str(row.id),
            "category_slug": row.category_slug,
            "score": float(row.score),
            "confidence": row.confidence,
            "status": row.status,
        }
        for row in opportunities
    ]

    return OverviewResponse(
        generated_at=now,
        metrics=[
            OverviewMetric(
                key="active_products",
                label="Active products",
                value=int(active_products),
                detail="Live catalogue rows in your workspace",
            ),
            OverviewMetric(
                key="monitored_competitors",
                label="Monitored competitors",
                value=monitored,
                detail=f"{competitors_total} registered; {awaiting_review} awaiting your review",
            ),
            OverviewMetric(
                key="observations",
                label="Recorded observations",
                value=int(observations),
                detail="Append-only evidence rows across all sources",
            ),
            OverviewMetric(
                key="alerts",
                label="Alerts (all time)",
                value=int(alerts_total),
                detail=f"{unread_alerts} unread in your notification center",
            ),
            OverviewMetric(
                key="connected_sources",
                label="Connected sources",
                value=int(sources_total),
                detail="Customer and competitor data connections",
            ),
            OverviewMetric(
                key="trend_signals",
                label="Trend signals",
                value=int(trends_rows),
                detail="Saved global attention/coverage observations",
            ),
        ],
        competitor_states=competitor_states,
        alerts_by_severity=alerts_by_severity,
        unread_alerts=int(unread_alerts),
        freshness=[
            _freshness("product_observations", int(observations), last_observation_at, now),
            _freshness("competitors", int(competitors_total), last_competitor_at, now),
            _freshness("trend_signals", int(trends_rows), last_trend_at, now),
            _freshness("customer_voice", int(themes_rows), last_theme_at, now),
            _freshness("reports", int(reports_rows), last_report_at, now),
        ],
        top_opportunities=top_opportunities,
        note=(
            "Every number is a live tenant-scoped database count with its "
            "freshness window — counts of recorded evidence, never claims about "
            "market share, sales, or completeness."
        ),
    )
