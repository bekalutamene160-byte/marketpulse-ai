"""The opportunity engine use cases over in-memory doubles (Phase 11, §10.5).

Proves the exit gate at the service layer: refresh is deterministic (same
settings + inputs → same candidates/scores), review state SURVIVES refresh,
rejected candidates are never resurrected, the score written is reproducible
from the breakdown written (checked inside refresh), evidence links are
explicit and split supporting/contradicting, settings are validated, and every
decision lands in the audit trail.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from marketpulse.application.services.opportunities import OpportunityService
from marketpulse.core.errors import AppError
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.audit import AuditAction
from marketpulse.domain.opportunities import (
    DEFAULT_WEIGHTS,
    CategoryInputs,
    recompute_from_breakdown,
)
from tests.fakes import (
    FakeAuditForTrends,
    FakeClock,
    FakeOpportunityInputsProvider,
    FakeOpportunityRepository,
    FakeOpportunitySettingsRepository,
)

T0 = datetime(2026, 11, 25, 12, 0, 0, tzinfo=UTC)
ORG = uuid.uuid4()
USER = uuid.uuid4()
CTX = TenantContext(organization_id=ORG, user_id=USER)


def _inputs(**overrides) -> CategoryInputs:  # noqa: ANN003 - test helper
    values = {
        "category_slug": "laptops",
        "display_name": "Laptops",
        "business_fit": 0.8,
        "product_count": 1,
        "negative_themes": (("battery life", 6),),
        "positive_themes": (("display", 2),),
        "trend_signals": (("ultrabook laptops", 71.5, False),),
        "newest_evidence_at": T0 - timedelta(days=2),
    }
    values.update(overrides)
    return CategoryInputs(**values)


def _service() -> tuple[
    OpportunityService,
    FakeOpportunityRepository,
    FakeOpportunityInputsProvider,
    FakeOpportunitySettingsRepository,
    FakeAuditForTrends,
]:
    repository = FakeOpportunityRepository()
    provider = FakeOpportunityInputsProvider()
    settings = FakeOpportunitySettingsRepository()
    audit = FakeAuditForTrends()
    service = OpportunityService(
        opportunities=repository,
        settings=settings,
        inputs=provider,
        audit=audit,
        clock=FakeClock(T0),
    )
    return service, repository, provider, settings, audit


def _with_fit(
    service: OpportunityService, settings: FakeOpportunitySettingsRepository, slugs: list[str]
) -> None:
    settings.upsert(
        ORG,
        weights=dict(DEFAULT_WEIGHTS),
        fit_categories=[{"slug": slug, "display_name": slug.title(), "fit": 0.8} for slug in slugs],
        location="US",
        customer_segment=None,
        at=T0,
    )


class TestRefresh:
    def test_generates_candidates_with_breakdown(self) -> None:
        service, repository, provider, settings, audit = _service()
        _with_fit(service, settings, ["laptops"])
        provider.set(ORG, "laptops", _inputs())
        outcome = service.refresh(CTX)
        assert outcome.generated == 1 and outcome.skipped_rejected == 0
        rows = service.list(CTX)
        assert len(rows) == 1
        row = rows[0]
        assert row.status == "new" and row.score_version == 1
        assert len(row.factor_breakdown) == 6
        assert all("weight" in item and "available" in item for item in row.factor_breakdown)
        assert audit.recorded[0]["action"] == AuditAction.OPPORTUNITIES_REFRESHED

    def test_score_reproducible_from_stored_breakdown(self) -> None:
        service, _, provider, settings, _ = _service()
        _with_fit(service, settings, ["laptops"])
        provider.set(ORG, "laptops", _inputs())
        service.refresh(CTX)
        row = service.list(CTX)[0]
        reproduced = recompute_from_breakdown(row.factor_breakdown, DEFAULT_WEIGHTS)
        assert reproduced == row.score  # THE EXIT GATE, on stored rows

    def test_refresh_is_deterministic(self) -> None:
        service, _, provider, settings, _ = _service()
        _with_fit(service, settings, ["laptops"])
        provider.set(ORG, "laptops", _inputs())
        first = service.refresh(CTX)
        row_first = service.list(CTX)[0]
        second = service.refresh(CTX)
        row_second = service.list(CTX)[0]
        assert first.generated == 1 and second.generated == 0  # upsert, not insert
        assert row_second.score == row_first.score
        assert row_second.factor_breakdown == row_first.factor_breakdown

    def test_review_state_survives_refresh(self) -> None:
        service, repository, provider, settings, _ = _service()
        _with_fit(service, settings, ["laptops"])
        provider.set(ORG, "laptops", _inputs())
        service.refresh(CTX)
        row = service.list(CTX)[0]
        service.set_status(CTX, row.id, status="under_review", owner_notes="check suppliers")
        service.refresh(CTX)
        after = repository.find_by_category(ORG, "laptops")
        assert after is not None
        assert after.status == "under_review"
        assert after.owner_notes == "check suppliers"

    def test_rejected_never_resurrected(self) -> None:
        service, _, provider, settings, _ = _service()
        _with_fit(service, settings, ["laptops"])
        provider.set(ORG, "laptops", _inputs())
        service.refresh(CTX)
        row = service.list(CTX)[0]
        service.set_status(CTX, row.id, status="rejected")
        provider.set(ORG, "laptops", _inputs(product_count=0))  # even better data now
        outcome = service.refresh(CTX)
        assert outcome.skipped_rejected == 1 and outcome.generated == 0
        after = service.list(CTX, status="rejected")
        assert len(after) == 1 and after[0].score == row.score  # untouched

    def test_evidence_links_replaced_and_typed(self) -> None:
        service, _, provider, settings, _ = _service()
        _with_fit(service, settings, ["laptops"])
        provider.set(ORG, "laptops", _inputs())
        service.refresh(CTX)
        row = service.list(CTX)[0]
        evidence = service.evidence(CTX, row.id)
        kinds = {item["kind"] for item in evidence}
        assert kinds == {"supporting", "contradicting"}
        types = {item["source_type"] for item in evidence}
        assert types == {"local_gap", "feedback_theme", "trend_signal", "owner_input"}

    def test_empty_fit_list_yields_nothing(self) -> None:
        service, _, _, settings, _ = _service()
        settings.upsert(
            ORG,
            weights=dict(DEFAULT_WEIGHTS),
            fit_categories=[],
            location=None,
            customer_segment=None,
            at=T0,
        )
        outcome = service.refresh(CTX)
        assert outcome.generated == 0
        assert service.list(CTX) == []


class TestReview:
    def test_status_vocabulary_enforced(self) -> None:
        service, _, provider, settings, _ = _service()
        _with_fit(service, settings, ["laptops"])
        provider.set(ORG, "laptops", _inputs())
        service.refresh(CTX)
        row = service.list(CTX)[0]
        for bad in ("maybe", "auto_accept", ""):
            with pytest.raises(AppError):
                service.set_status(CTX, row.id, status=bad)
        accepted = service.set_status(CTX, row.id, status="accepted", owner_notes="go")
        assert accepted.status == "accepted" and accepted.owner_notes == "go"

    def test_status_audited(self) -> None:
        service, _, provider, settings, audit = _service()
        _with_fit(service, settings, ["laptops"])
        provider.set(ORG, "laptops", _inputs())
        service.refresh(CTX)
        audit.recorded.clear()
        row = service.list(CTX)[0]
        service.set_status(CTX, row.id, status="accepted")
        assert audit.recorded[0]["action"] == AuditAction.OPPORTUNITY_STATUS_CHANGED


class TestSettings:
    def test_defaults_when_never_edited(self) -> None:
        service, _, _, _, _ = _service()
        snapshot = service.get_settings(CTX)
        assert snapshot.weights == DEFAULT_WEIGHTS
        assert snapshot.fit_categories == []

    def test_weights_validated(self) -> None:
        service, _, _, _, _ = _service()
        bad = dict(DEFAULT_WEIGHTS)
        bad["local_gap"] = -1
        with pytest.raises(AppError):
            service.update_settings(
                CTX, weights=bad, fit_categories=[], location=None, customer_segment=None
            )

    def test_fit_categories_validated(self) -> None:
        service, _, _, _, _ = _service()
        for bad in (
            [{"slug": "", "fit": 0.5}],
            [{"slug": "a", "fit": 0.5}, {"slug": "a", "fit": 0.9}],  # duplicate
            [{"slug": "a", "fit": 2.0}],  # out of range
        ):
            with pytest.raises(AppError):
                service.update_settings(
                    CTX,
                    weights=dict(DEFAULT_WEIGHTS),
                    fit_categories=bad,
                    location=None,
                    customer_segment=None,
                )

    def test_update_audited_and_persisted(self) -> None:
        service, _, _, settings_repo, audit = _service()
        snapshot = service.update_settings(
            CTX,
            weights=dict(DEFAULT_WEIGHTS),
            fit_categories=[{"slug": "laptops", "display_name": "Laptops", "fit": 0.9}],
            location="US",
            customer_segment="prosumers",
        )
        assert snapshot.fit_categories[0]["slug"] == "laptops"
        assert settings_repo.get(ORG) is not None
        assert audit.recorded[0]["action"] == AuditAction.OPPORTUNITY_SETTINGS_UPDATED
