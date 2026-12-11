"""The report use cases over in-memory doubles (Phase 13, blueprint FR-085).

Generate (audit + version + limitations), the idempotency-key no-op, the
validation refusals, deterministic exports of the STORED snapshot, and the
owner's delete with its audit record.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest

from marketpulse.application.services.reports import ReportService
from marketpulse.core.errors import AppError
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.audit import AuditAction
from marketpulse.domain.reports import REPORT_VERSION
from tests.fakes import (
    FakeAuditForTrends,
    FakeClock,
    FakeReportInputsProvider,
    FakeReportRepository,
)

T0 = datetime(2026, 11, 26, 9, 0, 0, tzinfo=UTC)
ORG = uuid.uuid4()
USER = uuid.uuid4()
CTX = TenantContext(organization_id=ORG, user_id=USER)


def _service() -> tuple[ReportService, FakeReportRepository, FakeAuditForTrends]:
    reports = FakeReportRepository()
    audit = FakeAuditForTrends()
    service = ReportService(
        reports=reports,
        inputs=FakeReportInputsProvider(),
        audit=audit,  # the same duck-typed double every service test passes
        clock=FakeClock(T0),
    )
    return service, reports, audit


class TestGenerate:
    def test_generate_persists_a_versioned_draft_and_audits(self) -> None:
        service, reports, audit = _service()
        snapshot, created = service.generate(
            CTX, kind="market_snapshot", title=" November snapshot "
        )
        assert created is True
        assert snapshot.title == "November snapshot"
        assert snapshot.status == "draft"
        assert snapshot.report_version == REPORT_VERSION
        assert snapshot.limitations
        assert snapshot.generated_at == T0
        assert reports.get(snapshot.id, ORG) is snapshot
        assert any(a["action"] == AuditAction.REPORT_GENERATED for a in audit.recorded)

    def test_idempotency_key_returns_the_same_report(self) -> None:
        service, _, audit = _service()
        first, created_first = service.generate(
            CTX, kind="market_snapshot", title="A", idempotency_key="client-1"
        )
        second, created_second = service.generate(
            CTX, kind="market_snapshot", title="A", idempotency_key="client-1"
        )
        assert created_first is True
        assert created_second is False
        assert first.id == second.id

    def test_unknown_kind_is_a_422(self) -> None:
        service, _, _ = _service()
        with pytest.raises(AppError) as err:
            service.generate(CTX, kind="profit_forecast", title="Nope")
        assert err.value.status_code == 422
        assert err.value.code.value == "VALIDATION_ERROR"

    def test_unknown_param_is_a_422(self) -> None:
        service, _, _ = _service()
        with pytest.raises(AppError):
            service.generate(CTX, kind="market_snapshot", title="A", params={"bogus": 1})

    def test_blank_title_is_a_422(self) -> None:
        service, _, _ = _service()
        with pytest.raises(AppError):
            service.generate(CTX, kind="market_snapshot", title="   ")

    def test_kind_dispatch_gathers_the_matching_inputs(self) -> None:
        service, _, _ = _service()
        provider = service._inputs  # the recording fake
        service.generate(CTX, kind="price_position", title="P", params={"category_slug": "laptops"})
        service.generate(CTX, kind="competitor_overview", title="C")
        service.generate(CTX, kind="opportunity_review", title="O")
        assert provider.calls == ["prices", "competitors", "opportunities"]


class TestReads:
    def test_list_is_org_scoped_and_kind_filtered(self) -> None:
        service, _, _ = _service()
        mine, _ = service.generate(CTX, kind="market_snapshot", title="Mine")
        service.generate(CTX, kind="price_position", title="Prices")
        rows = service.list(CTX, kind="market_snapshot")
        assert [row.id for row in rows] == [mine.id]
        assert all(row.organization_id == ORG for row in service.list(CTX))

    def test_foreign_report_is_a_404(self) -> None:
        service, _, _ = _service()
        snapshot, _ = service.generate(CTX, kind="market_snapshot", title="Mine")
        foreign = TenantContext(organization_id=uuid.uuid4(), user_id=USER)
        with pytest.raises(AppError) as err:
            service.get(foreign, snapshot.id)
        assert err.value.status_code == 404

    def test_bad_pagination_is_a_422(self) -> None:
        service, _, _ = _service()
        with pytest.raises(AppError):
            service.list(CTX, limit=0)
        with pytest.raises(AppError):
            service.list(CTX, limit=201)
        with pytest.raises(AppError):
            service.list(CTX, kind="not_a_kind")


class TestExport:
    def test_markdown_and_csv_render_the_stored_snapshot(self) -> None:
        service, _, _ = _service()
        snapshot, _ = service.generate(CTX, kind="market_snapshot", title="Export me")
        filename_md, content_md = service.export(CTX, snapshot.id, fmt="markdown")
        filename_csv, content_csv = service.export(CTX, snapshot.id, fmt="csv")
        assert filename_md.endswith(".md") and "Export me" in content_md
        assert filename_csv.endswith(".csv") and content_csv.startswith("section,item_id")

    def test_unknown_format_is_a_422(self) -> None:
        service, _, _ = _service()
        snapshot, _ = service.generate(CTX, kind="market_snapshot", title="A")
        with pytest.raises(AppError):
            service.export(CTX, snapshot.id, fmt="pdf")

    def test_export_of_a_foreign_report_is_a_404(self) -> None:
        service, _, _ = _service()
        snapshot, _ = service.generate(CTX, kind="market_snapshot", title="A")
        foreign = TenantContext(organization_id=uuid.uuid4(), user_id=USER)
        with pytest.raises(AppError):
            service.export(foreign, snapshot.id, fmt="markdown")


class TestDelete:
    def test_owner_delete_removes_the_draft_and_audits(self) -> None:
        service, reports, audit = _service()
        snapshot, _ = service.generate(CTX, kind="market_snapshot", title="Temp")
        service.delete(CTX, snapshot.id)
        assert snapshot.id in reports.deleted
        assert reports.get(snapshot.id, ORG) is None
        assert any(a["action"] == AuditAction.REPORT_DELETED for a in audit.recorded)

    def test_delete_of_missing_or_foreign_is_a_404(self) -> None:
        service, _, _ = _service()
        with pytest.raises(AppError) as err:
            service.delete(CTX, uuid.uuid4())
        assert err.value.status_code == 404
        snapshot, _ = service.generate(CTX, kind="market_snapshot", title="A")
        foreign = TenantContext(organization_id=uuid.uuid4(), user_id=USER)
        with pytest.raises(AppError):
            service.delete(foreign, snapshot.id)
