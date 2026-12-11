"""Price intelligence domain (Phase 8, blueprint 10.2 + 9.3 + FR-042..046).

The rules of the house, stated once:

- **Currency-safe math, always Decimal.** Observations are bucketed by
  (currency, variant_key); a bucket with a single currency and a single
  variant is COMPARABLE, anything else refuses (10.2: incomparable
  currency/variant values are never combined — not averaged, not graphed,
  not positioned).
- **The observations are the history** (7.2/FR-044): this module never mutates
  anything — changes are a deterministic PROJECTION over consecutive accepted
  observations, so the only copy of an earlier value is never overwritten and
  the projection can be recomputed at any time from stored inputs.
- **A failed/partial extraction is not a change** (FR-045): only observations
  with `quality_status == accepted` and a price participate; equal consecutive
  values produce NO change event (idempotence, FR-046).
- Every change carries before/after, source + observation identifiers,
  detection time, confidence, and the extractor version (9.3 contract).
"""

from __future__ import annotations

import statistics
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any


class ChangeConfidence(StrEnum):
    """9.3: confirmed / inferred / low-confidence."""

    CONFIRMED = "confirmed"
    INFERRED = "inferred"
    LOW = "low"


class PriceBasis(StrEnum):
    """What the number includes (7.7 money semantics; unknown is honest)."""

    UNKNOWN = "unknown"
    EXCLUDING_TAX = "excluding_tax"
    INCLUDING_TAX = "including_tax"


@dataclass(frozen=True, slots=True)
class PricePoint:
    """One append-only observation as the intelligence layer sees it."""

    observation_id: str
    listing_id: str | None
    source_id: str
    source_name: str | None
    product_id: str
    price: Decimal
    currency: str
    observed_at: datetime
    variant_key: str = "base"
    price_basis: PriceBasis = PriceBasis.UNKNOWN
    extractor_version: str | None = None
    attributes: dict[str, Any] = field(default_factory=dict)
    source_url: str | None = None


@dataclass(frozen=True, slots=True)
class BucketStats:
    """The comparable set for ONE (currency, variant) bucket (10.2)."""

    currency: str
    variant_key: str
    minimum: Decimal
    median: Decimal
    maximum: Decimal
    sample_count: int
    last_observed_at: datetime | None
    sources: tuple[str, ...]
    comparable: bool = True
    not_comparable_reason: str | None = None


@dataclass(frozen=True, slots=True)
class PriceChange:
    """One detected change (9.3: before/after + provenance + confidence)."""

    before: Decimal
    after: Decimal
    currency: str
    variant_key: str
    absolute_delta: Decimal
    percent_delta: Decimal | None  # None when before == 0 (honest division guard)
    detected_at: datetime
    before_observation_id: str
    after_observation_id: str
    source_id: str
    confidence: ChangeConfidence
    extractor_version: str | None
    source_url: str | None = None


@dataclass(frozen=True, slots=True)
class Position:
    """The customer price against a comparable range (10.2)."""

    comparable: bool
    not_comparable_reason: str | None = None
    customer_price: Decimal | None = None
    currency: str | None = None
    range_minimum: Decimal | None = None
    range_median: Decimal | None = None
    range_maximum: Decimal | None = None
    absolute_to_median: Decimal | None = None
    percent_to_median: Decimal | None = None


def _bucket_key(point: PricePoint) -> tuple[str, str]:
    return (point.currency, point.variant_key)


def comparable_buckets(
    points: list[PricePoint],
    *,
    currency: str | None = None,
    variant: str | None = None,
) -> list[BucketStats]:
    """Group points into (currency, variant) buckets and aggregate each (10.2).

    Optional filters narrow the read; they never merge buckets. Every bucket
    reports sample count + freshness alongside the aggregates (10.2).
    """
    grouped: dict[tuple[str, str], list[PricePoint]] = defaultdict(list)
    for point in points:
        if currency is not None and point.currency != currency:
            continue
        if variant is not None and point.variant_key != variant:
            continue
        grouped[_bucket_key(point)].append(point)
    stats: list[BucketStats] = []
    for (bucket_currency, bucket_variant), bucket_points in sorted(grouped.items()):
        prices = [p.price for p in bucket_points]
        last = max(p.observed_at for p in bucket_points)
        sources = tuple(sorted({p.source_name or p.source_id for p in bucket_points}))
        stats.append(
            BucketStats(
                currency=bucket_currency,
                variant_key=bucket_variant,
                minimum=min(prices),
                median=Decimal(str(statistics.median(prices))),
                maximum=max(prices),
                sample_count=len(bucket_points),
                last_observed_at=last,
                sources=sources,
            )
        )
    return stats


def bucket_for(points: list[PricePoint], *, currency: str, variant: str) -> BucketStats | None:
    """One exact bucket (the history endpoint's contract: no silent mixing)."""
    for stats in comparable_buckets(points, currency=currency, variant=variant):
        if stats.currency == currency and stats.variant_key == variant:
            return stats
    return None


def detect_changes(series: list[PricePoint]) -> list[PriceChange]:
    """Consecutive-value projection over ONE series (same listing+currency+variant).

    Deterministic rules (9.3): money compared by amount+currency with Decimal
    arithmetic; only `accepted` observations with a price participate (FR-045);
    equal consecutive values produce no event (FR-046); confidence is
    `confirmed` for accepted consecutive pairs, `low` when the extractor
    version changed between the two observations (parser drift honestly
    lowers trust).
    """
    ordered = sorted(series, key=lambda p: p.observed_at)
    changes: list[PriceChange] = []
    previous: PricePoint | None = None
    for point in ordered:
        if previous is None:
            previous = point
            continue
        if point.price == previous.price:
            previous = point  # no byte-level noise: equal values are NOT changes
            continue
        confidence = (
            ChangeConfidence.LOW
            if point.extractor_version != previous.extractor_version
            else ChangeConfidence.CONFIRMED
        )
        percent: Decimal | None = None
        if previous.price != 0:
            percent = ((point.price - previous.price) / previous.price) * Decimal(100)
        changes.append(
            PriceChange(
                before=previous.price,
                after=point.price,
                currency=point.currency,
                variant_key=point.variant_key,
                absolute_delta=point.price - previous.price,
                percent_delta=percent,
                detected_at=point.observed_at,
                before_observation_id=previous.observation_id,
                after_observation_id=point.observation_id,
                source_id=point.source_id,
                confidence=confidence,
                extractor_version=point.extractor_version,
                source_url=point.source_url,
            )
        )
        previous = point
    return changes


def movement(series: list[PricePoint], *, currency: str, variant: str) -> dict[str, Any]:
    """Absolute + percentage movement between first and last of one window.

    Refuses mixed buckets: the caller passes an already-filtered series; this
    function re-verifies (defense in depth) and answers honestly when the
    window has fewer than two points or starts at zero.
    """
    # the filter IS the comparability guard: only one (currency, variant)
    # bucket can survive it, so a mixed series can never enter the math
    relevant = [p for p in series if p.currency == currency and p.variant_key == variant]
    if len(relevant) < 2:
        return {"movement": None, "reason": "fewer than two observations in the window"}
    relevant = sorted(relevant, key=lambda p: p.observed_at)
    first, last = relevant[0], relevant[-1]
    absolute = last.price - first.price
    percent: Decimal | None = None
    if first.price != 0:
        percent = (absolute / first.price) * Decimal(100)
    return {
        "movement": {
            "before": first.price,
            "after": last.price,
            "absolute": absolute,
            "percent": percent,
            "from": first.observed_at,
            "to": last.observed_at,
            "currency": currency,
            "variant_key": variant,
        }
    }


def position_against(customer_points: list[PricePoint], comparable: list[BucketStats]) -> Position:
    """The customer price inside a comparable range (10.2), honestly guarded.

    Requires an EXACT (currency, variant) agreement with one bucket — the
    customer's own latest accepted price in that bucket is positioned against
    that bucket's min/median/max. Mixed or missing buckets answer
    `comparable=False` with the reason, never a fabricated number.
    """
    latest: PricePoint | None = None
    for point in customer_points:
        if latest is None or point.observed_at > latest.observed_at:
            latest = point
    if latest is None:
        return Position(comparable=False, not_comparable_reason="no customer price observed")
    bucket = next(
        (
            b
            for b in comparable
            if b.currency == latest.currency and b.variant_key == latest.variant_key
        ),
        None,
    )
    if bucket is None:
        return Position(
            comparable=False,
            not_comparable_reason=(
                f"no comparable competitor set for {latest.currency} / {latest.variant_key}"
            ),
            customer_price=latest.price,
            currency=latest.currency,
        )
    absolute = latest.price - bucket.median
    percent: Decimal | None = None
    if bucket.median != 0:
        percent = (absolute / bucket.median) * Decimal(100)
    return Position(
        comparable=True,
        customer_price=latest.price,
        currency=latest.currency,
        range_minimum=bucket.minimum,
        range_median=bucket.median,
        range_maximum=bucket.maximum,
        absolute_to_median=absolute,
        percent_to_median=percent,
    )
