"""The trends + customer voice use cases over in-memory doubles (Phase 10).

Proves the exit gate at the service layer: ingestion is idempotent (re-runs
report duplicates, never multiply), rejected payloads are counted not silently
dropped, the sanitizer runs BEFORE storage (the stored text is clean), theme
regeneration is deterministic and replaces its scope atomically, evidence
links are mandatory, and the privacy controls hold (text returned only where
reuse is permitted). Also: the audit trail records the ingestion decisions.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from marketpulse.application.services.trends import FeedbackService, TrendsService
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.audit import AuditAction
from marketpulse.domain.feedback import FeedbackItemPayload
from marketpulse.domain.trends import TrendSignalPayload
from tests.fakes import (
    FakeAuditForTrends,
    FakeClock,
    FakeFeedbackItemRepository,
    FakeFeedbackThemeRepository,
    FakeTrendRepository,
)

T0 = datetime(2026, 11, 25, 12, 0, 0, tzinfo=UTC)
TODAY = date(2026, 11, 25)
ORG = uuid.uuid4()
USER = uuid.uuid4()
CTX = TenantContext(organization_id=ORG, user_id=USER)


def _trend(**overrides) -> TrendSignalPayload:  # noqa: ANN003 - test helper
    values = {
        "topic": "ultrabook laptops",
        "geography": "US",
        "period_start": TODAY - timedelta(days=7),
        "period_end": TODAY,
        "source_name": "Google Trends",
        "source_url": None,
        "measure": "search_interest",
        "unit": "relative_0_100",
        "value": Decimal("62.5"),
        "methodology": "Normalized relative interest.",
        "limitations": "Sampled; not purchases.",
        "sample_metadata": None,
    }
    values.update(overrides)
    return TrendSignalPayload(**values)


def _item(**overrides) -> FeedbackItemPayload:  # noqa: ANN003 - test helper
    values = {
        "source_name": "PublicReviews",
        "source_url": "https://publicreviews.example/p/1",
        "external_ref": f"r-{uuid.uuid4().hex[:8]}",
        "published_at": TODAY - timedelta(days=1),
        "text": "Battery drains fast but the screen is great.",
        "permission_basis": "Public reviews; terms permit aggregation.",
        "reuse_permitted": True,
        "product_id": None,
        "category_slug": "laptops",
    }
    values.update(overrides)
    return FeedbackItemPayload(**values)


def _trend_service() -> tuple[TrendsService, FakeTrendRepository, FakeAuditForTrends]:
    trends = FakeTrendRepository()
    audit = FakeAuditForTrends()
    return TrendsService(trends=trends, audit=audit, clock=FakeClock(T0)), trends, audit


def _feedback_service() -> tuple[
    FeedbackService, FakeFeedbackItemRepository, FakeFeedbackThemeRepository, FakeAuditForTrends
]:
    items = FakeFeedbackItemRepository()
    themes = FakeFeedbackThemeRepository()
    audit = FakeAuditForTrends()
    return (
        FeedbackService(items=items, themes=themes, audit=audit, clock=FakeClock(T0)),
        items,
        themes,
        audit,
    )


class TestTrendIngestion:
    def test_creates_and_carries_provenance(self) -> None:
        service, trends, audit = _trend_service()
        outcome = service.ingest(CTX, [_trend()])
        assert outcome == {"created": 1, "duplicates": 0, "rejected": 0} or (
            outcome.created == 1 and outcome.duplicates == 0 and outcome.rejected == 0
        )
        rows = service.list(CTX)
        assert len(rows) == 1
        row = rows[0]
        # the exit gate: source/date/geography/methodology/limitations present
        assert row.source_name == "Google Trends"
        assert row.geography == "US"
        assert row.methodology and row.limitations
        assert row.collected_at == T0
        assert audit.recorded[0]["action"] == AuditAction.TRENDS_INGESTED

    def test_reingestion_is_idempotent(self) -> None:
        service, _, _ = _trend_service()
        first = service.ingest(CTX, [_trend()])
        second = service.ingest(CTX, [_trend(value=Decimal("80"))])  # same key!
        assert first.created == 1
        assert second.created == 0 and second.duplicates == 1
        assert len(service.list(CTX)) == 1  # the exit gate: no duplicates

    def test_invalid_payloads_rejected_counted(self) -> None:
        service, _, audit = _trend_service()
        outcome = service.ingest(CTX, [_trend(methodology="")])  # FR-050 violation
        assert outcome.rejected == 1 and outcome.created == 0
        assert audit.recorded == []  # a rejected batch is not a decision audit

    def test_filters_and_detail(self) -> None:
        service, _, _ = _trend_service()
        service.ingest(CTX, [_trend(), _trend(topic="gaming laptops", geography="DE")])
        assert len(service.list(CTX, geography="DE")) == 1
        row = service.list(CTX)[0]
        fetched = service.get(CTX, row.id)
        assert fetched.topic == row.topic


class TestFeedbackIngestion:
    def test_sanitizes_before_storage(self) -> None:
        service, items, _, audit = _feedback_service()
        outcome = service.ingest(
            CTX,
            [_item(text="Contact me at a@b.com, the hinge broke. Call +1 555 123 4567.")],
        )
        assert outcome.created == 1
        stored = items.list_for_scope(
            CTX.organization_id, product_id=None, category_slug="laptops"
        )[0]
        assert "@" not in stored.text and "555" not in stored.text
        assert "hinge broke" in stored.text  # the signal survives
        assert audit.recorded[0]["action"] == AuditAction.FEEDBACK_INGESTED

    def test_reingestion_idempotent_by_external_ref(self) -> None:
        service, _, _, _ = _feedback_service()
        payload = _item()
        first = service.ingest(CTX, [payload])
        second = service.ingest(CTX, [payload])
        assert first.created == 1
        assert second.created == 0 and second.duplicates == 1

    def test_permission_basis_required(self) -> None:
        service, _, _, _ = _feedback_service()
        outcome = service.ingest(CTX, [_item(permission_basis="")])  # FR-051
        assert outcome.rejected == 1 and outcome.created == 0

    def test_privacy_controls_on_read(self) -> None:
        service, _, _, _ = _feedback_service()
        service.ingest(
            CTX,
            [_item(reuse_permitted=True), _item(reuse_permitted=False)],
        )
        rows = service.list_items(CTX)
        included = {r["text_included"] for r in rows}
        assert included == {True, False}
        hidden = next(r for r in rows if not r["text_included"])
        assert hidden["text"] is None  # metadata only — the §14 privacy control


class TestThemeRegeneration:
    def test_deterministic_and_replacing(self) -> None:
        service, items, themes, _ = _feedback_service()
        service.ingest(CTX, [_item() for _ in range(3)])
        first = service.regenerate_themes(CTX, product_id=None, category_slug="laptops")
        count_first = themes.list(CTX.organization_id, category_slug="laptops")
        assert first["themes"] == len(count_first) > 0
        # SAME items → SAME themes (ADR-009 determinism), no duplicates
        second = service.regenerate_themes(CTX, product_id=None, category_slug="laptops")
        after = themes.list(CTX.organization_id, category_slug="laptops")
        assert second["themes"] == len(after) == len(count_first)
        assert {t.theme for t in after} == {t.theme for t in count_first}

    def test_new_items_change_themes(self) -> None:
        service, items, themes, _ = _feedback_service()
        service.ingest(CTX, [_item(text="great keyboard, worth the price")])
        service.regenerate_themes(CTX, product_id=None, category_slug="laptops")
        before = {t.theme for t in themes.list(CTX.organization_id, category_slug="laptops")}
        service.ingest(CTX, [_item(text="the fan noise is terrible")])
        service.regenerate_themes(CTX, product_id=None, category_slug="laptops")
        after = {t.theme for t in themes.list(CTX.organization_id, category_slug="laptops")}
        assert "noise" in after and "noise" not in before

    def test_links_and_labels(self) -> None:
        service, items, themes, _ = _feedback_service()
        created = service.ingest(
            CTX,
            [_item(text="battery drains fast") for _ in range(2)],
        )
        assert created.created == 2
        service.regenerate_themes(CTX, product_id=None, category_slug="laptops")
        battery = next(
            t
            for t in themes.list(CTX.organization_id, category_slug="laptops")
            if t.theme == "battery life"
        )
        # FR-052: links to the underlying items; FR-053: small-sample labelling
        assert len(battery.evidence_item_ids) == 2
        assert battery.sample_size == 2 and battery.is_small_sample
        assert battery.method == "keyword-lexicon" and battery.extractor_version == 1
        assert "not representative surveys" in battery.limitations

    def test_empty_scope_yields_zero_themes(self) -> None:
        service, _, _, _ = _feedback_service()
        outcome = service.regenerate_themes(CTX, product_id=None, category_slug="empty")
        assert outcome["themes"] == 0 and outcome["items_considered"] == 0
