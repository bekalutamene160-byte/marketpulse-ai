"""The analyst tool catalogue (Phase 12 read tools + Phase 13's write tool).

Infrastructure-side BY DESIGN (the architecture tests enforce this): the tools
compose the existing ORM models with tenant-scoped queries — the same pattern
as the Phase 11 inputs provider — and satisfy the application layer's
``AnalystToolCatalog`` protocol. The application/service layer never imports
SQLAlchemy or ORM models.

Thirteen tools — §11.3's twelve read tools plus Phase 13's
``create_report_draft`` (§11.3: "reversible internal write"). The read tools
are tenant-scoped queries over the EXISTING ORM models; the write tool goes
through the SAME ``ReportService`` the API uses (injected at the composition
root — the PydanticAIAnalyst-receives-the-gateway precedent), so a tool-created
report is validated, composed, persisted and audited exactly like an API-created
one. Each tool returns the honesty contract:

    {"results": [...], "citations": [...], "limitations": "...", "freshness": ...}

Row caps are enforced by the gateway budgets. The remaining §11.3
write/workflow tools (request_competitor_discovery, request_source_inspection,
propose_alert_rule) are NOT implemented — they belong to their owning phases
(discovery/inspection owner flows exist on the API) and the gateway refuses
their names regardless (injection boundary).
"""

from __future__ import annotations

import inspect
import uuid
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from marketpulse.config import Settings
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.analyst import AnalystError, sanitize_quote
from marketpulse.infrastructure.db.models.alert import AlertORM
from marketpulse.infrastructure.db.models.category import CategoryDefinitionORM
from marketpulse.infrastructure.db.models.collection_run import CollectionRunORM
from marketpulse.infrastructure.db.models.competitor import (
    CompetitorCategoryCoverageORM,
    CompetitorORM,
)
from marketpulse.infrastructure.db.models.opportunities import (
    OpportunityEvidenceORM,
    OpportunityORM,
    OpportunitySettingsORM,
)
from marketpulse.infrastructure.db.models.organization import OrganizationORM
from marketpulse.infrastructure.db.models.product import ProductORM
from marketpulse.infrastructure.db.models.product_observation import ProductObservationORM
from marketpulse.infrastructure.db.models.reports import ReportORM
from marketpulse.infrastructure.db.models.source import SourceORM
from marketpulse.infrastructure.db.models.trends import (
    FeedbackItemORM,
    FeedbackThemeORM,
    TrendSignalORM,
)
from marketpulse.infrastructure.discovery.registry import run_discovery

if TYPE_CHECKING:
    from marketpulse.application.services.reports import ReportService

_RECENT_DAYS = 90


def _citations(rows: list[dict[str, Any]], kind: str, id_key: str) -> list[dict[str, Any]]:
    """Build the citation list from result rows (FR-073)."""
    citations: list[dict[str, Any]] = []
    for row in rows:
        citations.append(
            {
                "entity_type": kind,
                "entity_id": str(row.get(id_key)),
                "label": sanitize_quote(str(row.get("label") or row.get(id_key))),
                "url": row.get("url"),
                "observed_at": str(row["observed_at"]) if row.get("observed_at") else None,
            }
        )
    return citations


class SqlAlchemyAnalystToolCatalog:
    """The executor registry behind the Tool Gateway (§11.3's catalogue)."""

    #: per-tool argument bounds (name -> {arg -> max chars}); the gateway validates.
    _LIMITS: dict[str, dict[str, int]] = {
        "get_workspace_context": {},
        "get_dashboard_overview": {},
        "list_connected_sources": {},
        "list_monitoring_runs": {},
        "list_reports": {},
        "get_report_details": {"report_id": 64},
        "search_catalogue": {"query": 200, "category_slug": 64},
        "get_product_history": {"product_id": 64},
        "compare_product_prices": {"product_id": 64},
        "analyze_competitor": {"competitor_name": 160},
        "list_competitors": {},
        "get_discovery_candidates": {},
        "get_source_health": {},
        "analyze_customer_feedback": {"category_slug": 64},
        "search_global_trends": {"topic_query": 120},
        "calculate_opportunities": {},
        "get_opportunity_details": {"opportunity_id": 64},
        "get_recent_alerts": {},
        # Phase 13's §11.3 write tool (reversible internal write): a report KIND
        # and a title; the composer owns every other decision server-side.
        "create_report_draft": {"report_kind": 40, "title": 200},
        # v8.2 external discovery: the same FREE keyless chains the discover
        # routes use, exposed as read-only tools through the audited gateway.
        "search_web": {"query": 200},
        "search_complaints": {"query": 200},
        "search_trend_news": {"query": 120},
    }

    def __init__(
        self,
        session: Session,
        *,
        reports: ReportService | None = None,
        settings: Settings | None = None,
    ) -> None:
        self._session = session
        self._reports = reports
        self._settings = settings

    # --- the registry the gateway checks against -------------------------------

    def known_tools(self) -> frozenset[str]:
        return frozenset(self._LIMITS)

    def arg_limits(self, name: str) -> dict[str, int]:
        return dict(self._LIMITS.get(name, {}))

    # --- execution ---------------------------------------------------------------

    def execute(
        self,
        org_id: uuid.UUID,
        name: str,
        arguments: Mapping[str, Any],
        *,
        ctx: TenantContext | None = None,
    ) -> dict[str, Any]:
        handler: Callable[..., dict[str, Any]] | None = getattr(self, f"_tool_{name}", None)
        if handler is None:
            raise AnalystError(f"tool {name!r} has no executor")
        # Handlers declare whether they need the authenticated context (the
        # Phase 13 write tool does; the read tools do not).
        kwargs: dict[str, Any] = {}
        if "ctx" in inspect.signature(handler).parameters:
            kwargs["ctx"] = ctx
        return handler(org_id, arguments, **kwargs)

    # --- the twelve tools ---------------------------------------------------------

    def _tool_get_workspace_context(
        self, org_id: uuid.UUID, arguments: Mapping[str, Any]
    ) -> dict[str, Any]:
        org = self._session.get(OrganizationORM, org_id)
        categories = self._session.execute(
            select(CategoryDefinitionORM.slug, CategoryDefinitionORM.display_name).where(
                CategoryDefinitionORM.organization_id == org_id
            )
        ).all()
        settings = self._session.execute(
            select(OpportunitySettingsORM).where(OpportunitySettingsORM.organization_id == org_id)
        ).scalar_one_or_none()
        sources = int(
            self._session.execute(
                select(func.count())
                .select_from(SourceORM)
                .where(SourceORM.organization_id == org_id)
            ).scalar_one()
        )
        results = [
            {
                "id": str(org_id),
                "label": org.display_name if org is not None else "workspace configuration",
                "market": org.default_market if org is not None else None,
                "base_currency": org.base_currency if org is not None else None,
                "categories": [row.slug for row in categories],
                "fit_categories": [f.get("slug") for f in (settings.fit_categories or [])]
                if settings is not None
                else [],
                "connected_sources": sources,
                "observed_at": str(org.updated_at) if org is not None else None,
            }
        ]
        return {
            "results": results,
            "citations": _citations(results, "workspace", "id"),
            "limitations": (
                "Workspace configuration as stored; business fit comes from the owner's "
                "opportunity settings."
            ),
        }

    def _tool_get_dashboard_overview(
        self, org_id: uuid.UUID, arguments: Mapping[str, Any]
    ) -> dict[str, Any]:
        """Read real dashboard counts for this tenant; never synthesize missing values."""
        org = self._session.get(OrganizationORM, org_id)
        counts_row = self._session.execute(
            select(
                select(func.count())
                .select_from(ProductORM)
                .where(
                    ProductORM.organization_id == org_id,
                    ProductORM.lifecycle_status == "active",
                )
                .scalar_subquery()
                .label("active_products"),
                select(func.count())
                .select_from(CompetitorORM)
                .where(CompetitorORM.organization_id == org_id)
                .scalar_subquery()
                .label("competitors"),
                select(func.count())
                .select_from(SourceORM)
                .where(SourceORM.organization_id == org_id)
                .scalar_subquery()
                .label("connected_sources"),
                select(func.count())
                .select_from(ProductObservationORM)
                .where(ProductObservationORM.organization_id == org_id)
                .scalar_subquery()
                .label("product_observations"),
                select(func.count())
                .select_from(OpportunityORM)
                .where(OpportunityORM.organization_id == org_id)
                .scalar_subquery()
                .label("opportunities"),
                select(func.count())
                .select_from(AlertORM)
                .where(AlertORM.organization_id == org_id)
                .scalar_subquery()
                .label("alerts"),
                select(func.count())
                .select_from(TrendSignalORM)
                .where(TrendSignalORM.organization_id == org_id)
                .scalar_subquery()
                .label("trend_signals"),
                select(func.count())
                .select_from(FeedbackItemORM)
                .where(FeedbackItemORM.organization_id == org_id)
                .scalar_subquery()
                .label("feedback_items"),
                select(func.count())
                .select_from(FeedbackThemeORM)
                .where(FeedbackThemeORM.organization_id == org_id)
                .scalar_subquery()
                .label("feedback_themes"),
                select(func.count())
                .select_from(CollectionRunORM)
                .where(CollectionRunORM.organization_id == org_id)
                .scalar_subquery()
                .label("collection_runs"),
                select(func.count())
                .select_from(ReportORM)
                .where(ReportORM.organization_id == org_id)
                .scalar_subquery()
                .label("reports"),
            )
        ).one()
        counts = {
            key: int(getattr(counts_row, key) or 0)
            for key in (
                "active_products",
                "competitors",
                "connected_sources",
                "product_observations",
                "opportunities",
                "alerts",
                "trend_signals",
                "feedback_items",
                "feedback_themes",
                "collection_runs",
                "reports",
            )
        }
        result = {
            "id": str(org_id),
            "label": org.display_name if org is not None else "workspace overview",
            "market": org.default_market if org is not None else None,
            "currency": org.base_currency if org is not None else None,
            **counts,
            "observed_at": (
                org.updated_at.isoformat(timespec="seconds") if org and org.updated_at else None
            ),
        }
        return {
            "results": [result],
            "citations": _citations([result], "workspace", "id"),
            "limitations": (
                "Counts are live tenant-scoped database totals. They do not measure market share, "
                "sales, revenue, or collection completeness. Totals are all-time counts, "
                "not activity-period metrics."
            ),
        }

    def _tool_list_connected_sources(
        self, org_id: uuid.UUID, arguments: Mapping[str, Any]
    ) -> dict[str, Any]:
        rows = (
            self._session.execute(
                select(SourceORM)
                .where(SourceORM.organization_id == org_id)
                .order_by(SourceORM.updated_at.desc())
                .limit(50)
            )
            .scalars()
            .all()
        )
        results = [
            {
                "id": str(row.id),
                "label": row.name,
                "source_type": row.source_type,
                "status": row.status,
                "source_url": row.source_url,
                "url": row.source_url,
                "is_customer_owned": row.is_customer_owned,
                "last_attempt_at": (
                    row.last_sync_at.isoformat(timespec="seconds") if row.last_sync_at else None
                ),
                "last_success_at": (
                    row.last_sync_ok_at.isoformat(timespec="seconds")
                    if row.last_sync_ok_at
                    else None
                ),
                "next_sync_at": (
                    row.next_sync_at.isoformat(timespec="seconds") if row.next_sync_at else None
                ),
                "failure_streak": row.sync_failure_streak,
                "last_error_code": row.last_sync_error_code,
                "observed_at": (
                    row.updated_at.isoformat(timespec="seconds") if row.updated_at else None
                ),
            }
            for row in rows
        ]
        return {
            "results": results,
            "citations": _citations(results, "source", "id"),
            "limitations": (
                "Latest 50 connected sources. Last attempt and last successful sync "
                "are separate fields."
            ),
        }

    def _tool_list_monitoring_runs(
        self, org_id: uuid.UUID, arguments: Mapping[str, Any]
    ) -> dict[str, Any]:
        rows = self._session.execute(
            select(CollectionRunORM, SourceORM.name, SourceORM.source_url)
            .join(SourceORM, SourceORM.id == CollectionRunORM.source_id)
            .where(
                CollectionRunORM.organization_id == org_id,
                SourceORM.organization_id == org_id,
            )
            .order_by(CollectionRunORM.started_at.desc())
            .limit(50)
        ).all()
        results = [
            {
                "id": str(run.id),
                "label": f"{source_name} · {run.run_type}",
                "source_name": source_name,
                "source_url": source_url,
                "url": source_url,
                "run_type": run.run_type,
                "status": run.status,
                "attempt": run.attempt,
                "records_seen": run.records_seen,
                "records_accepted": run.records_accepted,
                "records_rejected": run.records_rejected,
                "error_classification": run.error_classification,
                "started_at": (
                    run.started_at.isoformat(timespec="seconds") if run.started_at else None
                ),
                "finished_at": (
                    run.finished_at.isoformat(timespec="seconds") if run.finished_at else None
                ),
                "observed_at": (
                    run.started_at.isoformat(timespec="seconds") if run.started_at else None
                ),
            }
            for run, source_name, source_url in rows
        ]
        return {
            "results": results,
            "citations": _citations(results, "collection_run", "id"),
            "limitations": (
                "Latest 50 persisted source collection runs; queued background workflow "
                "runs are not included."
            ),
        }

    def _tool_list_reports(self, org_id: uuid.UUID, arguments: Mapping[str, Any]) -> dict[str, Any]:
        rows = (
            self._session.execute(
                select(ReportORM)
                .where(ReportORM.organization_id == org_id)
                .order_by(ReportORM.generated_at.desc())
                .limit(30)
            )
            .scalars()
            .all()
        )
        results = [
            {
                "id": str(row.id),
                "label": row.title,
                "kind": row.kind,
                "status": row.status,
                "report_version": row.report_version,
                "section_count": len(row.sections or []),
                "citation_count": len(row.citations or []),
                "limitations": row.limitations,
                "observed_at": (
                    row.generated_at.isoformat(timespec="seconds") if row.generated_at else None
                ),
            }
            for row in rows
        ]
        return {
            "results": results,
            "citations": _citations(results, "report", "id"),
            "limitations": (
                "Latest 30 persisted report snapshots. A report reflects its "
                "generation-time evidence, not automatically refreshed live data."
            ),
        }

    def _tool_get_report_details(
        self, org_id: uuid.UUID, arguments: Mapping[str, Any]
    ) -> dict[str, Any]:
        """Read one saved report snapshot and its original source references."""
        raw_report_id = str(arguments.get("report_id") or "").strip()
        try:
            report_id = uuid.UUID(raw_report_id)
        except ValueError:
            return {
                "results": [],
                "citations": [],
                "limitations": "A valid report UUID is required to open a saved report.",
            }
        report = self._session.execute(
            select(ReportORM).where(
                ReportORM.id == report_id,
                ReportORM.organization_id == org_id,
            )
        ).scalar_one_or_none()
        if report is None:
            return {
                "results": [],
                "citations": [],
                "limitations": (
                    "The report does not exist in this workspace or is no longer available."
                ),
            }
        sections: list[dict[str, Any]] = []
        for section in (report.sections or [])[:20]:
            if not isinstance(section, dict):
                continue
            rows = section.get("rows", [])
            sections.append(
                {
                    "title": str(section.get("title") or "Untitled section")[:200],
                    "notes": str(section.get("notes") or "")[:1000],
                    "rows": rows[:30] if isinstance(rows, list) else [],
                    "rows_truncated": max(0, len(rows) - 30) if isinstance(rows, list) else 0,
                }
            )
        result = {
            "id": str(report.id),
            "label": report.title,
            "kind": report.kind,
            "status": report.status,
            "report_version": report.report_version,
            "params": report.params or {},
            "sections": sections,
            "citations": (report.citations or [])[:100],
            "limitations": report.limitations,
            "observed_at": (
                report.generated_at.isoformat(timespec="seconds") if report.generated_at else None
            ),
        }
        citations = _citations([result], "report", "id")
        for item in (report.citations or [])[:100]:
            if not isinstance(item, dict):
                continue
            entity_type = item.get("entity_type")
            entity_id = item.get("entity_id")
            if not isinstance(entity_type, str) or not isinstance(entity_id, str):
                continue
            citations.append(
                {
                    "entity_type": entity_type,
                    "entity_id": entity_id,
                    "label": sanitize_quote(str(item.get("label") or entity_id)),
                    "url": item.get("url") if isinstance(item.get("url"), str) else None,
                    "observed_at": item.get("observed_at"),
                }
            )
        return {
            "results": [result],
            "citations": citations,
            "limitations": (
                "This is the persisted generation-time report snapshot. It is not "
                "recomputed against live data; original evidence references are preserved."
            ),
        }

    def _tool_search_catalogue(
        self, org_id: uuid.UUID, arguments: Mapping[str, Any]
    ) -> dict[str, Any]:
        stmt = (
            select(ProductORM, CategoryDefinitionORM.slug)
            .join(CategoryDefinitionORM, ProductORM.category_id == CategoryDefinitionORM.id)
            .where(
                ProductORM.organization_id == org_id,
                ProductORM.lifecycle_status == "active",
            )
            .limit(50)
        )
        query = str(arguments.get("query") or "").strip()
        if query:
            stmt = stmt.where(ProductORM.display_name.ilike(f"%{query}%"))
        slug = str(arguments.get("category_slug") or "").strip()
        if slug:
            stmt = stmt.where(CategoryDefinitionORM.slug == slug)
        rows = self._session.execute(stmt).all()
        results = [
            {
                "id": str(product.id),
                "label": product.display_name,
                "url": product.canonical_url,
                "brand": product.brand,
                "category_slug": slug_value,
                "current_price": float(product.current_price)
                if product.current_price is not None
                else None,
                "current_currency": product.current_currency,
                "current_availability": product.current_availability,
                "observed_at": str(product.last_observed_at) if product.last_observed_at else None,
            }
            for product, slug_value in rows
        ]
        return {
            "results": results,
            "citations": _citations(results, "product", "id"),
            "limitations": (
                "Only the customer's own active catalogue rows; no competitor prices here."
            ),
        }

    def _tool_get_product_history(
        self, org_id: uuid.UUID, arguments: Mapping[str, Any]
    ) -> dict[str, Any]:
        raw_id = str(arguments.get("product_id") or "")
        try:
            product_id = uuid.UUID(raw_id)
        except ValueError as error:
            raise AnalystError("product_id must be a UUID") from error
        rows = (
            self._session.execute(
                select(ProductObservationORM)
                .where(
                    ProductObservationORM.organization_id == org_id,
                    ProductObservationORM.product_id == product_id,
                )
                .order_by(ProductObservationORM.observed_at.desc())
                .limit(50)
            )
            .scalars()
            .all()
        )
        results = [
            {
                "id": str(row.id),
                "observed_at": str(row.observed_at),
                "price": float(row.price) if row.price is not None else None,
                "currency": row.currency,
                "availability": row.availability,
                "url": row.source_url,
                "label": f"observation {row.id}",
            }
            for row in rows
        ]
        return {
            "results": results,
            "citations": _citations(results, "observation", "id"),
            "limitations": (
                "Append-only observations (most recent first); availability strings are "
                "the source's public text, not stock counts."
            ),
        }

    def _tool_compare_product_prices(
        self, org_id: uuid.UUID, arguments: Mapping[str, Any]
    ) -> dict[str, Any]:
        raw_id = str(arguments.get("product_id") or "")
        try:
            product_id = uuid.UUID(raw_id)
        except ValueError as error:
            raise AnalystError("product_id must be a UUID") from error
        cutoff = datetime.now(UTC) - timedelta(days=_RECENT_DAYS)
        rows = self._session.execute(
            select(
                ProductObservationORM.source_id,
                ProductObservationORM.price,
                ProductObservationORM.currency,
                ProductObservationORM.availability,
                ProductObservationORM.observed_at,
                ProductObservationORM.source_url,
            )
            .where(
                ProductObservationORM.organization_id == org_id,
                ProductObservationORM.product_id == product_id,
                ProductObservationORM.observed_at >= cutoff,
                ProductObservationORM.price.is_not(None),
            )
            .order_by(ProductObservationORM.observed_at.desc())
            .limit(100)
        ).all()
        # one row per source: the most recent observation in the window
        seen: set[uuid.UUID] = set()
        results: list[dict[str, Any]] = []
        for source_id, price, currency, availability, observed_at, url in rows:
            if source_id in seen:
                continue
            seen.add(source_id)
            results.append(
                {
                    "id": str(source_id),
                    "label": f"source {source_id}",
                    "price": float(price) if isinstance(price, Decimal) else price,
                    "currency": currency,
                    "availability": availability,
                    "observed_at": str(observed_at),
                    "url": url,
                }
            )
        return {
            "results": results,
            "citations": _citations(results, "observation", "id"),
            "limitations": (
                "Most recent observation per source within 90 days; no margin/cost data "
                "exists, so no profitability is implied."
            ),
        }

    def _tool_analyze_competitor(
        self, org_id: uuid.UUID, arguments: Mapping[str, Any]
    ) -> dict[str, Any]:
        name = str(arguments.get("competitor_name") or "").strip()
        if not name:
            raise AnalystError("competitor_name is required")
        competitor = self._session.execute(
            select(CompetitorORM)
            .where(
                CompetitorORM.organization_id == org_id,
                CompetitorORM.name.ilike(name),
            )
            .limit(1)
        ).scalar_one_or_none()
        if competitor is None:
            return {
                "results": [],
                "citations": [],
                "limitations": f"No approved competitor named {name!r} is registered.",
            }
        coverage = (
            self._session.execute(
                select(CompetitorCategoryCoverageORM).where(
                    CompetitorCategoryCoverageORM.organization_id == org_id,
                    CompetitorCategoryCoverageORM.competitor_id == competitor.id,
                )
            )
            .scalars()
            .all()
        )
        results = [
            {
                "id": str(competitor.id),
                "label": competitor.name,
                "url": competitor.canonical_url,
                "lifecycle": competitor.lifecycle,
                "market": competitor.market,
                "category_coverage": [
                    {
                        "category_slug": row.category_slug,
                        "status": row.status,
                        "confidence": row.confidence,
                    }
                    for row in coverage
                ],
                "observed_at": str(competitor.updated_at),
            }
        ]
        return {
            "results": results,
            "citations": _citations(results, "competitor", "id"),
            "limitations": (
                "Competitor status and category coverage as verified by the discovery "
                "workflow; coverage is presence evidence, not assortment depth."
            ),
        }

    def _tool_list_competitors(
        self, org_id: uuid.UUID, arguments: Mapping[str, Any]
    ) -> dict[str, Any]:
        competitors = (
            self._session.execute(
                select(CompetitorORM)
                .where(CompetitorORM.organization_id == org_id)
                .order_by(CompetitorORM.name.asc())
                .limit(100)
            )
            .scalars()
            .all()
        )
        competitor_ids = [row.id for row in competitors]
        coverage_rows = (
            self._session.execute(
                select(CompetitorCategoryCoverageORM).where(
                    CompetitorCategoryCoverageORM.organization_id == org_id,
                    CompetitorCategoryCoverageORM.competitor_id.in_(competitor_ids),
                )
            )
            .scalars()
            .all()
            if competitor_ids
            else []
        )
        coverage_by_competitor: dict[uuid.UUID, list[dict[str, Any]]] = {}
        for coverage in coverage_rows:
            coverage_by_competitor.setdefault(coverage.competitor_id, []).append(
                {
                    "category_slug": coverage.category_slug,
                    "status": coverage.status,
                    "confidence": coverage.confidence,
                    "verified_at": str(coverage.verified_at) if coverage.verified_at else None,
                }
            )
        results = [
            {
                "id": str(row.id),
                "label": row.name,
                "url": row.canonical_url,
                "market": row.market,
                "lifecycle": row.lifecycle,
                "classification": row.classification,
                "origin": row.origin,
                "category_coverage": coverage_by_competitor.get(row.id, []),
                "verified_at": str(row.verified_at) if row.verified_at else None,
                "observed_at": str(row.updated_at),
            }
            for row in competitors
        ]
        return {
            "results": results,
            "citations": _citations(results, "competitor", "id"),
            "limitations": (
                "Only registered workspace competitor records are listed. Candidate and "
                "verified lifecycle states require owner review; this register does not "
                "prove product-level assortment, prices, availability, market share, or sales."
            ),
        }

    def _tool_get_discovery_candidates(
        self, org_id: uuid.UUID, arguments: Mapping[str, Any]
    ) -> dict[str, Any]:
        rows = (
            self._session.execute(
                select(CompetitorORM)
                .where(
                    CompetitorORM.organization_id == org_id,
                    CompetitorORM.lifecycle == "candidate",
                )
                .order_by(CompetitorORM.created_at.desc())
                .limit(50)
            )
            .scalars()
            .all()
        )
        results = [
            {
                "id": str(row.id),
                "label": row.name,
                "url": row.canonical_url,
                "classification": row.classification,
                "origin": row.origin,
                "observed_at": str(row.created_at),
            }
            for row in rows
        ]
        return {
            "results": results,
            "citations": _citations(results, "competitor", "id"),
            "limitations": (
                "Discovery candidates await owner approval (ADR-010); the agent cannot "
                "approve them."
            ),
        }

    def _tool_get_source_health(
        self, org_id: uuid.UUID, arguments: Mapping[str, Any]
    ) -> dict[str, Any]:
        rows = (
            self._session.execute(
                select(SourceORM)
                .where(SourceORM.organization_id == org_id)
                .order_by(SourceORM.created_at.desc())
                .limit(50)
            )
            .scalars()
            .all()
        )
        results = [
            {
                "id": str(row.id),
                "label": row.name,
                "url": row.source_url,
                "source_type": row.source_type,
                "customer_owned": row.is_customer_owned,
                "status": row.status,
                "last_sync_ok_at": str(row.last_sync_ok_at) if row.last_sync_ok_at else None,
                "failure_streak": row.sync_failure_streak,
                "observed_at": str(row.updated_at),
            }
            for row in rows
        ]
        return {
            "results": results,
            "citations": _citations(results, "source", "id"),
            "limitations": (
                "Sync health as recorded by the scheduler; a missing last_sync_ok_at means "
                "the source has never completed a sync."
            ),
        }

    def _tool_analyze_customer_feedback(
        self, org_id: uuid.UUID, arguments: Mapping[str, Any]
    ) -> dict[str, Any]:
        slug = str(arguments.get("category_slug") or "").strip()
        stmt = (
            select(FeedbackThemeORM)
            .where(FeedbackThemeORM.organization_id == org_id)
            .order_by(FeedbackThemeORM.created_at.desc())
            .limit(50)
        )
        if slug:
            stmt = stmt.where(FeedbackThemeORM.category_slug == slug)
        rows = self._session.execute(stmt).scalars().all()
        evidence_ids_by_theme: dict[uuid.UUID, list[uuid.UUID]] = {}
        all_evidence_ids: set[uuid.UUID] = set()
        for theme in rows:
            parsed_ids: list[uuid.UUID] = []
            for raw_id in (theme.evidence_item_ids or [])[:20]:
                try:
                    parsed_id = uuid.UUID(str(raw_id))
                except (TypeError, ValueError):
                    continue
                parsed_ids.append(parsed_id)
                all_evidence_ids.add(parsed_id)
            evidence_ids_by_theme[theme.id] = parsed_ids
        evidence_rows = (
            self._session.execute(
                select(FeedbackItemORM)
                .where(
                    FeedbackItemORM.organization_id == org_id,
                    FeedbackItemORM.id.in_(all_evidence_ids),
                )
                .order_by(FeedbackItemORM.published_at.desc())
                .limit(min(len(all_evidence_ids), 1000))
            )
            .scalars()
            .all()
            if all_evidence_ids
            else []
        )
        evidence_by_id = {item.id: item for item in evidence_rows}
        results: list[dict[str, Any]] = []
        citations: list[dict[str, Any]] = []
        for row in rows:
            linked_items = [
                evidence_by_id[item_id]
                for item_id in evidence_ids_by_theme.get(row.id, [])
                if item_id in evidence_by_id
            ][:20]
            evidence_sources = [
                {
                    "id": str(item.id),
                    "source_name": item.source_name,
                    "source_url": item.source_url,
                    "url": item.source_url,
                    "published_at": str(item.published_at),
                }
                for item in linked_items
            ]
            results.append(
                {
                    "id": str(row.id),
                    "label": row.theme,
                    "category_slug": row.category_slug,
                    "stance": row.stance,
                    "sample_size": int(row.sample_size),
                    "evidence_sources": evidence_sources,
                    "observed_at": str(row.created_at),
                }
            )
            citations.extend(_citations(evidence_sources, "feedback_item", "id"))
            # The derived theme itself remains citable; its URL is the first
            # underlying source, never a URL invented by the language model.
            theme_citation = _citations(
                [
                    {
                        "id": str(row.id),
                        "label": row.theme,
                        "url": evidence_sources[0]["source_url"] if evidence_sources else None,
                        "observed_at": str(row.created_at),
                    }
                ],
                "theme",
                "id",
            )
            citations.extend(theme_citation)
        return {
            "results": results,
            "citations": citations,
            "limitations": (
                "Derived interpretations from public feedback (not representative surveys); "
                "sample sizes label every theme. Evidence links point to the underlying "
                "feedback items when the original source URL was retained."
            ),
        }

    def _tool_search_global_trends(
        self, org_id: uuid.UUID, arguments: Mapping[str, Any]
    ) -> dict[str, Any]:
        topic_query = str(arguments.get("topic_query") or "").strip()
        stmt = (
            select(TrendSignalORM)
            .where(TrendSignalORM.organization_id == org_id)
            .order_by(TrendSignalORM.collected_at.desc())
            .limit(50)
        )
        if topic_query:
            stmt = stmt.where(TrendSignalORM.topic.ilike(f"%{topic_query}%"))
        rows = self._session.execute(stmt).scalars().all()
        results = [
            {
                "id": str(row.id),
                "label": row.topic,
                "url": row.source_url,
                "topic": row.topic,
                "geography": row.geography,
                "value": float(row.value),
                "measure": row.measure,
                "unit": row.unit,
                "source_name": row.source_name,
                "methodology": row.methodology,
                "limitations": row.limitations,
                "sample_metadata": row.sample_metadata,
                "is_small_sample": row.is_small_sample,
                "observed_at": str(row.collected_at),
            }
            for row in rows
        ]
        return {
            "results": results,
            "citations": _citations(results, "trend", "id"),
            "limitations": (
                "Saved trend observations retain their own measure and unit. Search interest "
                "and news coverage are not interchangeable; neither is sales or proof "
                "of local demand."
            ),
        }

    def _tool_calculate_opportunities(
        self, org_id: uuid.UUID, arguments: Mapping[str, Any]
    ) -> dict[str, Any]:
        rows = (
            self._session.execute(
                select(OpportunityORM)
                .where(OpportunityORM.organization_id == org_id)
                .order_by(OpportunityORM.score.desc())
                .limit(50)
            )
            .scalars()
            .all()
        )
        results = [
            {
                "id": str(row.id),
                "label": f"{row.display_name} ({row.category_slug})",
                "category_slug": row.category_slug,
                "score": float(row.score),
                "confidence": float(row.confidence),
                "status": row.status,
                "score_version": row.score_version,
                "observed_at": str(row.updated_at),
            }
            for row in rows
        ]
        return {
            "results": results,
            "citations": _citations(results, "opportunity", "id"),
            "limitations": (
                "Stored opportunity candidates (the owner runs Refresh to re-score; the "
                "agent reads, it does not re-score). No profitability is claimed anywhere."
            ),
        }

    def _tool_get_opportunity_details(
        self, org_id: uuid.UUID, arguments: Mapping[str, Any]
    ) -> dict[str, Any]:
        raw_id = str(arguments.get("opportunity_id") or "")
        try:
            opportunity_id = uuid.UUID(raw_id)
        except ValueError as error:
            raise AnalystError("opportunity_id must be a UUID") from error
        row = self._session.execute(
            select(OpportunityORM).where(
                OpportunityORM.organization_id == org_id,
                OpportunityORM.id == opportunity_id,
            )
        ).scalar_one_or_none()
        if row is None:
            return {
                "results": [],
                "citations": [],
                "limitations": "No opportunity with that id in this workspace.",
            }
        evidence = (
            self._session.execute(
                select(OpportunityEvidenceORM).where(
                    OpportunityEvidenceORM.organization_id == org_id,
                    OpportunityEvidenceORM.opportunity_id == row.id,
                )
            )
            .scalars()
            .all()
        )
        results = [
            {
                "id": str(row.id),
                "label": f"{row.display_name} ({row.category_slug})",
                "category_slug": row.category_slug,
                "score": float(row.score),
                "confidence": float(row.confidence),
                "status": row.status,
                "score_version": row.score_version,
                "why": row.why,
                "assumptions": row.assumptions,
                "limitations": row.limitations,
                "validate_next": row.validate_next,
                "factor_breakdown": list(row.factor_breakdown or []),
                "evidence": [
                    {
                        "id": str(item.id),
                        "kind": item.kind,
                        "source_type": item.source_type,
                        "ref": dict(item.ref or {}),
                        "summary": item.summary,
                    }
                    for item in evidence
                ],
                "observed_at": str(row.updated_at),
            }
        ]
        citations = _citations(results, "opportunity", "id")
        for evidence_row in evidence:
            ref = dict(evidence_row.ref or {})
            if evidence_row.source_type == "trend_signal":
                source_url = ref.get("source_url")
                citations.append(
                    {
                        "entity_type": "trend",
                        "entity_id": str(ref.get("id") or evidence_row.id),
                        "label": sanitize_quote(str(ref.get("topic") or evidence_row.summary)),
                        "url": source_url if isinstance(source_url, str) else None,
                        "observed_at": ref.get("collected_at"),
                    }
                )
            if evidence_row.source_type == "feedback_theme":
                for source in ref.get("evidence_items", []):
                    if not isinstance(source, dict) or not isinstance(source.get("id"), str):
                        continue
                    source_url = source.get("source_url")
                    citations.append(
                        {
                            "entity_type": "feedback_item",
                            "entity_id": source["id"],
                            "label": sanitize_quote(
                                str(source.get("source_name") or evidence_row.summary)
                            ),
                            "url": source_url if isinstance(source_url, str) else None,
                            "observed_at": source.get("published_at"),
                        }
                    )
        return {
            "results": results,
            "citations": citations,
            "limitations": str(row.limitations),
        }

    def _tool_get_recent_alerts(
        self, org_id: uuid.UUID, arguments: Mapping[str, Any]
    ) -> dict[str, Any]:
        rows = (
            self._session.execute(
                select(AlertORM)
                .where(AlertORM.organization_id == org_id)
                .order_by(AlertORM.created_at.desc())
                .limit(50)
            )
            .scalars()
            .all()
        )
        results = [
            {
                "id": str(row.id),
                "label": sanitize_quote(row.title),
                "rule_type": row.rule_type,
                "severity": row.severity,
                "status": row.status,
                "entity_type": row.entity_type,
                "entity_id": str(row.entity_id) if row.entity_id else None,
                "url": (row.evidence.get("source_url") if isinstance(row.evidence, dict) else None),
                "observed_at": str(row.created_at),
            }
            for row in rows
        ]
        return {
            "results": results,
            "citations": _citations(results, "alert", "id"),
            "limitations": (
                "Alert history as recorded by the alert engine; acknowledged/resolved "
                "states are owner actions."
            ),
        }

    # --- the Phase 13 write tool (§11.3: reversible internal write) ---------------

    _REPORT_KINDS = (
        "market_snapshot",
        "price_position",
        "competitor_overview",
        "opportunity_review",
    )

    def _tool_create_report_draft(
        self,
        org_id: uuid.UUID,
        arguments: Mapping[str, Any],
        *,
        ctx: TenantContext | None = None,
    ) -> dict[str, Any]:
        """Create a persisted report draft through the SAME service as the API.

        The gateway passes the authenticated context (real actor, real audit);
        kind/title validation, deterministic composition, persistence and the
        ``report.generated`` audit record all live in ``ReportService.generate``
        — the tool path can never bypass them. A missing composer is an honest
        refusal, never a pretend write.
        """
        if ctx is None:
            raise AnalystError("create_report_draft requires the authenticated context")
        if self._reports is None:
            raise AnalystError("the report composer is not configured")
        kind = str(arguments.get("report_kind") or "").strip()
        if kind not in self._REPORT_KINDS:
            raise AnalystError(f"report_kind must be one of: {', '.join(self._REPORT_KINDS)}")
        title = str(arguments.get("title") or "").strip() or f"{kind.replace('_', ' ')} report"
        snapshot, created = self._reports.generate(ctx, kind=kind, title=title)
        results = [
            {
                "id": str(snapshot.id),
                "label": snapshot.title,
                "kind": snapshot.kind,
                "report_version": snapshot.report_version,
                "sections": len(snapshot.sections),
                "created": created,
                "observed_at": snapshot.generated_at.isoformat(timespec="seconds"),
            }
        ]
        return {
            "results": results,
            "citations": [
                {
                    "entity_type": "report",
                    "entity_id": str(snapshot.id),
                    "label": snapshot.title,
                    "url": None,
                    "observed_at": snapshot.generated_at.isoformat(timespec="seconds"),
                }
            ],
            "limitations": (
                "The draft stores evidence-backed sections and its limitations text; "
                "exports render the STORED snapshot. Deleting it is the owner's undo."
            ),
        }

    # --- v8.2: external discovery tools (read-only, audited by the gateway) ---

    def _tool_search_web(self, org_id: uuid.UUID, arguments: Mapping[str, Any]) -> dict[str, Any]:
        """Free web search (real-engine chain + real-page scraping)."""
        if self._settings is None:
            raise AnalystError("external discovery is not configured (no settings bound)")
        query = str(arguments.get("query") or "").strip()
        run = run_discovery(self._settings, "web", query, limit=8)
        results = [
            {
                "id": i.external_ref or i.url,
                "title": i.title,
                "label": i.title,
                "url": i.url,
                "snippet": i.snippet,
                "source": i.source_name,
                "observed_at": i.published_at.isoformat() if i.published_at else None,
                # v8.3: the scraped real-page snapshot (title/site/prices)
                # when the fetch succeeded — cite real page content.
                **({"scraped": i.extra["scraped"]} if i.extra.get("scraped") else {}),
            }
            for i in run.items
        ]
        return {
            "results": results,
            "citations": _citations(results, "web_result", "id"),
            "served_by": run.served_by,
            "searched": list(run.notes),
            "limitations": (
                "Public search results are discovery leads, not proof of product availability, "
                "local demand, or sales. Open the original publisher page to verify context."
            ),
        }

    def _tool_search_complaints(
        self, org_id: uuid.UUID, arguments: Mapping[str, Any]
    ) -> dict[str, Any]:
        """Free public-forum search (Reddit → Hacker News fallback chain)."""
        if self._settings is None:
            raise AnalystError("external discovery is not configured (no settings bound)")
        query = str(arguments.get("query") or "").strip()
        run = run_discovery(self._settings, "complaints", query, limit=8)
        results = [
            {
                "id": i.external_ref or i.url,
                "title": i.title,
                "label": i.title,
                "url": i.url,
                "snippet": i.snippet,
                "source": i.source_name,
                "external_ref": i.external_ref,
                "observed_at": i.published_at.isoformat() if i.published_at else None,
            }
            for i in run.items
        ]
        return {
            "results": results,
            "citations": _citations(results, "public_feedback_source", "id"),
            "served_by": run.served_by,
            "searched": list(run.notes),
            "limitations": (
                "Public forum discussions are self-selected and may not represent local buyers. "
                "Treat recurring comments as qualitative signals, not measured market demand."
            ),
        }

    def _tool_search_trend_news(
        self, org_id: uuid.UUID, arguments: Mapping[str, Any]
    ) -> dict[str, Any]:
        """Free news-coverage trends (GDELT → Google News weekly buckets)."""
        if self._settings is None:
            raise AnalystError("external discovery is not configured (no settings bound)")
        query = str(arguments.get("query") or "").strip()
        run = run_discovery(self._settings, "trends", query, limit=8)
        results = [
            {
                "id": i.external_ref or i.url,
                "label": i.title,
                "title": i.title,
                "url": i.url,
                "source": i.source_name,
                "week_of": str(i.published_at) if i.published_at else None,
                "articles": i.extra.get("value", 0),
            }
            for i in run.items
        ]
        return {
            "results": results,
            "citations": _citations(results, "trend_news", "id"),
            "weekly_coverage": [
                {"week_of": item["week_of"], "articles": item["articles"]} for item in results
            ],
            "served_by": run.served_by,
            "searched": list(run.notes),
            "honesty": "News coverage volume - not sales data.",
            "limitations": (
                "News coverage volume reflects publisher attention, not consumer search interest, "
                "local demand, or sales."
            ),
        }
