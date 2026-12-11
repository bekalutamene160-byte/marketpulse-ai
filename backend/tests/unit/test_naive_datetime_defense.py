"""v9.8 regression tests: DB timestamps vs the UTC-aware clock.

Two live 500s in this class were found and fixed during the real-data E2E
verification walk (the owner would have hit both the moment real rows
existed):
  - GET /overview (freshness) — fixed in the router (v8 fix, pinned here);
  - GET /ops/overview (stale/due/lease comparisons) — fixed via _as_aware.
TIMESTAMP WITHOUT TIME ZONE columns come back NAIVE; the injected clock is
UTC-aware. Naive values are UTC by this codebase's write convention.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from marketpulse.api.v1.routers.overview import _FRESHNESS_WINDOWS, _freshness
from marketpulse.infrastructure.db.ops_repositories import _as_aware


def test_as_aware_promotes_naive_to_utc() -> None:
    naive = datetime(2026, 12, 10, 12, 0, 0)
    aware = _as_aware(naive)
    assert aware is not None
    assert aware.tzinfo is UTC
    assert aware.utcoffset() == timedelta(0)


def test_as_aware_keeps_aware_value_unchanged() -> None:
    aware = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)
    assert _as_aware(aware) is aware


def test_as_aware_passes_none_through() -> None:
    assert _as_aware(None) is None


def test_freshness_accepts_naive_timestamp() -> None:
    """The exact live crash: naive last_at minus aware now raised TypeError."""
    now = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)
    naive_last = datetime(2026, 12, 9, 12, 0, 0)  # 24 h old, UTC by convention
    window = _FRESHNESS_WINDOWS["competitors"][0]
    row = _freshness("competitors", rows=3, last_at=naive_last, now=now)
    assert row.freshness == "fresh" if window >= 24 else row.freshness in {"fresh", "aging"}
    assert row.rows == 3
    assert row.last_collected_at is not None and row.last_collected_at.endswith("+00:00")


def test_freshness_empty_when_no_rows() -> None:
    now = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)
    row = _freshness("reports", rows=0, last_at=None, now=now)
    assert row.freshness == "empty"
    assert row.last_collected_at is None
