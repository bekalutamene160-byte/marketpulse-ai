"""Global trends domain (Phase 10, blueprint §10.4 + FR-050 + §7.4).

The rules of the house, stated once:

- **A trend signal is EXTERNAL evidence, never local sales** (§10.4 + §13.6):
  the record carries topic, geography, period, source, measure, unit, sample
  metadata (when the source provides it), collection date, methodology, and
  limitations — all REQUIRED except sample metadata. The unit vocabulary
  (`relative_0_100` and friends) exists precisely so a chart cannot masquerade
  as units sold: a relative-interest number is labelled at the data layer.
- **Ingestion is idempotent** (§7.5): the dedupe key is deterministic from the
  source's own identity — the same (topic, geography, period, source) ingested
  twice is ONE signal, and the second insert reports a duplicate (a NORMAL
  outcome, like Phase 9's alert dedupe).
- **Methodology and limitations are not optional** (FR-050): Google-Trends-like
  data is sampled and normalized relative interest — the source's own words
  about what the number means travel WITH the number.
- This module is PURE: no I/O, no frameworks.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from marketpulse.domain.web_collection import UrlPolicyError, validate_public_url

# --- closed vocabularies ------------------------------------------------------


class TrendMeasure(StrEnum):
    """What the number measures (§10.4). Only honest measures ship."""

    SEARCH_INTEREST = "search_interest"
    #: v8.2: news-coverage volume from free news APIs (GDELT / Google News).
    #: Coverage volume is NOT interest and NOT sales — it gets its own measure
    #: so the UI can label it honestly instead of masquerading as demand.
    NEWS_COVERAGE = "news_coverage"


class TrendUnit(StrEnum):
    """The number's unit — the anti-masquerade field (§10.4/§13.6)."""

    #: Google-Trends-style normalized relative interest in [0, 100].
    RELATIVE_0_100 = "relative_0_100"
    #: v8.2: matching articles per week (a count, directly from the source).
    ARTICLES_PER_WEEK = "articles/week"


#: A generic label for the Global Trends surface; each row still carries its
#: precise measure and unit, because the page can mix search and news signals.
NOT_SALES_LABEL = "External technology signals — not sales data"

#: The stable, user-facing honesty label for coverage-volume data (v8.2).
NEWS_COVERAGE_LABEL = "News coverage volume — not sales data"


# --- stable error codes (18.1) -------------------------------------------------

TREND_INVALID_PAYLOAD = "TREND_INVALID_PAYLOAD"
TREND_NOT_FOUND = "TREND_NOT_FOUND"


class TrendError(Exception):
    """A trend rule violation — PERMANENT, never retried (18.2)."""

    def __init__(self, message: str, *, error_code: str) -> None:
        super().__init__(message)
        self.message = message
        self.error_code = error_code


# --- the normalized contract (ADR-011: connectors normalize into it) -----------


@dataclass(frozen=True, slots=True)
class TrendSignalPayload:
    """One external trend signal, normalized (§10.4's required fields)."""

    topic: str
    geography: str  # ISO 3166 country/region code, e.g. "US"
    period_start: date
    period_end: date
    source_name: str
    source_url: str | None
    measure: str  # TrendMeasure value
    unit: str  # TrendUnit value
    value: Decimal
    methodology: str
    limitations: str
    sample_metadata: dict[str, Any] | None  # sample size etc., when provided


def validate_payload(payload: TrendSignalPayload) -> list[str]:
    """The FR-050 contract as validation errors (empty list = valid)."""
    problems: list[str] = []
    if not payload.topic.strip():
        problems.append("topic is required")
    if not payload.geography.strip():
        problems.append("geography is required")
    if payload.period_end < payload.period_start:
        problems.append("period_end cannot precede period_start")
    if not payload.source_name.strip():
        problems.append("source_name is required")
    manual_source = payload.source_name.strip().casefold() in {"manual", "manual entry"}
    if manual_source and not payload.source_url:
        problems.append("source_url is required for manual trend entries")
    if payload.source_url is not None:
        try:
            validate_public_url(payload.source_url)
        except UrlPolicyError:
            problems.append("source_url must be a public http(s) URL without embedded credentials")
    if payload.measure not in {m.value for m in TrendMeasure}:
        problems.append(f"unknown measure {payload.measure!r}")
    if payload.unit not in {u.value for u in TrendUnit}:
        problems.append(f"unknown unit {payload.unit!r}")
    if payload.unit == TrendUnit.RELATIVE_0_100.value and not (
        Decimal(0) <= payload.value <= Decimal(100)
    ):
        problems.append("relative_0_100 values must be within [0, 100]")
    if not payload.methodology.strip():
        problems.append("methodology is required (FR-050)")
    if not payload.limitations.strip():
        problems.append("limitations are required (FR-050)")
    return problems


def dedupe_key(payload: TrendSignalPayload) -> str:
    """One signal per (topic, geography, period, source) — deterministic.

    Re-ingesting the same external fact (a provider redelivery, a re-run)
    rebuilds the SAME key, so idempotency is a database guarantee.
    """
    return (
        f"trend:{payload.topic.strip().lower()}:{payload.geography.strip().upper()}:"
        f"{payload.period_start.isoformat()}:{payload.period_end.isoformat()}:"
        f"{payload.source_name.strip().lower()}"
    )


def is_small_sample(payload: TrendSignalPayload) -> bool:
    """Whether the signal's own sample metadata says the sample is small.

    Trends often have NO sample metadata (Google Trends publishes none) — the
    honest answer is then False with the labelling handled by the UI ("sample
    size unknown"), never by inventing a number (FR-063's spirit).
    """
    if payload.sample_metadata is None:
        return False
    size = payload.sample_metadata.get("sample_size")
    return isinstance(size, int) and 0 < size < _SMALL_SAMPLE_THRESHOLD


#: Below this, samples are labelled small (§10.3's small/noisy rule).
_SMALL_SAMPLE_THRESHOLD = 5


@dataclass(frozen=True, slots=True)
class TrendSnapshot:
    """One ``trend_signals`` row (read shape)."""

    id: uuid.UUID
    organization_id: uuid.UUID
    topic: str
    geography: str
    period_start: date
    period_end: date
    source_name: str
    source_url: str | None
    measure: str
    unit: str
    value: Decimal
    methodology: str
    limitations: str
    sample_metadata: dict[str, Any] | None
    is_small_sample: bool
    collected_at: datetime
    created_at: datetime
