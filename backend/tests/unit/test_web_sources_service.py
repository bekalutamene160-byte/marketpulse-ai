"""The web-source intake lifecycle over in-memory doubles (Phase 6, 8.2).

The four gates are driven the way the UI drives them: register (pending,
URL shape only) → inspect (bounded network through a fake inspector) →
approve (the category binding + cadence gate) → pause/resume/sync-preconditions.
Every error carries its stable code, and every state change is audited.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest

from marketpulse.application.services.audit import AuditService
from marketpulse.application.services.web_sources import (
    MAX_CADENCE_SECONDS,
    MIN_CADENCE_SECONDS,
    WebSourceIntakeService,
)
from marketpulse.core.errors import AppError
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.web_collection import (
    URL_DESTINATION_FORBIDDEN,
    URL_ROBOTS_DISALLOWED,
    TransientFetchError,
    UrlPolicyError,
    WebCollectPolicy,
)
from tests.fakes import (
    FakeCategoryRepository,
    FakeClock,
    FakeSourceCapabilityRepository,
    FakeWebSourceRepository,
    RecordingAuditWriter,
    make_category,
)

NOW = datetime(2026, 11, 22, 12, 0, 0, tzinfo=UTC)
ORG = uuid.uuid4()
USER = uuid.uuid4()
CTX = TenantContext(organization_id=ORG, workspace_id=None, user_id=USER)


def make_service(
    *,
    web_sources: FakeWebSourceRepository | None = None,
    categories: FakeCategoryRepository | None = None,
    inspector: Any = None,
) -> tuple[WebSourceIntakeService, FakeWebSourceRepository, FakeSourceCapabilityRepository]:
    web_sources = web_sources or FakeWebSourceRepository()
    capabilities = FakeSourceCapabilityRepository()
    categories = categories or FakeCategoryRepository()
    service = WebSourceIntakeService(
        web_sources=web_sources,
        capabilities=capabilities,
        categories=categories,
        audit=AuditService(RecordingAuditWriter()),
        clock=FakeClock(NOW),
        inspection_policy=WebCollectPolicy(max_pages=2),
    )
    return service, web_sources, capabilities


class FakeInspector:
    """A canned ``WebInspector``: report, or raise the given error."""

    def __init__(self, report: dict[str, Any] | None = None, error: Exception | None = None):
        self.report = report or {
            "extractor_version": "web-jsonld-v1",
            "pages_fetched": 1,
            "capabilities": {"list_products": ["verified", "2 products"]},
            "samples": [{"title": "A"}, {"title": "B"}],
        }
        self.error = error
        self.asked_urls: list[str | None] = []

    def inspect_detailed(self, request: Any) -> dict[str, Any]:
        self.asked_urls.append(request.source_url)
        if self.error is not None:
            raise self.error
        return self.report


class TestRegister:
    def test_happy_path_starts_pending(self) -> None:
        service, web_sources, _ = make_service()
        registered = service.register(
            CTX, name="Example Store", source_url="https://shop.example.com/catalog?sort=asc"
        )
        assert registered.status == "pending"
        assert registered.source_url == "https://shop.example.com/catalog?sort=asc"
        row = web_sources.get_snapshot(registered.source_id, ORG)
        assert row is not None and row.source_type == "web"
        assert row.capability_report is None and row.sync_cadence_seconds is None

    def test_blank_name_is_422(self) -> None:
        service, _, _ = make_service()
        with pytest.raises(AppError) as excinfo:
            service.register(CTX, name="   ", source_url="https://shop.example.com")
        assert excinfo.value.status_code == 422

    def test_bad_scheme_is_422_with_the_stable_code(self) -> None:
        service, _, _ = make_service()
        with pytest.raises(AppError) as excinfo:
            service.register(CTX, name="X", source_url="ftp://shop.example.com")
        assert excinfo.value.status_code == 422
        assert "URL_SCHEME_FORBIDDEN" in str(excinfo.value.diagnostic)

    def test_credentials_in_url_rejected(self) -> None:
        service, _, _ = make_service()
        with pytest.raises(AppError):
            service.register(CTX, name="X", source_url="https://user:pass@shop.example.com")


class TestInspect:
    def _pending(self, service: WebSourceIntakeService) -> uuid.UUID:
        return service.register(CTX, name="Store", source_url="https://shop.example.com").source_id

    def test_success_marks_inspected_and_writes_capabilities(self) -> None:
        service, web_sources, capabilities = make_service()
        source_id = self._pending(service)
        inspector = FakeInspector()
        report = service.inspect(CTX, source_id, connector=inspector)
        assert report["capabilities"]["list_products"][0] == "verified"
        row = web_sources.get_snapshot(source_id, ORG)
        assert row is not None and row.status == "inspected"
        assert row.capability_report == report
        assert capabilities.list_for_source(ORG, source_id)  # rows replaced

    def test_inspector_receives_the_registered_url(self) -> None:
        service, _, _ = make_service()
        source_id = self._pending(service)
        inspector = FakeInspector()
        service.inspect(CTX, source_id, connector=inspector)
        assert inspector.asked_urls == ["https://shop.example.com"]

    def test_forbidden_destination_blocks_the_source_permanently(self) -> None:
        service, web_sources, _ = make_service()
        source_id = self._pending(service)
        inspector = FakeInspector(
            error=UrlPolicyError("metadata", error_code=URL_DESTINATION_FORBIDDEN)
        )
        with pytest.raises(AppError) as excinfo:
            service.inspect(CTX, source_id, connector=inspector)
        assert excinfo.value.status_code == 422
        row = web_sources.get_snapshot(source_id, ORG)
        assert row is not None and row.status == "blocked"
        assert row.capability_report is not None
        assert row.capability_report["error"] == URL_DESTINATION_FORBIDDEN

    def test_robots_denial_is_reported_without_blocking(self) -> None:
        service, web_sources, _ = make_service()
        source_id = self._pending(service)
        inspector = FakeInspector(error=UrlPolicyError("nope", error_code=URL_ROBOTS_DISALLOWED))
        with pytest.raises(AppError):
            service.inspect(CTX, source_id, connector=inspector)
        row = web_sources.get_snapshot(source_id, ORG)
        assert row is not None and row.status == "pending"  # owner decides next

    def test_transient_failure_is_503_and_changes_nothing(self) -> None:
        service, web_sources, _ = make_service()
        source_id = self._pending(service)
        inspector = FakeInspector(error=TransientFetchError("down"))
        with pytest.raises(AppError) as excinfo:
            service.inspect(CTX, source_id, connector=inspector)
        assert excinfo.value.status_code == 503
        row = web_sources.get_snapshot(source_id, ORG)
        assert row is not None and row.status == "pending"

    def test_paused_source_refuses_inspection(self) -> None:
        service, web_sources, _ = make_service()
        source_id = self._pending(service)
        web_sources.set_status(source_id, ORG, "paused")
        with pytest.raises(AppError) as excinfo:
            service.inspect(CTX, source_id, connector=FakeInspector())
        assert excinfo.value.status_code == 409

    def test_unknown_source_is_404(self) -> None:
        service, _, _ = make_service()
        with pytest.raises(AppError) as excinfo:
            service.inspect(CTX, uuid.uuid4(), connector=FakeInspector())
        assert excinfo.value.status_code == 404


class TestApprove:
    def _inspected(self, service: WebSourceIntakeService) -> uuid.UUID:
        source_id = service.register(
            CTX, name="Store", source_url="https://shop.example.com"
        ).source_id
        service.inspect(CTX, source_id, connector=FakeInspector())
        return source_id

    def test_approve_requires_a_real_category(self) -> None:
        service, _, _ = make_service()
        source_id = self._inspected(service)
        with pytest.raises(AppError) as excinfo:
            service.approve(CTX, source_id, category_slug="nope", cadence_seconds=None)
        assert excinfo.value.status_code == 404

    def test_approve_sets_status_schedule_and_binding(self) -> None:
        categories = FakeCategoryRepository()
        categories.add(make_category(slug="laptops", organization_id=ORG))
        service, web_sources, _ = make_service(categories=categories)
        source_id = self._inspected(service)
        snapshot = service.approve(CTX, source_id, category_slug="laptops", cadence_seconds=86_400)
        assert snapshot.status == "approved"
        assert snapshot.sync_category_slug == "laptops"
        assert snapshot.sync_cadence_seconds == 86_400
        assert snapshot.next_sync_at == datetime(2026, 11, 23, 12, 0, 0, tzinfo=UTC)

    def test_approve_without_cadence_is_manual_only(self) -> None:
        categories = FakeCategoryRepository()
        categories.add(make_category(slug="laptops", organization_id=ORG))
        service, web_sources, _ = make_service(categories=categories)
        source_id = self._inspected(service)
        snapshot = service.approve(CTX, source_id, category_slug="laptops", cadence_seconds=None)
        assert snapshot.next_sync_at is None

    def test_approve_requires_a_usable_report(self) -> None:
        categories = FakeCategoryRepository()
        categories.add(make_category(slug="laptops", organization_id=ORG))
        service, _, _ = make_service(categories=categories)
        source_id = service.register(
            CTX, name="Store", source_url="https://shop.example.com"
        ).source_id  # registered, NEVER inspected
        with pytest.raises(AppError) as excinfo:
            service.approve(CTX, source_id, category_slug="laptops", cadence_seconds=None)
        assert excinfo.value.status_code == 422

    def test_cadence_bounds_enforced(self) -> None:
        categories = FakeCategoryRepository()
        categories.add(make_category(slug="laptops", organization_id=ORG))
        service, _, _ = make_service(categories=categories)
        source_id = self._inspected(service)
        for bad in (MIN_CADENCE_SECONDS - 1, MAX_CADENCE_SECONDS + 1):
            with pytest.raises(AppError) as excinfo:
                service.approve(CTX, source_id, category_slug="laptops", cadence_seconds=bad)
            assert excinfo.value.status_code == 422

    def test_already_approved_cannot_reapprove(self) -> None:
        categories = FakeCategoryRepository()
        categories.add(make_category(slug="laptops", organization_id=ORG))
        service, _, _ = make_service(categories=categories)
        source_id = self._inspected(service)
        service.approve(CTX, source_id, category_slug="laptops", cadence_seconds=None)
        with pytest.raises(AppError) as excinfo:
            service.approve(CTX, source_id, category_slug="laptops", cadence_seconds=None)
        assert excinfo.value.status_code == 409


class TestPauseResumeAndSyncGate:
    def _approved(self) -> tuple[WebSourceIntakeService, uuid.UUID]:
        categories = FakeCategoryRepository()
        categories.add(make_category(slug="laptops", organization_id=ORG))
        service, _, _ = make_service(categories=categories)
        source_id = service.register(
            CTX, name="Store", source_url="https://shop.example.com"
        ).source_id
        service.inspect(CTX, source_id, connector=FakeInspector())
        service.approve(CTX, source_id, category_slug="laptops", cadence_seconds=86_400)
        return service, source_id

    def test_pause_requires_approved(self) -> None:
        service, web_sources, _ = make_service()
        source_id = service.register(
            CTX, name="Store", source_url="https://shop.example.com"
        ).source_id  # pending
        with pytest.raises(AppError) as excinfo:
            service.pause(CTX, source_id)
        assert excinfo.value.status_code == 409

    def test_resume_is_immediately_due_and_keeps_the_binding(self) -> None:
        service, source_id = self._approved()
        service.pause(CTX, source_id)
        snapshot = service.resume(CTX, source_id)
        assert snapshot.status == "approved"
        assert snapshot.next_sync_at == NOW  # due now
        assert snapshot.sync_category_slug == "laptops"  # binding preserved

    def test_sync_gate_requires_approved_and_bound(self) -> None:
        service, source_id = self._approved()
        snapshot = service.validate_syncable(CTX, source_id)
        assert snapshot.sync_category_slug == "laptops"

    def test_sync_gate_refuses_unbound(self) -> None:
        categories = FakeCategoryRepository()
        categories.add(make_category(slug="laptops", organization_id=ORG))
        service, _, _ = make_service(categories=categories)
        source_id = service.register(
            CTX, name="Store", source_url="https://shop.example.com"
        ).source_id
        service.inspect(CTX, source_id, connector=FakeInspector())
        service.approve(CTX, source_id, category_slug="laptops", cadence_seconds=None)
        web_sources = service._web_sources
        assert isinstance(web_sources, FakeWebSourceRepository)
        # strip the binding to simulate an unapproved schedule
        from dataclasses import replace

        row = web_sources.get_snapshot(source_id, ORG)
        assert row is not None
        web_sources._replace(replace(row, sync_category_slug=None))
        with pytest.raises(AppError) as excinfo:
            service.validate_syncable(CTX, source_id)
        assert excinfo.value.status_code == 422

    def test_tenant_isolation(self) -> None:
        service, source_id = self._approved()
        other = TenantContext(organization_id=uuid.uuid4(), workspace_id=None, user_id=USER)
        with pytest.raises(AppError) as excinfo:
            service.pause(other, source_id)
        assert excinfo.value.status_code == 404
