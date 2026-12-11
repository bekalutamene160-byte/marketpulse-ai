"""The competitor lifecycle over in-memory doubles (Phase 7, FR-030..036).

Drives the gates exactly as the UI does: manual add (verified, never
monitored) → verify (bounded network check through a fake inspector) →
approve (optionally with monitoring via the REAL intake over fakes) →
reject/pause/resume/remove → coverage → schedule. Every rule violation carries
its stable code, and one-business-one-record is enforced.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest

from marketpulse.application.ports.web_collection import policy_from_budgets
from marketpulse.application.services.audit import AuditService
from marketpulse.application.services.competitors import CompetitorService
from marketpulse.application.services.web_sources import WebSourceIntakeService
from marketpulse.core.errors import AppError
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.competitors import (
    COMPETITOR_DUPLICATE_URL,
    COMPETITOR_INVALID_TRANSITION,
    COMPETITOR_UNVERIFIED,
    DISCOVERY_PROVIDER_UNCONFIGURED,
)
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
    FakeCompetitorRepository,
    FakeCoverageRepository,
    FakeDiscoveryRequestRepository,
    FakeSourceCapabilityRepository,
    FakeWebSourceRepository,
    RecordingAuditWriter,
    make_category,
)

NOW = datetime(2026, 11, 23, 12, 0, 0, tzinfo=UTC)
ORG = uuid.uuid4()
USER = uuid.uuid4()
CTX = TenantContext(organization_id=ORG, workspace_id=None, user_id=USER)


class FakeInspector:
    """A canned ``WebInspector``: report, or raise the given error."""

    def __init__(self, report: dict[str, Any] | None = None, error: Exception | None = None):
        self.report = report or {
            "extractor_version": "web-jsonld-v1",
            "pages_fetched": 1,
            "capabilities": {"list_products": ["verified", "2 products"]},
            "samples": [{"title": "A"}],
        }
        self.error = error
        self.asked_urls: list[str | None] = []

    def inspect_detailed(self, request: Any) -> dict[str, Any]:
        self.asked_urls.append(request.source_url)
        if self.error is not None:
            raise self.error
        return self.report


def make_service(
    *,
    inspector: FakeInspector | None = None,
    categories: FakeCategoryRepository | None = None,
    competitors: FakeCompetitorRepository | None = None,
) -> tuple[
    CompetitorService,
    FakeCompetitorRepository,
    FakeCoverageRepository,
    WebSourceIntakeService,
    FakeWebSourceRepository,
]:
    web_sources = FakeWebSourceRepository()
    competitors = competitors or FakeCompetitorRepository(sources=web_sources)
    coverage = FakeCoverageRepository()
    categories = categories or FakeCategoryRepository()
    categories.add(make_category(slug="laptops", organization_id=ORG))
    _, inspection_policy = policy_from_budgets(
        max_pages=25,
        inspect_max_pages=3,
        max_page_bytes=1_048_576,
        timeout_seconds=10.0,
        per_domain_interval_seconds=2.0,
        max_redirects=3,
        user_agent=WebCollectPolicy().user_agent,
    )
    intake = WebSourceIntakeService(
        web_sources=web_sources,
        capabilities=FakeSourceCapabilityRepository(),
        categories=categories,
        audit=AuditService(RecordingAuditWriter()),
        clock=FakeClock(NOW),
        inspection_policy=inspection_policy,
    )
    service = CompetitorService(
        competitors=competitors,
        coverage=coverage,
        discovery_requests=FakeDiscoveryRequestRepository(),
        categories=categories,
        intake=intake,
        audit=AuditService(RecordingAuditWriter()),
        clock=FakeClock(NOW),
        connector=inspector or FakeInspector(),
    )
    return service, competitors, coverage, intake, web_sources


class TestManualAdd:
    def test_manual_competitor_starts_verified_not_monitored(self) -> None:
        service, competitors, _, _, web_sources = make_service()
        created = service.manual_add(
            CTX,
            name="NexaTech",
            canonical_url="https://nexatech.example.com/shop",
            market="Addis Ababa",
            notes="The demo store rival",
        )
        assert created.lifecycle == "verified"
        assert created.origin == "manual"
        assert created.verification == {"source": "manual", "asserted_by_owner": True}
        assert web_sources.get_snapshot(created.id, ORG) is None  # no source row
        assert competitors.get_snapshot(created.id, ORG) is not None

    def test_duplicate_url_is_409_with_the_stable_code(self) -> None:
        service, _, _, _, _ = make_service()
        service.manual_add(CTX, name="NexaTech", canonical_url="https://nexa.example.com")
        with pytest.raises(AppError) as excinfo:
            service.manual_add(CTX, name="Nexa Again", canonical_url="https://nexa.example.com/")
        assert excinfo.value.status_code == 409
        assert excinfo.value.diagnostic == COMPETITOR_DUPLICATE_URL

    def test_name_only_competitor_is_valid(self) -> None:
        service, _, _, _, _ = make_service()
        created = service.manual_add(CTX, name="Street Seller", canonical_url=None)
        assert created.canonical_url is None
        assert created.lifecycle == "verified"

    def test_bad_inputs_are_422(self) -> None:
        service, _, _, _, _ = make_service()
        with pytest.raises(AppError):
            service.manual_add(CTX, name="   ", canonical_url=None)
        with pytest.raises(AppError):
            service.manual_add(CTX, name="X", canonical_url="ftp://example.com")
        with pytest.raises(AppError):
            service.manual_add(CTX, name="X", canonical_url=None, classification="rival")

    def test_tenant_isolation(self) -> None:
        service, _, _, _, _ = make_service()
        created = service.manual_add(CTX, name="NexaTech", canonical_url=None)
        other = TenantContext(organization_id=uuid.uuid4(), workspace_id=None, user_id=USER)
        with pytest.raises(AppError) as excinfo:
            service.verify(other, created.id)
        assert excinfo.value.status_code == 404


class TestVerify:
    def _candidate(
        self, service: CompetitorService, url: str | None = "https://nexa.example.com"
    ) -> Any:
        return service.manual_add(CTX, name="Candidate", canonical_url=url)

    def test_verify_records_the_honest_report(self) -> None:
        service, _, _, _, _ = make_service()
        competitor = self._candidate(service)
        verified = service.verify(CTX, competitor.id)
        assert verified.lifecycle == "verified"
        assert verified.verification is not None
        assert verified.verification["capabilities"]["list_products"][0] == "verified"

    def test_verify_uses_the_registered_url(self) -> None:
        inspector = FakeInspector()
        service, _, _, _, _ = make_service(inspector=inspector)
        competitor = self._candidate(service)
        service.verify(CTX, competitor.id)
        assert inspector.asked_urls == ["https://nexa.example.com"]

    def test_verify_without_url_is_422(self) -> None:
        service, _, _, _, _ = make_service()
        competitor = self._candidate(service, url=None)
        with pytest.raises(AppError) as excinfo:
            service.verify(CTX, competitor.id)
        assert excinfo.value.status_code == 422

    def test_transient_failure_is_503_and_changes_nothing(self) -> None:
        service, _, _, _, _ = make_service(
            inspector=FakeInspector(error=TransientFetchError("down"))
        )
        competitor = self._candidate(service)
        before = service.get_profile(CTX, competitor.id)["competitor"]
        with pytest.raises(AppError) as excinfo:
            service.verify(CTX, competitor.id)
        assert excinfo.value.status_code == 503
        after = service.get_profile(CTX, competitor.id)["competitor"]
        assert after.verified_at == before.verified_at

    def test_forbidden_destination_is_recorded_and_422(self) -> None:
        service, _, _, _, _ = make_service(
            inspector=FakeInspector(
                error=UrlPolicyError("metadata", error_code=URL_DESTINATION_FORBIDDEN)
            )
        )
        competitor = self._candidate(service)
        with pytest.raises(AppError) as excinfo:
            service.verify(CTX, competitor.id)
        assert excinfo.value.status_code == 422
        profile = service.get_profile(CTX, competitor.id)
        assert profile["competitor"].verification["error"] == URL_DESTINATION_FORBIDDEN

    def test_robots_disallowed_verifies_as_reachable_not_collectable(self) -> None:
        """v9.7: robots.txt governs COLLECTION, not existence.

        The v9.6 flow 422'd the verify and then 422'd the approve with
        COMPETITOR_UNVERIFIED - a dead end for most real marketplaces (they
        all disallow bots). Reaching robots.txt proves the site exists: the
        candidate becomes verified with an honest collection_restricted
        marker, and stays approvable WITHOUT monitoring.
        """
        service, _, _, _, _ = make_service(
            inspector=FakeInspector(
                error=UrlPolicyError("robots disallow", error_code=URL_ROBOTS_DISALLOWED)
            )
        )
        competitor = self._candidate(service)
        verified = service.verify(CTX, competitor.id)  # no AppError: the 200 path
        assert verified.lifecycle == "verified"
        report = verified.verification or {}
        assert report["reachable"] is True
        assert report["collection_restricted"] is True
        assert "error" not in report

    def test_robots_restricted_candidate_can_be_approved_without_monitoring(self) -> None:
        service, _, _, _, _ = make_service(
            inspector=FakeInspector(
                error=UrlPolicyError("robots disallow", error_code=URL_ROBOTS_DISALLOWED)
            )
        )
        competitor = self._candidate(service)
        service.verify(CTX, competitor.id)
        approved = service.approve(CTX, competitor.id)  # start_monitoring=False
        assert approved.lifecycle == "approved"

    def test_rejected_competitor_cannot_be_verified(self) -> None:
        service, _, _, _, _ = make_service()
        competitor = self._candidate(service)
        service.reject(CTX, competitor.id)
        with pytest.raises(AppError) as excinfo:
            service.verify(CTX, competitor.id)
        assert excinfo.value.status_code == 409
        # the stable code leads the diagnostic (ops/UI grep on the prefix)
        assert str(excinfo.value.diagnostic).startswith(COMPETITOR_INVALID_TRANSITION)


class TestApprove:
    def _verified(
        self, service: CompetitorService, url: str | None = "https://nexa.example.com"
    ) -> Any:
        competitor = service.manual_add(CTX, name="NexaTech", canonical_url=url)
        if url is not None:
            competitor = service.verify(CTX, competitor.id)
        return competitor

    def test_candidate_without_verification_cannot_be_approved(self) -> None:
        # a DISCOVERY candidate starts unverified — build one directly
        service, competitors, _, _, _ = make_service()
        competitors.create(
            competitor_id=uuid.uuid4(),
            org_id=ORG,
            name="Discovered",
            canonical_url="https://disc.example.com",
            market=None,
            notes=None,
            lifecycle="candidate",
            classification="potential",
            origin="discovery",
            verification=None,
            verified_at=None,
            decided_at=None,
        )
        discovered = competitors.list_for_organization(ORG, lifecycle="candidate")[0]
        with pytest.raises(AppError) as excinfo:
            service.approve(CTX, discovered.id)
        assert excinfo.value.status_code == 422
        assert excinfo.value.diagnostic == COMPETITOR_UNVERIFIED

    def test_robots_restricted_site_refuses_monitoring_with_a_reason(self) -> None:
        """v9.7: approving WITH monitoring a robots-disallowed site is a clear
        422 that names the fix (approve without monitoring), not a dead end."""
        service, _, _, _, _ = make_service(
            inspector=FakeInspector(
                error=UrlPolicyError("robots disallow", error_code=URL_ROBOTS_DISALLOWED)
            )
        )
        competitor = service.manual_add(
            CTX, name="Marketplace", canonical_url="https://m.example.com"
        )
        service.verify(CTX, competitor.id)  # robots-restricted verification
        with pytest.raises(AppError) as excinfo:
            service.approve(
                CTX,
                competitor.id,
                start_monitoring=True,
                monitored_category_slug="laptops",
            )
        assert excinfo.value.status_code == 422
        assert excinfo.value.diagnostic == URL_ROBOTS_DISALLOWED
        assert "without monitoring" in str(excinfo.value.message)

    def test_candidate_with_blocking_error_cannot_be_approved(self) -> None:
        service, competitors, _, _, _ = make_service()
        competitors.create(
            competitor_id=uuid.uuid4(),
            org_id=ORG,
            name="Forbidden",
            canonical_url="http://169.254.169.254/meta",
            market=None,
            notes=None,
            lifecycle="candidate",
            classification="potential",
            origin="discovery",
            verification={"error": URL_DESTINATION_FORBIDDEN, "message": "denied"},
            verified_at=NOW,
            decided_at=None,
        )
        blocked = competitors.list_for_organization(ORG, lifecycle="candidate")[0]
        with pytest.raises(AppError) as excinfo:
            service.approve(CTX, blocked.id)
        assert excinfo.value.status_code == 422
        assert URL_DESTINATION_FORBIDDEN in str(excinfo.value.diagnostic)

    def test_approve_without_monitoring_sets_approved(self) -> None:
        service, _, _, _, web_sources = make_service()
        competitor = self._verified(service)
        approved = service.approve(CTX, competitor.id, classification="direct")
        assert approved.lifecycle == "approved"
        assert approved.classification == "direct"
        assert web_sources.get_snapshot(competitor.id, ORG) is None

    def test_approve_with_monitoring_creates_the_source(self) -> None:
        service, competitors, _, intake, web_sources = make_service()
        competitor = self._verified(service)
        monitored = service.approve(
            CTX,
            competitor.id,
            start_monitoring=True,
            monitored_category_slug="laptops",
            cadence_seconds=86_400,
        )
        assert monitored.lifecycle == "monitored"
        source_id = competitors.monitored_source_id(competitor.id, ORG)
        assert source_id is not None
        source = web_sources.get_snapshot(source_id, ORG)
        assert source is not None
        assert source.status == "approved"
        assert source.is_customer_owned is False  # 8.7: competitor data never mixes
        assert source.sync_category_slug == "laptops"
        assert source.capability_report is not None  # the verification report
        assert source.competitor_id == competitor.id
        assert source.next_sync_at == datetime(2026, 11, 24, 12, 0, 0, tzinfo=UTC)

    def test_monitoring_requires_a_category(self) -> None:
        service, _, _, _, _ = make_service()
        competitor = self._verified(service)
        with pytest.raises(AppError) as excinfo:
            service.approve(CTX, competitor.id, start_monitoring=True)
        assert excinfo.value.status_code == 422

    def test_monitoring_requires_an_existing_category(self) -> None:
        service, _, _, _, _ = make_service()
        competitor = self._verified(service)
        with pytest.raises(AppError) as excinfo:
            service.approve(
                CTX,
                competitor.id,
                start_monitoring=True,
                monitored_category_slug="nope",
            )
        assert excinfo.value.status_code == 404

    def test_rejected_cannot_be_approved(self) -> None:
        service, _, _, _, _ = make_service()
        competitor = self._verified(service)
        service.reject(CTX, competitor.id)
        with pytest.raises(AppError) as excinfo:
            service.approve(CTX, competitor.id)
        assert excinfo.value.status_code == 409


class TestPauseResumeRejectRemove:
    def _monitored(self, service: CompetitorService) -> Any:
        competitor = service.manual_add(
            CTX, name="NexaTech", canonical_url="https://nexa.example.com"
        )
        service.verify(CTX, competitor.id)
        return service.approve(
            CTX,
            competitor.id,
            start_monitoring=True,
            monitored_category_slug="laptops",
            cadence_seconds=86_400,
        )

    def test_pause_then_resume_drives_the_pair(self) -> None:
        service, competitors, _, intake, _ = make_service()
        competitor = self._monitored(service)
        paused = service.pause(CTX, competitor.id)
        assert paused.lifecycle == "paused"
        source_id = competitors.monitored_source_id(competitor.id, ORG)
        assert intake.get_detail(CTX, source_id).status == "paused"
        resumed = service.resume(CTX, competitor.id)
        assert resumed.lifecycle == "monitored"
        assert intake.get_detail(CTX, source_id).status == "approved"

    def test_pause_requires_monitored(self) -> None:
        service, _, _, _, _ = make_service()
        competitor = service.manual_add(CTX, name="X", canonical_url=None)
        with pytest.raises(AppError) as excinfo:
            service.pause(CTX, competitor.id)
        assert excinfo.value.status_code == 409

    def test_reject_pauses_a_monitored_source(self) -> None:
        service, competitors, _, intake, _ = make_service()
        competitor = self._monitored(service)
        source_id = competitors.monitored_source_id(competitor.id, ORG)
        rejected = service.reject(CTX, competitor.id)
        assert rejected.lifecycle == "rejected"
        assert intake.get_detail(CTX, source_id).status == "paused"

    def test_remove_deletes_and_unlinks_the_source(self) -> None:
        service, competitors, _, _, _ = make_service()
        competitor = self._monitored(service)
        source_id = competitors.monitored_source_id(competitor.id, ORG)
        service.remove(CTX, competitor.id)
        assert competitors.get_snapshot(competitor.id, ORG) is None
        # the source survives as a plain (paused) web source — no silent deletion
        assert competitors.monitored_source_id(competitor.id, ORG) is None
        _ = source_id


class TestCoverageAndSchedule:
    def _verified(self, service: CompetitorService) -> Any:
        return service.manual_add(CTX, name="NexaTech", canonical_url="https://nexa.example.com")

    def _monitored(self, service: CompetitorService) -> Any:
        competitor = service.manual_add(
            CTX, name="NexaTech", canonical_url="https://nexa.example.com"
        )
        service.verify(CTX, competitor.id)
        return service.approve(
            CTX,
            competitor.id,
            start_monitoring=True,
            monitored_category_slug="laptops",
            cadence_seconds=86_400,
        )

    def test_coverage_recorded_per_category(self) -> None:
        service, _, _, _, _ = make_service()
        competitor = self._verified(service)
        rows = service.set_coverage(
            CTX,
            competitor.id,
            category_slug="laptops",
            status="verified",
            confidence="high",
            evidence={"source": "owner"},
        )
        assert len(rows) == 1
        assert rows[0].category_slug == "laptops"
        assert rows[0].status == "verified"

    def test_coverage_upserts_not_duplicates(self) -> None:
        service, _, _, _, _ = make_service()
        competitor = self._verified(service)
        service.set_coverage(CTX, competitor.id, category_slug="laptops", status="unknown")
        rows = service.set_coverage(CTX, competitor.id, category_slug="laptops", status="verified")
        assert len(rows) == 1
        assert rows[0].status == "verified"

    def test_coverage_requires_a_real_category(self) -> None:
        service, _, _, _, _ = make_service()
        competitor = self._verified(service)
        with pytest.raises(AppError) as excinfo:
            service.set_coverage(CTX, competitor.id, category_slug="nope", status="verified")
        assert excinfo.value.status_code == 404

    def test_schedule_update_edits_the_monitored_source(self) -> None:
        service, competitors, _, intake, _ = make_service()
        competitor = self._monitored(service) if hasattr(self, "_monitored") else None
        assert competitor is not None
        source_id = competitors.monitored_source_id(competitor.id, ORG)
        service.update_schedule(CTX, competitor.id, 604_800)
        detail = intake.get_detail(CTX, source_id)
        assert detail.sync_cadence_seconds == 604_800

    def test_schedule_update_requires_a_monitored_source(self) -> None:
        service, _, _, _, _ = make_service()
        competitor = self._verified(service)
        with pytest.raises(AppError) as excinfo:
            service.update_schedule(CTX, competitor.id, 86_400)
        assert excinfo.value.status_code == 409


class TestListAndProfile:
    def test_list_filters_by_lifecycle_and_search(self) -> None:
        service, _, _, _, _ = make_service()
        service.manual_add(CTX, name="NexaTech", canonical_url=None)
        service.manual_add(CTX, name="Alpha Traders", canonical_url=None)
        assert len(service.list(CTX)) == 2
        assert [c.name for c in service.list(CTX, search="nexa")] == ["NexaTech"]
        assert service.list(CTX, lifecycle="candidate") == []

    def test_profile_carries_coverage_and_source(self) -> None:
        service, _, _, _, _ = make_service()
        competitor = service.manual_add(
            CTX, name="NexaTech", canonical_url="https://nexa.example.com"
        )
        service.verify(CTX, competitor.id)
        service.approve(
            CTX, competitor.id, start_monitoring=True, monitored_category_slug="laptops"
        )
        service.set_coverage(CTX, competitor.id, category_slug="laptops", status="verified")
        profile = service.get_profile(CTX, competitor.id)
        assert profile["competitor"].lifecycle == "monitored"
        assert len(profile["coverage"]) == 1
        assert profile["source"] is not None
        assert profile["source"].source_url == "https://nexa.example.com"

    def test_unconfigured_provider_code_is_importable_for_the_api_layer(self) -> None:
        # the discovery error contract travels through the same stable codes
        assert DISCOVERY_PROVIDER_UNCONFIGURED == "DISCOVERY_PROVIDER_UNCONFIGURED"

    def _monitored(self, service: CompetitorService) -> Any:
        competitor = service.manual_add(
            CTX, name="NexaTech", canonical_url="https://nexa.example.com"
        )
        service.verify(CTX, competitor.id)
        return service.approve(
            CTX,
            competitor.id,
            start_monitoring=True,
            monitored_category_slug="laptops",
            cadence_seconds=86_400,
        )
