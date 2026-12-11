"""The trends + customer voice policy over pure inputs (Phase 10, §10.3/10.4).

Proves the exit gate at the data layer: FR-050's required metadata, the
anti-masquerade unit rule, deterministic dedupe keys, the sanitizer's privacy
filtering, the extractor's determinism + evidence links + small-sample
labelling, and the stance rules.
"""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from decimal import Decimal

from marketpulse.domain.feedback import (
    SMALL_SAMPLE_THRESHOLD,
    THEME_LIMITATIONS,
    FeedbackItemPayload,
    extract_themes,
    sanitize_text,
    scope_key,
    validate_payload,
)
from marketpulse.domain.feedback import (
    dedupe_key as feedback_dedupe_key,
)
from marketpulse.domain.trends import (
    NOT_SALES_LABEL,
    TrendSignalPayload,
    is_small_sample,
)
from marketpulse.domain.trends import (
    dedupe_key as trend_dedupe_key,
)
from marketpulse.domain.trends import (
    validate_payload as validate_trend,
)

TODAY = date(2026, 11, 25)


def _trend(**overrides) -> TrendSignalPayload:  # noqa: ANN003 - test helper
    values = {
        "topic": "ultrabook laptops",
        "geography": "US",
        "period_start": TODAY - timedelta(days=7),
        "period_end": TODAY,
        "source_name": "Google Trends",
        "source_url": "https://trends.google.com/trends/explore?q=ultrabook",
        "measure": "search_interest",
        "unit": "relative_0_100",
        "value": Decimal("62.5"),
        "methodology": "Normalized relative search interest over the period.",
        "limitations": "Sampled; not absolute volume; not proof of purchases.",
        "sample_metadata": None,
    }
    values.update(overrides)
    return TrendSignalPayload(**values)


def _item(**overrides) -> FeedbackItemPayload:  # noqa: ANN003 - test helper
    values = {
        "source_name": "PublicReviews",
        "source_url": "https://publicreviews.example/p/12345",
        "external_ref": "r-12345",
        "published_at": TODAY - timedelta(days=1),
        "text": "Battery drains fast but the screen is great.",
        "permission_basis": "Public reviews; terms permit aggregation with attribution.",
        "reuse_permitted": True,
        "product_id": None,
        "category_slug": "laptops",
    }
    values.update(overrides)
    return FeedbackItemPayload(**values)


class TestTrendContract:
    def test_valid_payload_passes(self) -> None:
        assert validate_trend(_trend()) == []

    def test_methodology_and_limitations_are_required(self) -> None:
        # FR-050: the source's words about the number travel WITH the number
        problems = validate_trend(_trend(methodology="  "))
        assert any("methodology" in p for p in problems)
        problems = validate_trend(_trend(limitations=""))
        assert any("limitations" in p for p in problems)

    def test_manual_trend_entry_requires_source_citation(self) -> None:
        problems = validate_trend(_trend(source_name="Manual entry", source_url=None))
        assert any(
            "source_url is required for manual trend entries" in problem for problem in problems
        )
        assert (
            validate_trend(
                _trend(source_name="Manual entry", source_url="https://source.example/report")
            )
            == []
        )

    def test_source_url_must_be_http_or_https_without_credentials(self) -> None:
        assert any(
            "source_url" in problem
            for problem in validate_trend(_trend(source_url="javascript:alert(1)"))
        )
        assert any(
            "source_url" in problem
            for problem in validate_trend(_trend(source_url="https://user:pass@example.com/trends"))
        )

    def test_unknown_measure_or_unit_rejected(self) -> None:
        assert validate_trend(_trend(measure="sales_units")) != []
        assert validate_trend(_trend(unit="units_sold")) != []

    def test_relative_values_bounded(self) -> None:
        assert validate_trend(_trend(value=Decimal("150"))) != []
        assert validate_trend(_trend(value=Decimal("-1"))) != []

    def test_period_ordering(self) -> None:
        assert validate_trend(_trend(period_end=TODAY - timedelta(days=10))) != []

    def test_dedupe_key_deterministic_and_normalized(self) -> None:
        # re-ingesting the same external fact rebuilds the SAME key
        a = trend_dedupe_key(_trend())
        b = trend_dedupe_key(_trend(source_name="google trends ", geography="us"))
        assert a == b  # whitespace/case normalization
        assert a != trend_dedupe_key(_trend(topic="gaming laptops"))

    def test_small_sample_only_from_real_metadata(self) -> None:
        # no sample metadata → NOT labelled small (never invent a number)
        assert not is_small_sample(_trend())
        assert is_small_sample(_trend(sample_metadata={"sample_size": 3}))
        assert not is_small_sample(_trend(sample_metadata={"sample_size": 9000}))

    def test_not_sales_label_is_stable(self) -> None:
        assert NOT_SALES_LABEL == "External technology signals — not sales data"


class TestSanitizer:
    def test_strips_pii_before_storage(self) -> None:
        text = sanitize_text(
            "Email me at jane.doe@acme.com or +1 (555) 123-4567. "
            "See https://photos.example/x. The hinge broke though."
        )
        assert "@" not in text
        assert "555" not in text
        assert "http" not in text
        assert "hinge broke" in text  # the signal survives

    def test_collapses_whitespace(self) -> None:
        assert sanitize_text("  a\n b\t c  ") == "a b c"


class TestFeedbackContract:
    def test_valid_payload_passes(self) -> None:
        assert validate_payload(_item()) == []

    def test_manual_feedback_entry_requires_source_citation(self) -> None:
        problems = validate_payload(_item(source_name="Manual entry", source_url=None))
        assert any(
            "source_url is required for manual feedback entries" in problem for problem in problems
        )
        assert (
            validate_payload(
                _item(source_name="Manual entry", source_url="https://source.example/review")
            )
            == []
        )

    def test_original_source_url_must_be_http_or_https(self) -> None:
        assert any(
            "source_url" in problem
            for problem in validate_payload(_item(source_url="javascript:alert(1)"))
        )
        assert any(
            "source_url" in problem
            for problem in validate_payload(
                _item(source_url="https://user:pass@example.com/review")
            )
        )

    def test_permission_basis_required(self) -> None:
        # FR-051: only permitted sources, and the basis is recorded
        assert any("permission_basis" in p for p in validate_payload(_item(permission_basis="")))

    def test_association_required(self) -> None:
        assert validate_payload(_item(product_id=None, category_slug=None)) != []

    def test_dedupe_key_deterministic(self) -> None:
        assert feedback_dedupe_key("PublicReviews", "r-1") == feedback_dedupe_key(
            "publicreviews", "r-1"
        )
        assert feedback_dedupe_key("A", "r-1") != feedback_dedupe_key("A", "r-2")

    def test_scope_key_handles_nulls(self) -> None:
        assert scope_key(product_id=uuid.uuid4(), category_slug=None).startswith("product:")
        assert scope_key(product_id=None, category_slug="laptops").startswith("category:")
        assert scope_key(product_id=None, category_slug=None) == "global"


class TestThemeExtraction:
    def _items(self) -> list[tuple[uuid.UUID, str]]:
        return [
            (uuid.uuid4(), "Battery drains fast, terrible battery."),
            (uuid.uuid4(), "Battery life is great, all day."),
            (uuid.uuid4(), "The hinge broke, flimsy build quality."),
            (uuid.uuid4(), "Worth the price, great value."),
        ]

    def test_deterministic(self) -> None:
        items = self._items()
        first = extract_themes(items)
        second = extract_themes(list(reversed(items)))
        assert [(t.theme, t.stance, t.sample_size) for t in first] == [
            (t.theme, t.stance, t.sample_size) for t in second
        ]

    def test_links_evidence_items(self) -> None:
        # FR-052: an insight without its evidence links is invalid
        items = self._items()
        battery = next(t for t in extract_themes(items) if t.theme == "battery life")
        assert battery.sample_size == 2
        linked_ids = {str(i) for i in battery.evidence_item_ids}
        expected = {str(i) for i, text in items if "battery" in text.lower()}
        assert linked_ids == expected

    def test_stance_from_text_not_keywords(self) -> None:
        # the v1 bug (stance over keywords made everything neutral) stays dead
        items = self._items()
        themes = {t.theme: t for t in extract_themes(items)}
        assert themes["build quality"].stance == "negative"
        assert themes["price and value"].stance == "positive"

    def test_small_samples_labelled(self) -> None:
        assert SMALL_SAMPLE_THRESHOLD == 5
        items = self._items()
        themes = extract_themes(items)
        assert all(t.is_small_sample for t in themes)  # 1-2 items each
        big = extract_themes(
            [(uuid.uuid4(), "battery drains fast") for _ in range(6)]  # distinct items
        )
        battery = next(t for t in big if t.theme == "battery life")
        assert battery.sample_size == 6 and not battery.is_small_sample

    def test_confidence_monotone_and_capped(self) -> None:
        small_conf = extract_themes([(uuid.uuid4(), "battery drains fast") for _ in range(3)])[
            0
        ].confidence
        big_conf = extract_themes([(uuid.uuid4(), "battery drains fast") for _ in range(6)])[
            0
        ].confidence
        assert small_conf < big_conf <= Decimal("1.0000")

    def test_no_match_no_theme(self) -> None:
        # the honest outcome is fewer themes, not invented ones
        assert extract_themes([(uuid.uuid4(), "something entirely unrelated here")]) == []

    def test_limitations_carry_the_method_honesty(self) -> None:
        assert "not representative surveys" in THEME_LIMITATIONS
        assert "keyword matching" in THEME_LIMITATIONS
