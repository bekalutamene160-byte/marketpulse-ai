"""Aggregates every v1 router under the /api/v1 prefix."""

from fastapi import APIRouter

from marketpulse.api.v1.routers import (
    admin,
    alerts,
    analyst,
    api_sources,
    audit_events,
    auth,
    categories,
    competitors,
    health,
    imports,
    insights,
    matching,
    members,
    opportunities,
    ops,
    organizations,
    overview,
    price_intelligence,
    products,
    reports,
    sources,
    trends,
    webhooks,
    workflows,
    workspaces,
)

api_router = APIRouter(prefix="/api/v1")
api_router.include_router(health.router)
api_router.include_router(auth.router)
api_router.include_router(organizations.router)
api_router.include_router(members.router)
api_router.include_router(workspaces.router)
api_router.include_router(categories.router)
api_router.include_router(sources.router)
api_router.include_router(competitors.router)
api_router.include_router(competitors.discovery_router)
api_router.include_router(matching.router)
api_router.include_router(alerts.router)
api_router.include_router(alerts.rules_router)
api_router.include_router(alerts.alerts_router)
api_router.include_router(alerts.prefs_router)
api_router.include_router(trends.router)
api_router.include_router(trends.feedback_router)
api_router.include_router(opportunities.router)
api_router.include_router(analyst.router)
api_router.include_router(insights.router)
api_router.include_router(matching.listings_router)
api_router.include_router(price_intelligence.router)
api_router.include_router(price_intelligence.products_router)
api_router.include_router(products.router)
api_router.include_router(imports.router)
api_router.include_router(audit_events.router)
api_router.include_router(workflows.router)
api_router.include_router(admin.router)
api_router.include_router(reports.router)
api_router.include_router(ops.router)
api_router.include_router(overview.router)
api_router.include_router(api_sources.router)
api_router.include_router(webhooks.router)
