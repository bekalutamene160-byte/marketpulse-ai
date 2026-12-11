"""The price intelligence math over pure series (Phase 8, blueprint 10.2 + 9.3).

Proves the exit gate's hardest sentence — incomparable currency/variant values
are never combined — plus change detection, movement, and position guards.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from marketpulse.domain.price_intelligence import (
    BucketStats,
    ChangeConfidence,
    PriceBasis,
    PricePoint,
    bucket_for,
    comparable_buckets,
    detect_changes,
    movement,
    position_against,
)

T0 = datetime(2026, 11, 1, 12, 0, 0, tzinfo=UTC)


def point(
    price: str,
    *,
    currency: str = "USD",
    variant: str = "base",
    at: datetime = T0,
    source: str = "src-nexa",
    listing: str | None = "l-1",
    extractor: str | None = "web-jsonld-v1",
    source_url: str | None = None,
    quality_ok: bool = True,  # unused placeholder for clarity in tests
) -> PricePoint:
    del quality_ok  # only accepted points ever reach this layer
    return PricePoint(
        observation_id=f"obs-{price}-{at.isoformat()}",
        listing_id=listing,
        source_id=source,
        source_name="NexaTech",
        product_id="cust-1",
        price=Decimal(price),
        currency=currency,
        observed_at=at,
        variant_key=variant,
        price_basis=PriceBasis.UNKNOWN,
        extractor_version=extractor,
        source_url=source_url,
    )


class TestBuckets:
    def test_per_currency_and_variant_buckets(self) -> None:
        points = [
            point("799.00"),
            point("849.50", at=T0 + timedelta(days=1)),
            point("12000.00", currency="ETB"),
            point("749.00", variant="base[capacity=256]"),
        ]
        buckets = comparable_buckets(points)
        assert len(buckets) == 3  # never merged
        usd_base = next(b for b in buckets if b.currency == "USD" and b.variant_key == "base")
        assert usd_base.minimum == Decimal("799.00")
        assert usd_base.median == Decimal("824.25")
        assert usd_base.maximum == Decimal("849.50")
        assert usd_base.sample_count == 2
        assert usd_base.last_observed_at == T0 + timedelta(days=1)

    def test_filters_narrow_but_never_merge(self) -> None:
        points = [point("799.00"), point("12000.00", currency="ETB")]
        assert [b.currency for b in comparable_buckets(points, currency="USD")] == ["USD"]
        assert bucket_for(points, currency="ETB", variant="base") is not None
        assert bucket_for(points, currency="GBP", variant="base") is None


class TestChanges:
    def test_change_preserves_exact_source_url(self) -> None:
        rows = detect_changes(
            [
                point("100", at=T0, source_url="https://shop.example/product/old"),
                point(
                    "90",
                    at=T0.replace(day=T0.day + 1),
                    source_url="https://shop.example/product/old",
                ),
            ]
        )
        assert len(rows) == 1
        assert rows[0].source_url == "https://shop.example/product/old"

    def test_consecutive_projection_with_confidence(self) -> None:
        series = [
            point("799.00", at=T0),
            point("799.00", at=T0 + timedelta(days=1)),  # equal → NO event (FR-046)
            point("849.50", at=T0 + timedelta(days=2)),
            point("749.00", at=T0 + timedelta(days=3), extractor="web-jsonld-v2"),
        ]
        changes = detect_changes(series)
        assert len(changes) == 2
        first, second = changes
        assert first.before == Decimal("799.00") and first.after == Decimal("849.50")
        assert first.absolute_delta == Decimal("50.50")
        assert first.percent_delta == Decimal("50.50") / Decimal("799.00") * 100
        assert first.confidence is ChangeConfidence.CONFIRMED
        # extractor version changed between the pair → honest LOW confidence
        assert second.confidence is ChangeConfidence.LOW

    def test_percent_guard_at_zero(self) -> None:
        series = [point("0.00", at=T0), point("100.00", at=T0 + timedelta(days=1))]
        changes = detect_changes(series)
        assert changes[0].percent_delta is None  # honest division guard

    def test_out_of_order_input_is_sorted(self) -> None:
        series = [
            point("849.50", at=T0 + timedelta(days=2)),
            point("799.00", at=T0),
        ]
        changes = detect_changes(series)
        assert changes[0].before == Decimal("799.00")


class TestMovement:
    def test_window_movement(self) -> None:
        series = [
            point("799.00", at=T0),
            point("849.50", at=T0 + timedelta(days=30)),
        ]
        result = movement(series, currency="USD", variant="base")
        assert result["movement"] is not None
        assert result["movement"]["absolute"] == Decimal("50.50")

    def test_other_buckets_never_enter_the_window(self) -> None:
        # an ETB observation cannot dilute the USD window: the filter IS the guard
        series = [
            point("799.00", at=T0),
            point("12000.00", currency="ETB", at=T0 + timedelta(days=1)),
            point("849.50", at=T0 + timedelta(days=30)),
        ]
        result = movement(series, currency="USD", variant="base")
        assert result["movement"] is not None
        assert result["movement"]["absolute"] == Decimal("50.50")

    def test_single_point_is_honest(self) -> None:
        result = movement([point("799.00")], currency="USD", variant="base")
        assert result["movement"] is None
        assert "fewer than two" in str(result["reason"])


class TestPosition:
    def test_comparable_position(self) -> None:
        customer = [point("899.00", source="src-cust", listing="l-cust")]
        buckets = [
            BucketStats(
                currency="USD",
                variant_key="base",
                minimum=Decimal("799.00"),
                median=Decimal("824.25"),
                maximum=Decimal("849.50"),
                sample_count=2,
                last_observed_at=T0,
                sources=("NexaTech",),
            )
        ]
        position = position_against(customer, buckets)
        assert position.comparable is True
        assert position.absolute_to_median == Decimal("74.75")
        assert position.percent_to_median is not None
        assert position.percent_to_median > 0

    def test_variant_mismatch_is_not_comparable(self) -> None:
        # customer's price is the 256GB variant; competitors observed the 512GB
        customer = [
            point("899.00", source="src-cust", listing="l-cust", variant="base[capacity=256]")
        ]
        buckets = [
            BucketStats(
                currency="USD",
                variant_key="base[capacity=512]",
                minimum=Decimal("799.00"),
                median=Decimal("824.25"),
                maximum=Decimal("849.50"),
                sample_count=2,
                last_observed_at=T0,
                sources=("NexaTech",),
            )
        ]
        position = position_against(customer, buckets)
        assert position.comparable is False
        assert "no comparable competitor set" in str(position.not_comparable_reason)

    def test_currency_mismatch_is_not_comparable(self) -> None:
        customer = [point("899.00", currency="ETB", source="src-cust", listing="l-cust")]
        buckets = [
            BucketStats(
                currency="USD",
                variant_key="base",
                minimum=Decimal("799.00"),
                median=Decimal("824.25"),
                maximum=Decimal("849.50"),
                sample_count=2,
                last_observed_at=T0,
                sources=("NexaTech",),
            )
        ]
        position = position_against(customer, buckets)
        assert position.comparable is False

    def test_no_customer_price_is_honest(self) -> None:
        position = position_against([], [])
        assert position.comparable is False
        assert "no customer price" in str(position.not_comparable_reason)
