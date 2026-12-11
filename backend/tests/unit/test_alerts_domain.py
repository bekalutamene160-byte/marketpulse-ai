"""The alerting policy over pure inputs (Phase 9, blueprint §12 + exit gate).

Proves the dedupe-key determinism (the "exactly one alert" guarantee), the
threshold ladder, cool-downs, midnight-spanning quiet hours, and the email
gate — the pure rules the service composes.
"""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta
from decimal import Decimal

from marketpulse.domain.alerts import (
    QuietHours,
    dedupe_key_match_review,
    dedupe_key_new_listing,
    dedupe_key_price_change,
    dedupe_key_source_health,
    default_rules,
    email_allowed,
    price_change_crosses_threshold,
    severity_at_least,
    within_cooldown,
)

NOW = datetime(2026, 11, 25, 12, 0, 0, tzinfo=UTC)


class TestDedupeKeys:
    def test_keys_are_deterministic(self) -> None:
        # the exit gate's heart: re-running evaluation rebuilds the SAME key
        assert dedupe_key_price_change("obs-1") == dedupe_key_price_change("obs-1")
        assert dedupe_key_price_change("obs-1") != dedupe_key_price_change("obs-2")
        assert dedupe_key_source_health("s1", "run1") == dedupe_key_source_health("s1", "run1")
        assert dedupe_key_source_health("s1", "run1") != dedupe_key_source_health("s1", "run2")
        assert dedupe_key_new_listing("l1") == dedupe_key_new_listing("l1")
        assert dedupe_key_match_review("m1") == dedupe_key_match_review("m1")

    def test_kinds_never_collide(self) -> None:
        keys = {
            dedupe_key_price_change("x"),
            dedupe_key_source_health("x", "x"),
            dedupe_key_new_listing("x"),
            dedupe_key_match_review("x"),
        }
        assert len(keys) == 4  # one idspace per kind


class TestThreshold:
    def test_beyond_threshold_fires(self) -> None:
        # -10% move against a 5% threshold
        assert price_change_crosses_threshold(Decimal("100"), Decimal("90"), Decimal("5"))

    def test_within_threshold_does_not(self) -> None:
        assert not price_change_crosses_threshold(Decimal("100"), Decimal("103"), Decimal("5"))

    def test_zero_threshold_means_every_change(self) -> None:
        assert price_change_crosses_threshold(Decimal("100"), Decimal("101"), Decimal("0"))
        assert price_change_crosses_threshold(Decimal("100"), Decimal("101"), None)

    def test_zero_before_is_honest(self) -> None:
        # no defined percentage — the absolute change is real, it fires
        assert price_change_crosses_threshold(Decimal("0"), Decimal("50"), Decimal("5"))


class TestCooldown:
    def test_first_occurrence_always_fires(self) -> None:
        assert not within_cooldown(None, NOW, 60)

    def test_inside_window_suppresses(self) -> None:
        assert within_cooldown(NOW - timedelta(minutes=10), NOW, 60)

    def test_past_window_allows(self) -> None:
        assert not within_cooldown(NOW - timedelta(minutes=61), NOW, 60)

    def test_zero_cooldown_disables_suppression(self) -> None:
        assert not within_cooldown(NOW - timedelta(seconds=1), NOW, 0)


class TestQuietHours:
    def test_simple_window(self) -> None:
        quiet = QuietHours(start=time(22, 0), end=time(7, 0))
        assert quiet.contains(time(23, 30))
        assert quiet.contains(time(2, 0))  # midnight-spanning
        assert not quiet.contains(time(12, 0))

    def test_empty_window_silences_nothing(self) -> None:
        assert not QuietHours(start=time(9, 0), end=time(9, 0)).contains(time(9, 0))


class TestEmailGate:
    def test_allows_when_everything_says_yes(self) -> None:
        allowed, reason = email_allowed(
            preferences_enabled=True,
            minimum_severity="low",
            severity="high",
            muted_rule_types=frozenset(),
            rule_type="price_change",
            quiet=None,
            now=NOW,
        )
        assert allowed and reason is None

    def test_disabled_email_skips(self) -> None:
        allowed, reason = email_allowed(
            preferences_enabled=False,
            minimum_severity="low",
            severity="critical",
            muted_rule_types=frozenset(),
            rule_type="price_change",
            quiet=None,
            now=NOW,
        )
        assert not allowed and "email disabled" in str(reason)

    def test_below_minimum_severity_skips(self) -> None:
        allowed, reason = email_allowed(
            preferences_enabled=True,
            minimum_severity="high",
            severity="info",
            muted_rule_types=frozenset(),
            rule_type="price_change",
            quiet=None,
            now=NOW,
        )
        assert not allowed and "below the user's minimum" in str(reason)

    def test_muted_rule_type_skips(self) -> None:
        allowed, reason = email_allowed(
            preferences_enabled=True,
            minimum_severity="low",
            severity="high",
            muted_rule_types=frozenset({"price_change"}),
            rule_type="price_change",
            quiet=None,
            now=NOW,
        )
        assert not allowed and "muted" in str(reason)

    def test_quiet_hours_skip(self) -> None:
        allowed, reason = email_allowed(
            preferences_enabled=True,
            minimum_severity="low",
            severity="high",
            muted_rule_types=frozenset(),
            rule_type="price_change",
            quiet=QuietHours(start=time(0, 0), end=time(23, 59)),
            now=NOW,
        )
        assert not allowed and "quiet hours" in str(reason)


class TestSeverityAndDefaults:
    def test_ladder_orders(self) -> None:
        assert severity_at_least("high", "medium")
        assert not severity_at_least("info", "low")
        assert severity_at_least("critical", "critical")

    def test_default_rules_cover_producer_backed_kinds(self) -> None:
        kinds = {r.rule_type for r in default_rules()}
        assert kinds == {
            "price_change",
            "source_health",
            "new_competitor_listing",
            "match_needs_review",
            # Phase 14 (§12.2): the reconcile step PRODUCES this kind.
            "customer_source_change",
        }
