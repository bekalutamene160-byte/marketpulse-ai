"""Alerts and notifications domain (Phase 9, blueprint §12 + FR-080..084).

The rules of the house, stated once:

- **Dedupe is deterministic and idempotent** (§7.5: unique idempotency keys for
  alert generation): every builder below derives the key from STABLE inputs
  (the after-observation id, the run id, the listing id) — re-running an
  evaluation produces the SAME key, so "exactly one alert" is a database
  guarantee (unique per org), not a hope.
- **Severity is a restrained ladder** (§12.3): info < low < medium < high <
  critical; colors stay quiet in the UI. The ladder's only job here is
  ordering (preferences filter by minimum severity).
- **A source failure is NOT a market change** (exit gate + §12.4): alert kinds
  are explicit — nothing infers a price change from a failed fetch.
- **Quiet hours suppress EMAIL, never the in-app record** (§12.4/ADR-012): the
  alert row is always created (it IS the in-app notification); quiet hours and
  minimum-severity preferences decide whether an EMAIL delivery is attempted.
- **Queued is not delivered** (§12.5): delivery attempts are recorded per
  attempt; claiming success without a provider confirmation is forbidden.

This module is PURE: no I/O, no frameworks.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time
from decimal import Decimal
from enum import StrEnum

# --- closed vocabularies ------------------------------------------------------


class Severity(StrEnum):
    """§12.3's restrained ladder (ordering only; UI keeps colors quiet)."""

    INFO = "info"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


_SEVERITY_ORDER: dict[str, int] = {
    Severity.INFO.value: 0,
    Severity.LOW.value: 1,
    Severity.MEDIUM.value: 2,
    Severity.HIGH.value: 3,
    Severity.CRITICAL.value: 4,
}


def severity_at_least(actual: str, minimum: str) -> bool:
    """True when `actual` ranks at or above `minimum` on the §12.3 ladder."""
    return _SEVERITY_ORDER.get(actual, -1) >= _SEVERITY_ORDER.get(minimum, 99)


class AlertKind(StrEnum):
    """§12.2's initial types, limited to kinds whose PRODUCERS exist now.

    The later-phase kinds (trend signals, feedback themes, opportunity moves,
    promotions) are deliberately absent — an unproducible kind would be a lie.
    """

    PRICE_CHANGE = "price_change"
    SOURCE_HEALTH = "source_health"
    NEW_COMPETITOR_LISTING = "new_competitor_listing"
    MATCH_NEEDS_REVIEW = "match_needs_review"
    #: §12.2 "Customer source data changed" (Phase 14): the owner's OWN
    #: catalogue moved through an authorized connection — their action, not
    #: market news, but they still want it on record with before/after evidence.
    CUSTOMER_SOURCE_CHANGE = "customer_source_change"


class AlertStatus(StrEnum):
    """The read/acknowledge lifecycle (FR-081, §12.4 allows resolve too)."""

    UNREAD = "unread"
    READ = "read"
    ACKNOWLEDGED = "acknowledged"
    RESOLVED = "resolved"


class DeliveryChannel(StrEnum):
    """§12.5: in-app is the alert row itself; email is the deliverable channel."""

    EMAIL = "email"


class DeliveryStatus(StrEnum):
    """FR-084: attempts, retries and failures are recorded — queued ≠ sent."""

    PENDING = "pending"
    SENT = "sent"
    FAILED = "failed"
    SKIPPED = "skipped"  # honest: quiet hours / provider unconfigured / muted


# --- stable error codes (18.1) ------------------------------------------------

#: The alert row is unknown to this organization (or not visible).
ALERT_NOT_FOUND = "ALERT_NOT_FOUND"
#: A transition the row does not allow (resolve an unresolved read, etc.).
ALERT_INVALID_TRANSITION = "ALERT_INVALID_TRANSITION"
#: The rule row is unknown to this organization.
ALERT_RULE_NOT_FOUND = "ALERT_RULE_NOT_FOUND"
#: The email provider is not configured (ADR-012: honest, never fabricated).
ALERT_EMAIL_UNCONFIGURED = "ALERT_EMAIL_UNCONFIGURED"


class AlertError(Exception):
    """An alerting rule violation — PERMANENT, never retried (18.2)."""

    def __init__(self, message: str, *, error_code: str) -> None:
        super().__init__(message)
        self.message = message
        self.error_code = error_code


# --- dedupe keys (the idempotency heart — §7.5 + exit gate) --------------------


def dedupe_key_price_change(observation_id: str) -> str:
    """One alert per PRICE FACT: the AFTER observation id is the identity.

    Re-evaluating the same history always rebuilds the same key, so repeated
    runs and repeated deliveries can never multiply alerts (exit gate).
    """
    return f"price_change:{observation_id}"


def dedupe_key_source_health(source_id: str, run_id: str) -> str:
    """One alert per FAILED RUN: the run id is the identity (a retry that
    finally succeeds fires nothing; a repeated failure with a NEW run id is a
    new, honest event)."""
    return f"source_health:{source_id}:{run_id}"


def dedupe_key_new_listing(listing_id: str) -> str:
    return f"new_listing:{listing_id}"


def dedupe_key_match_review(match_id: str) -> str:
    return f"match_review:{match_id}"


def dedupe_key_customer_source_change(observation_id: str) -> str:
    """One alert per PRICE FACT (§12.2 "customer source data changed").

    Same identity principle as the competitor rule: the AFTER observation id
    is the identity, so webhook redelivery and worker retries can never
    multiply alerts — the (organization_id, dedupe_key) unique index makes it
    a database guarantee.
    """
    return f"customer_source_change:{observation_id}"


# --- policy --------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class QuietHours:
    """A user's quiet window (FR-082). Midnight-spanning windows are legal."""

    start: time
    end: time

    def contains(self, moment: time) -> bool:
        if self.start == self.end:
            return False  # an empty window silences nothing
        if self.start < self.end:
            return self.start <= moment < self.end
        # spans midnight: e.g. 22:00 -> 07:00
        return moment >= self.start or moment < self.end


@dataclass(frozen=True, slots=True)
class AlertRule:
    """One tunable rule row (FR-082): threshold, severity, cooldown, mute."""

    id: str
    organization_id: str
    rule_type: str  # AlertKind value
    severity: str  # Severity value
    threshold_pct: Decimal | None  # price rules: minimum |delta| % to fire
    cooldown_minutes: int  # per (rule, entity) re-fire suppression
    enabled: bool = True


def price_change_crosses_threshold(
    before: Decimal, after: Decimal, threshold_pct: Decimal | None
) -> bool:
    """The price rule's trigger: |Δ| % strictly beyond the threshold.

    A None/zero threshold means "every change fires" (§12.2's beyond-threshold
    wording needs a configured threshold; without one the rule is all changes).
    A zero BEFORE price has no defined percentage — honest: it fires (the
    absolute change is still real) and the evidence records the raw delta.
    """
    if before == 0:
        return True
    if threshold_pct is None or threshold_pct == 0:
        return True
    delta_pct = ((after - before) / before) * Decimal(100)
    return abs(delta_pct) >= abs(threshold_pct)


def within_cooldown(last_fired_at: datetime | None, now: datetime, cooldown_minutes: int) -> bool:
    """True while the (rule, entity) pair is still in its cool-down window.

    §12.4: configurable cool-down periods suppress repeat noise; the FIRST
    occurrence always fires (last_fired_at is None).
    """
    if last_fired_at is None or cooldown_minutes <= 0:
        return False
    elapsed = (now - last_fired_at).total_seconds() / 60.0
    return elapsed < cooldown_minutes


def email_allowed(
    *,
    preferences_enabled: bool,
    minimum_severity: str,
    severity: str,
    muted_rule_types: frozenset[str],
    rule_type: str,
    quiet: QuietHours | None,
    now: datetime,
) -> tuple[bool, str | None]:
    """The §12.4/§12.5 email gate. Returns (allowed, honest skip reason).

    The IN-APP record is never gated by this — the alert row exists regardless.
    """
    if not preferences_enabled:
        return False, "email disabled in notification preferences"
    if not severity_at_least(severity, minimum_severity):
        return False, f"severity {severity} below the user's minimum {minimum_severity}"
    if rule_type in muted_rule_types:
        return False, f"rule type {rule_type} is muted"
    if quiet is not None and quiet.contains(now.time()):
        return False, "inside quiet hours"
    return True, None


def default_rules() -> tuple[AlertRule, ...]:
    """The default rule set ensured on first use (§12.2's producer-backed kinds).

    Thresholds are conservative: a 5% price move, health always high, review
    always medium. The owner tunes everything (FR-082).
    """
    return (
        AlertRule(
            id="",
            organization_id="",
            rule_type=AlertKind.PRICE_CHANGE.value,
            severity=Severity.MEDIUM.value,
            threshold_pct=Decimal("5"),
            cooldown_minutes=60,
        ),
        AlertRule(
            id="",
            organization_id="",
            rule_type=AlertKind.SOURCE_HEALTH.value,
            severity=Severity.HIGH.value,
            threshold_pct=None,
            cooldown_minutes=0,
        ),
        AlertRule(
            id="",
            organization_id="",
            rule_type=AlertKind.NEW_COMPETITOR_LISTING.value,
            severity=Severity.INFO.value,
            threshold_pct=None,
            cooldown_minutes=0,
        ),
        AlertRule(
            id="",
            organization_id="",
            rule_type=AlertKind.MATCH_NEEDS_REVIEW.value,
            severity=Severity.MEDIUM.value,
            threshold_pct=None,
            cooldown_minutes=0,
        ),
        # §12.2 "Customer source data changed" (Phase 14): every confirmed move
        # of the owner's own catalogue, recorded with before/after evidence.
        # No threshold by default (their own price is theirs to know about);
        # the owner tunes it like every other rule (FR-082).
        AlertRule(
            id="",
            organization_id="",
            rule_type=AlertKind.CUSTOMER_SOURCE_CHANGE.value,
            severity=Severity.LOW.value,
            threshold_pct=None,
            cooldown_minutes=0,
        ),
    )
