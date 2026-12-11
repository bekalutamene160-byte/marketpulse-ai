"""The discovery workflow over in-memory doubles (Phase 7, §8.6 + FR-031/032).

Proves the contract that matters: discovery produces CANDIDATES — verified
honestly, deduplicated against existing records (a rejected URL never
re-enters), and left unmonitored in owner_review. Without a provider the
request completes with the stable DISCOVERY_PROVIDER_UNCONFIGURED code and
zero candidates.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest

from marketpulse.application.ports.competitors import CandidateProposal, UnconfiguredSearchProvider
from marketpulse.application.ports.web_collection import policy_from_budgets
from marketpulse.application.services.audit import AuditService
from marketpulse.application.services.competitors import CompetitorService
from marketpulse.application.services.discovery import (
    MAX_CANDIDATES_PER_REQUEST,
    DiscoveryService,
)
from marketpulse.application.services.web_sources import WebSourceIntakeService
from marketpulse.core.errors import AppError
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.competitors import DISCOVERY_PROVIDER_UNCONFIGURED
from marketpulse.domain.web_collection import (
    URL_DESTINATION_FORBIDDEN,
    UrlPolicyError,
    WebCollectPolicy,
)
from tests.fakes import (
    FakeCategoryRepository,
    FakeClock,
    FakeCompetitorRepository,
    FakeCoverageRepository,
    FakeDiscoveryRequestRepository,
    FakeInspector,
    FakeSearchProvider,
    FakeSourceCapabilityRepository,
    FakeWebSourceRepository,
    RecordingAuditWriter,
    make_category,
)

NOW = datetime(2026, 11, 23, 12, 0, 0, tzinfo=UTC)
ORG = uuid.uuid4()
USER = uuid.uuid4()
CTX = TenantContext(organization_id=ORG, workspace_id=None, user_id=USER)


def _make_inspector(
    report: dict[str, Any] | None = None, error: Exception | None = None
) -> FakeInspector:
    return FakeInspector(
        report=report
        or {
            "extractor_version": "web-jsonld-v1",
            "pages_fetched": 1,
            "capabilities": {"list_products": ["verified", "1 products"]},
            "samples": [{"title": "A"}],
        },
        error=error,
    )


def make_service(
    *,
    provider: Any | None = None,
    inspector: FakeInspector | None = None,
    cap: int | None = None,
) -> tuple[
    DiscoveryService,
    CompetitorService,
    FakeCompetitorRepository,
    FakeDiscoveryRequestRepository,
    FakeCategoryRepository,
]:
    categories = FakeCategoryRepository()
    categories.add(make_category(slug="laptops", organization_id=ORG))
    web_sources = FakeWebSourceRepository()
    competitors = FakeCompetitorRepository(sources=web_sources)
    coverage = FakeCoverageRepository()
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
    competitor_service = CompetitorService(
        competitors=competitors,
        coverage=coverage,
        discovery_requests=FakeDiscoveryRequestRepository(),
        categories=categories,
        intake=intake,
        audit=AuditService(RecordingAuditWriter()),
        clock=FakeClock(NOW),
        connector=inspector or _make_inspector(),
    )
    service = DiscoveryService(
        requests=FakeDiscoveryRequestRepository(),
        competitors=competitors,
        categories=categories,
        competitor_service=competitor_service,
        audit=AuditService(RecordingAuditWriter()),
        clock=FakeClock(NOW),
        provider=provider or FakeSearchProvider(),
        connector=inspector or _make_inspector(),
        candidates_per_request=cap or MAX_CANDIDATES_PER_REQUEST,
    )
    return service, competitor_service, competitors, FakeDiscoveryRequestRepository(), categories


class TestRequestValidation:
    def test_guided_requires_market_and_business_type(self) -> None:
        service, _, _, _, _ = make_service()
        with pytest.raises(AppError) as excinfo:
            service.request(CTX, entry_path="guided", market=None, business_type=None)
        assert excinfo.value.status_code == 422

    def test_question_requires_query_text(self) -> None:
        service, _, _, _, _ = make_service()
        with pytest.raises(AppError):
            service.request(CTX, entry_path="question", query=None)

    def test_unknown_category_is_404(self) -> None:
        service, _, _, _, _ = make_service()
        with pytest.raises(AppError) as excinfo:
            service.request(
                CTX, entry_path="question", query="find stores", category_slugs=("nope",)
            )
        assert excinfo.value.status_code == 404

    def test_unknown_entry_path_is_422(self) -> None:
        service, _, _, _, _ = make_service()
        with pytest.raises(AppError):
            service.request(CTX, entry_path="scheduled", query="x")


class TestNoProvider:
    def test_unconfigured_provider_completes_honestly(self) -> None:
        # the SHIPPED default: search is optional, absence is honest (§8.6)
        service, _, _, _, _ = make_service(provider=UnconfiguredSearchProvider())
        outcome = service.request(
            CTX,
            entry_path="question",
            query="Find more smartphone retailers in Addis Ababa",
            category_slugs=("laptops",),
        )
        assert outcome["candidates"] == []
        assert outcome["request"].status == "completed"
        assert outcome["request"].error_code == DISCOVERY_PROVIDER_UNCONFIGURED
        assert outcome["request"].provider == "none"

    def test_manual_add_still_works_without_a_provider(self) -> None:
        service, competitor_service, _, _, _ = make_service()
        service.request(CTX, entry_path="question", query="anything")
        created = competitor_service.manual_add(CTX, name="Manual", canonical_url=None)
        assert created.lifecycle == "verified"  # §8.6: the core product works


class TestCandidateFlow:
    def _provider(self) -> FakeSearchProvider:
        return FakeSearchProvider(
            proposals=[
                CandidateProposal(
                    name="NexaTech Store",
                    url="https://nexatech.example.com",
                    market="Addis Ababa",
                    category_slug="laptops",
                    evidence={"origin": "search", "query": "laptop shops"},
                    unresolved_questions=("Do they list prices?",),
                ),
                CandidateProposal(name="No Website Seller", url=None),
            ]
        )

    def test_candidates_created_verified_and_unmonitored(self) -> None:
        provider = self._provider()
        service, _, competitors, _, _ = make_service(provider=provider)
        outcome = service.request(
            CTX,
            entry_path="guided",
            market="Addis Ababa",
            business_type="electronics retailer",
            category_slugs=("laptops",),
        )
        assert outcome["request"].status == "owner_review"
        assert outcome["request"].candidates_found == 2
        candidates = outcome["candidates"]
        assert len(candidates) == 2
        with_url = candidates[0]
        assert with_url.lifecycle == "verified"  # verified within the request
        assert with_url.verification is not None
        assert with_url.unresolved_questions == ("Do they list prices?",)
        assert with_url.discovered_at is not None
        name_only = candidates[1]
        assert name_only.lifecycle == "candidate"  # nothing to verify — stays
        # candidates are NEVER monitored: no source rows anywhere
        for candidate in candidates:
            assert competitors.monitored_source_id(candidate.id, ORG) is None

    def test_coverage_fact_recorded_from_the_proposal(self) -> None:
        service, competitor_service, _, _, _ = make_service(provider=self._provider())
        outcome = service.request(
            CTX,
            entry_path="guided",
            market="Addis Ababa",
            business_type="retailer",
            category_slugs=("laptops",),
        )
        competitor_id = outcome["candidates"][0].id
        rows = competitor_service.coverage(CTX, competitor_id)
        assert len(rows) == 1
        assert rows[0].category_slug == "laptops"
        assert rows[0].status == "unknown"  # the owner decides the real status

    def test_duplicate_urls_never_create_second_records(self) -> None:
        provider = self._provider()
        service, competitor_service, _, _, _ = make_service(provider=provider)
        # the owner already has this business (manual, verified)
        competitor_service.manual_add(
            CTX, name="NexaTech", canonical_url="https://nexatech.example.com"
        )
        outcome = service.request(
            CTX, entry_path="guided", market="Addis Ababa", business_type="retailer"
        )
        assert outcome["request"].candidates_found == 1  # only the name-only one

    def test_rejected_urls_never_reenter(self) -> None:
        service, competitor_service, _, _, _ = make_service(provider=self._provider())
        manual = competitor_service.manual_add(
            CTX, name="NexaTech", canonical_url="https://nexatech.example.com"
        )
        competitor_service.reject(CTX, manual.id)  # owner said NO to this URL
        outcome = service.request(
            CTX, entry_path="guided", market="Addis Ababa", business_type="retailer"
        )
        assert outcome["request"].candidates_found == 1
        names = [c.name for c in outcome["candidates"]]
        assert "NexaTech Store" not in names  # the rejected URL stays rejected

    def test_verification_failure_is_recorded_and_honest(self) -> None:
        inspector = _make_inspector(
            error=UrlPolicyError("metadata", error_code=URL_DESTINATION_FORBIDDEN)
        )
        service, _, competitors, _, _ = make_service(provider=self._provider(), inspector=inspector)
        outcome = service.request(
            CTX, entry_path="guided", market="Addis Ababa", business_type="retailer"
        )
        candidate = outcome["candidates"][0]
        assert candidate.lifecycle == "candidate"  # error recorded, no fake verify
        assert candidate.verification is not None
        assert candidate.verification["error"] == URL_DESTINATION_FORBIDDEN
        assert competitors.monitored_source_id(candidate.id, ORG) is None

    def test_provider_limit_is_enforced(self) -> None:
        """v9.5: the cap is configurable (default 12) and still a hard stop."""
        proposals = [
            CandidateProposal(name=f"Store {n}", url=f"https://store{n}.example.com")
            for n in range(20)
        ]
        inspector = _make_inspector()
        service, _, _, _, _ = make_service(
            provider=FakeSearchProvider(proposals), inspector=inspector
        )
        outcome = service.request(
            CTX, entry_path="question", query="find stores", category_slugs=()
        )
        assert outcome["request"].candidates_found == 12  # MAX_CANDIDATES_PER_REQUEST
        # A smaller configured cap is honored end to end.
        service_capped, _, _, _, _ = make_service(
            provider=FakeSearchProvider(proposals), inspector=inspector, cap=3
        )
        outcome_capped = service_capped.request(
            CTX, entry_path="question", query="find stores", category_slugs=()
        )
        assert outcome_capped["request"].candidates_found == 3

    def test_get_returns_request_and_candidates(self) -> None:
        service, _, _, _, _ = make_service(provider=self._provider())
        outcome = service.request(
            CTX, entry_path="guided", market="Addis Ababa", business_type="retailer"
        )
        fetched = service.get(CTX, outcome["request"].id)
        assert fetched["request"].id == outcome["request"].id
        assert len(fetched["candidates"]) == 2

    def test_other_org_cannot_read_the_request(self) -> None:
        service, _, _, _, _ = make_service(provider=self._provider())
        outcome = service.request(
            CTX, entry_path="guided", market="Addis Ababa", business_type="retailer"
        )
        other = TenantContext(organization_id=uuid.uuid4(), workspace_id=None, user_id=USER)
        with pytest.raises(AppError) as excinfo:
            service.get(other, outcome["request"].id)
        assert excinfo.value.status_code == 404

    def test_the_owners_decision_happens_through_the_competitor_service(self) -> None:
        service, competitor_service, _, _, _ = make_service(provider=self._provider())
        outcome = service.request(
            CTX, entry_path="guided", market="Addis Ababa", business_type="retailer"
        )
        candidate = outcome["candidates"][0]
        monitored = competitor_service.approve(
            CTX,
            candidate.id,
            start_monitoring=True,
            monitored_category_slug="laptops",
            cadence_seconds=86_400,
        )
        assert monitored.lifecycle == "monitored"  # ADR-010: approval activates
        assert competitor_service.get_profile(CTX, candidate.id)["source"] is not None
