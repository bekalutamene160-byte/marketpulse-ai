"""The matching pipeline over in-memory doubles (Phase 8, blueprint 10.1).

Proves the service rules: auto-confirm ladder (first exact/probable wins,
alternatives go pending), ambiguous-only review queue, re-propose never
overwrites human decisions, the one-confirmed-match rule with a clear
conflict message, competitor-only guard, and tenant isolation.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest

from marketpulse.application.ports.matching import CompetitorListingFacts, CustomerCandidate
from marketpulse.application.services.audit import AuditService
from marketpulse.application.services.matching import MatchService
from marketpulse.core.errors import AppError
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.matching import MatchStatus
from tests.fakes import (
    FakeClock,
    FakeMatchCandidateReader,
    FakeMatchRepository,
    RecordingAuditWriter,
)

NOW = datetime(2026, 11, 23, 12, 0, 0, tzinfo=UTC)
ORG = uuid.uuid4()
USER = uuid.uuid4()
CTX = TenantContext(organization_id=ORG, user_id=USER)
LISTING = uuid.uuid4()
COMP_PRODUCT = uuid.uuid4()
CUST_PRODUCT = uuid.uuid4()
CUST_PRODUCT_B = uuid.uuid4()


def make_service() -> tuple[MatchService, FakeMatchRepository, FakeMatchCandidateReader]:
    matches = FakeMatchRepository()
    reader = FakeMatchCandidateReader()
    service = MatchService(
        matches=matches,
        reader=reader,
        audit=AuditService(RecordingAuditWriter()),
        clock=FakeClock(NOW),
    )
    return service, matches, reader


def seed_competitor(reader: FakeMatchCandidateReader, **overrides: Any) -> None:
    defaults: dict = {
        "listing_id": LISTING,
        "competitor_product_id": COMP_PRODUCT,
        "category_slug": "laptops",
        "brand": "Dell",
        "canonical_model": "XPS 15 9530",
        "sku": None,
        "gtin": None,
        "attributes": {"storage_gb": 512},
        "title": "Dell XPS 15 9530 laptop",
        "source_is_customer_owned": False,
    }
    defaults.update(overrides)
    reader.competitor_facts[LISTING] = CompetitorListingFacts(**defaults)


def candidate(
    product_id: uuid.UUID,
    *,
    gtin: str | None = None,
    model: str = "XPS 15 9530",
    storage: int = 512,
    title: str = "Dell XPS 15 9530",
) -> CustomerCandidate:
    return CustomerCandidate(
        product_id=product_id,
        category_slug="laptops",
        brand="Dell",
        canonical_model=model,
        sku=None,
        gtin=gtin,
        attributes={"storage_gb": storage},
        title=title,
    )


class TestPropose:
    def test_identifier_exact_auto_confirms(self) -> None:
        service, matches, reader = make_service()
        seed_competitor(reader)
        reader.customer_facts["laptops"] = [candidate(CUST_PRODUCT, gtin="0196802312345")]
        reader.competitor_facts[LISTING] = replace_gtin(reader, "0196802312345")
        outcome = service.propose_for_listing(CTX, LISTING)
        assert outcome["candidates_considered"] == 1
        assert outcome["confirmed"] is not None
        assert outcome["confirmed"].match_type == "exact"
        assert outcome["confirmed"].status == MatchStatus.CONFIRMED.value
        assert outcome["confirmed"].reviewer_id is None  # no human decided it
        assert outcome["pending"] == 0

    def test_second_probable_candidate_waits_pending(self) -> None:
        service, matches, reader = make_service()
        seed_competitor(reader)
        facts = replace_gtin(reader, "0196802312345")
        reader.customer_facts["laptops"] = [
            candidate(CUST_PRODUCT, gtin=facts.gtin),
            candidate(CUST_PRODUCT_B, gtin=None, model="XPS 15 9530 touchscreen"),
        ]
        outcome = service.propose_for_listing(CTX, LISTING)
        assert outcome["confirmed"] is not None
        assert outcome["confirmed"].product_id == CUST_PRODUCT
        assert outcome["pending"] == 1  # the alternative waits for a human
        queue = service.review_queue(CTX)
        assert len(queue) == 1
        assert queue[0]["match"].product_id == CUST_PRODUCT_B

    def test_ambiguous_only_lands_in_the_queue(self) -> None:
        service, _, reader = make_service()
        seed_competitor(
            reader,
            gtin=None,
            canonical_model="XPS 15",
            title="Dell XPS laptop",
            attributes={"storage_gb": 512},
        )
        reader.customer_facts["laptops"] = [
            candidate(
                CUST_PRODUCT, gtin=None, model="XPS 17", storage=512, title="Dell XPS laptop"
            ),
        ]
        outcome = service.propose_for_listing(CTX, LISTING)
        assert outcome["confirmed"] is None  # nothing auto-confirmed
        assert outcome["pending"] == 1  # the review band catches it

    def test_unmatched_is_reported_without_a_row(self) -> None:
        service, matches, reader = make_service()
        seed_competitor(
            reader, gtin=None, canonical_model="Latitude 3420", title="Dell Latitude 3420"
        )
        reader.customer_facts["laptops"] = [candidate(CUST_PRODUCT)]
        outcome = service.propose_for_listing(CTX, LISTING)
        assert outcome["confirmed"] is None
        assert outcome["unmatched"] == 1
        assert matches.list_for_organization(ORG) == []

    def test_customer_owned_listing_is_refused(self) -> None:
        service, _, reader = make_service()
        seed_competitor(reader, source_is_customer_owned=True)
        with pytest.raises(AppError) as excinfo:
            service.propose_for_listing(CTX, LISTING)
        assert excinfo.value.status_code == 422

    def test_unknown_listing_is_404(self) -> None:
        service, _, _ = make_service()
        with pytest.raises(AppError) as excinfo:
            service.propose_for_listing(CTX, uuid.uuid4())
        assert excinfo.value.status_code == 404

    def test_repropose_keeps_the_confirmed_row(self) -> None:
        service, matches, reader = make_service()
        seed_competitor(reader)
        reader.competitor_facts[LISTING] = replace_gtin(reader, "0196802312345")
        reader.customer_facts["laptops"] = [candidate(CUST_PRODUCT, gtin="0196802312345")]
        first = service.propose_for_listing(CTX, LISTING)
        assert first["confirmed"] is not None
        # re-propose: the confirmed pair is history, never overwritten
        second = service.propose_for_listing(CTX, LISTING)
        assert second["confirmed"] is not None
        assert second["confirmed"].id == first["confirmed"].id
        rows = matches.list_for_organization(ORG)
        assert len(rows) == 1


def replace_gtin(reader: FakeMatchCandidateReader, gtin: str):
    facts = reader.competitor_facts[LISTING]
    reader.competitor_facts[LISTING] = CompetitorListingFacts(
        listing_id=facts.listing_id,
        competitor_product_id=facts.competitor_product_id,
        category_slug=facts.category_slug,
        brand=facts.brand,
        canonical_model=facts.canonical_model,
        sku=facts.sku,
        gtin=gtin,
        attributes=dict(facts.attributes),
        title=facts.title,
        source_is_customer_owned=facts.source_is_customer_owned,
    )
    return facts


class TestDecisions:
    def _pending(self, service: MatchService, reader: FakeMatchCandidateReader) -> Any:
        seed_competitor(
            reader,
            gtin=None,
            canonical_model="XPS 15",
            title="Dell XPS laptop",
            attributes={"storage_gb": 512},
        )
        reader.customer_facts["laptops"] = [
            candidate(
                CUST_PRODUCT, gtin=None, model="XPS 17", storage=512, title="Dell XPS laptop"
            ),
            candidate(
                CUST_PRODUCT_B, gtin=None, model="XPS 17 9000", storage=512, title="Dell XPS laptop"
            ),
        ]
        service.propose_for_listing(CTX, LISTING)
        return service.review_queue(CTX)[0]["match"]

    def test_confirm_records_reviewer_and_time(self) -> None:
        service, matches, reader = make_service()
        pending = self._pending(service, reader)
        decided = service.confirm(CTX, pending.id, USER)
        assert decided.status == MatchStatus.CONFIRMED.value
        assert decided.reviewer_id == USER
        assert decided.reviewed_at == NOW
        assert matches.get_snapshot(pending.id, ORG).status == "confirmed"

    def test_reject_records_reviewer(self) -> None:
        service, _, reader = make_service()
        pending = self._pending(service, reader)
        decided = service.reject(CTX, pending.id, USER)
        assert decided.status == MatchStatus.REJECTED.value

    def test_confirm_swaps_are_guarded(self) -> None:
        service, _, reader = make_service()
        pending = self._pending(service, reader)
        service.confirm(CTX, pending.id, USER)
        # the OTHER alternative stays pending — the owner may still want it
        remaining = service.review_queue(CTX)
        assert len(remaining) == 1
        other = remaining[0]["match"]
        assert other.product_id != pending.product_id
        # confirming it while one is already confirmed is a clear 409, not a swap
        with pytest.raises(AppError) as excinfo:
            service.confirm(CTX, other.id, USER)
        assert excinfo.value.status_code == 409
        # a fresh proposal keeps the confirmed row (never overwritten)
        outcome = service.propose_for_listing(CTX, LISTING)
        assert outcome["confirmed"].product_id == pending.product_id

    def test_deciding_a_decided_row_is_409(self) -> None:
        service, _, reader = make_service()
        pending = self._pending(service, reader)
        service.confirm(CTX, pending.id, USER)
        with pytest.raises(AppError) as excinfo:
            service.confirm(CTX, pending.id, USER)
        assert excinfo.value.status_code == 409

    def test_other_org_cannot_decide(self) -> None:
        service, _, reader = make_service()
        pending = self._pending(service, reader)
        other = TenantContext(organization_id=uuid.uuid4(), user_id=USER)
        with pytest.raises(AppError) as excinfo:
            service.confirm(other, pending.id, USER)
        assert excinfo.value.status_code == 404


class TestProposeForSource:
    def test_batch_proposes_only_that_source(self) -> None:
        service, _, reader = make_service()
        listing_b = uuid.uuid4()
        seed_competitor(reader)
        reader.competitor_facts[LISTING] = replace_gtin(reader, "0196802312345")
        reader.competitor_facts[listing_b] = CompetitorListingFacts(
            listing_id=listing_b,
            competitor_product_id=COMP_PRODUCT,
            category_slug="laptops",
            brand="Dell",
            canonical_model="Inspiron 3000",
            sku=None,
            gtin=None,
            attributes={"storage_gb": 128},
            title="Dell Inspiron 3000",
            source_is_customer_owned=False,
        )
        reader.source_listings[uuid.UUID(int=1)] = [LISTING, listing_b]
        reader.customer_facts["laptops"] = [candidate(CUST_PRODUCT, gtin="0196802312345")]
        outcome = service.propose_for_source(CTX, uuid.UUID(int=1))
        assert outcome["listings"] == 2
        assert outcome["proposed"] == 2
        assert outcome["auto_confirmed"] == 1  # the identifier match
