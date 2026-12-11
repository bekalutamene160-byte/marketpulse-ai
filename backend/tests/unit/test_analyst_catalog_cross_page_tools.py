"""Tenant-scoped cross-page reads exposed to the Market Intelligence Agent."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

from sqlalchemy.dialects import postgresql

from marketpulse.infrastructure.db.analyst_tool_catalog import SqlAlchemyAnalystToolCatalog


class _Rows:
    def __init__(self, *, scalar: int = 0, rows: list[Any] | None = None, row: Any = None) -> None:
        self._scalar = scalar
        self._rows = rows or []
        self._row = row

    def scalar_one(self) -> int:
        return self._scalar

    def one(self) -> Any:
        return self._row

    def scalar_one_or_none(self) -> Any:
        return self._row

    def scalars(self) -> _Rows:
        return self

    def all(self) -> list[Any]:
        return self._rows


class _Session:
    def __init__(self, *, org: Any = None, results: list[_Rows] | None = None) -> None:
        self.org = org
        self.results = list(results or [])
        self.statements: list[Any] = []

    def get(self, _model: Any, _org_id: uuid.UUID) -> Any:
        return self.org

    def execute(self, statement: Any) -> _Rows:
        self.statements.append(statement)
        return self.results.pop(0)


def _sql(statement: Any) -> str:
    return str(statement.compile(dialect=postgresql.dialect()))


def test_dashboard_overview_returns_live_counts_and_tenant_scoped_queries() -> None:
    org_id = uuid.uuid4()
    org = SimpleNamespace(
        display_name="NexaTech",
        default_market="Addis Ababa",
        base_currency="ETB",
        updated_at=None,
    )
    session = _Session(
        org=org,
        results=[
            _Rows(
                row=SimpleNamespace(
                    active_products=12,
                    competitors=3,
                    connected_sources=4,
                    product_observations=25,
                    opportunities=2,
                    alerts=1,
                    trend_signals=7,
                    feedback_items=18,
                    feedback_themes=5,
                    collection_runs=9,
                    reports=2,
                )
            )
        ],
    )
    catalog = SqlAlchemyAnalystToolCatalog(session)  # type: ignore[arg-type]

    output = catalog._tool_get_dashboard_overview(org_id, {})

    row = output["results"][0]
    assert row["active_products"] == 12
    assert row["competitors"] == 3
    assert row["connected_sources"] == 4
    assert row["product_observations"] == 25
    assert row["opportunities"] == 2
    assert row["alerts"] == 1
    assert row["trend_signals"] == 7
    assert row["feedback_items"] == 18
    assert row["feedback_themes"] == 5
    assert row["collection_runs"] == 9
    assert row["reports"] == 2
    assert len(output["citations"]) == 1
    assert len(session.statements) == 1
    sql = _sql(session.statements[0])
    assert sql.count(".organization_id =") == 11


def test_connected_sources_expose_last_attempt_and_last_success_separately() -> None:
    org_id = uuid.uuid4()
    now = datetime(2026, 12, 2, tzinfo=UTC)
    source = SimpleNamespace(
        id=uuid.uuid4(),
        name="Retailer website",
        source_type="website",
        status="active",
        source_url="https://retailer.example",
        is_customer_owned=False,
        last_sync_at=now,
        last_sync_ok_at=now,
        next_sync_at=None,
        sync_failure_streak=0,
        last_sync_error_code=None,
        updated_at=now,
    )
    session = _Session(results=[_Rows(rows=[source])])
    catalog = SqlAlchemyAnalystToolCatalog(session)  # type: ignore[arg-type]

    output = catalog._tool_list_connected_sources(org_id, {})

    assert output["results"][0]["last_attempt_at"] == now.isoformat(timespec="seconds")
    assert output["results"][0]["last_success_at"] == now.isoformat(timespec="seconds")
    assert output["results"][0]["url"] == "https://retailer.example"
    assert "organization_id" in _sql(session.statements[0])
    assert output["citations"][0]["entity_type"] == "source"


def test_monitoring_history_is_tenant_scoped_and_preserves_counts() -> None:
    org_id = uuid.uuid4()
    now = datetime(2026, 12, 2, tzinfo=UTC)
    run = SimpleNamespace(
        id=uuid.uuid4(),
        run_type="scheduled",
        status="succeeded",
        attempt=1,
        records_seen=10,
        records_accepted=8,
        records_rejected=2,
        error_classification=None,
        started_at=now,
        finished_at=now,
    )
    session = _Session(
        results=[_Rows(rows=[(run, "Retailer website", "https://retailer.example")])]
    )
    catalog = SqlAlchemyAnalystToolCatalog(session)  # type: ignore[arg-type]

    output = catalog._tool_list_monitoring_runs(org_id, {})

    assert output["results"][0]["records_seen"] == 10
    assert output["results"][0]["records_accepted"] == 8
    assert output["results"][0]["records_rejected"] == 2
    assert output["results"][0]["url"] == "https://retailer.example"
    sql = _sql(session.statements[0])
    assert "collection_runs.organization_id" in sql
    assert "sources.organization_id" in sql


def test_report_history_is_tenant_scoped_and_cites_saved_snapshot() -> None:
    org_id = uuid.uuid4()
    now = datetime(2026, 12, 2, tzinfo=UTC)
    report = SimpleNamespace(
        id=uuid.uuid4(),
        title="Weekly laptop market snapshot",
        kind="market_snapshot",
        status="draft",
        report_version=1,
        sections=[{}, {}],
        citations=[{}],
        limitations="Snapshot data only.",
        generated_at=now,
    )
    session = _Session(results=[_Rows(rows=[report])])
    catalog = SqlAlchemyAnalystToolCatalog(session)  # type: ignore[arg-type]

    output = catalog._tool_list_reports(org_id, {})

    assert output["results"][0]["section_count"] == 2
    assert output["results"][0]["citation_count"] == 1
    assert "reports.organization_id" in _sql(session.statements[0])
    assert output["citations"][0]["entity_type"] == "report"


def test_report_details_returns_saved_sections_and_original_citations() -> None:
    org_id = uuid.uuid4()
    report_id = uuid.uuid4()
    now = datetime(2026, 12, 2, tzinfo=UTC)
    report = SimpleNamespace(
        id=report_id,
        title="Competitor overview",
        kind="competitor_overview",
        status="draft",
        report_version=1,
        params={},
        sections=[
            {
                "title": "Competitive set",
                "notes": "Three records are registered.",
                "rows": [{"competitor": "Retailer One", "lifecycle": "monitored"}],
            }
        ],
        citations=[
            {
                "entity_type": "competitor",
                "entity_id": "competitor-1",
                "label": "Retailer One",
                "url": "https://retailer.example",
                "observed_at": "2026-11-25T00:00:00+00:00",
            }
        ],
        limitations="Snapshot only.",
        generated_at=now,
    )
    session = _Session(results=[_Rows(row=report)])
    catalog = SqlAlchemyAnalystToolCatalog(session)  # type: ignore[arg-type]

    output = catalog._tool_get_report_details(org_id, {"report_id": str(report_id)})

    row = output["results"][0]
    assert row["sections"][0]["title"] == "Competitive set"
    assert row["sections"][0]["rows"][0]["competitor"] == "Retailer One"
    assert {item["entity_type"] for item in output["citations"]} == {"report", "competitor"}
    assert "reports.organization_id" in _sql(session.statements[0])
