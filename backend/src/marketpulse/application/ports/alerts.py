"""Ports for alerts and notifications (Phase 9, blueprint §12 + FR-080..084).

The application layer speaks THESE interfaces only:

- :class:`AlertRepository` — persistence with EXPLICIT insert-or-skip on the
  dedupe key (the caller asks "does this key exist?" only through create's
  return: True if inserted, False if the unique index said duplicate).
- :class:`AlertRuleRepository` — the FR-082 tuning rows; defaults are ensured
  (never silently re-created after a deliberate disable).
- :class:`DeliveryRepository` — one row per (alert, channel); attempts are
  recorded on THAT row (FR-084), so repeated delivery never multiplies rows.
- :class:`PreferenceRepository` — the per-user gate (email enabled, quiet
  hours, minimum severity, muted rule types).
- :class:`EmailSender` — the §12.5/ADR-012 adapter port. The unconfigured
  adapter is a first-class object that refuses HONESTLY: no vendor is
  required, and no code path may claim an email was sent without one.

Every operation is tenant-scoped by its explicit org id; RLS is the second
layer. Timestamps come from the caller's clock so tests are deterministic.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, time
from decimal import Decimal
from typing import Any, Protocol

from marketpulse.domain.alerts import ALERT_EMAIL_UNCONFIGURED, AlertError


@dataclass(frozen=True, slots=True)
class AlertSnapshot:
    """One ``alerts`` row (read shape)."""

    id: uuid.UUID
    organization_id: uuid.UUID
    rule_id: uuid.UUID | None
    rule_type: str
    severity: str
    entity_type: str
    entity_id: uuid.UUID | None
    title: str
    summary: str
    evidence: dict[str, Any]
    dedupe_key: str
    status: str
    created_at: datetime
    read_at: datetime | None
    acknowledged_at: datetime | None
    resolved_at: datetime | None


@dataclass(frozen=True, slots=True)
class RuleSnapshot:
    """One ``alert_rules`` row (FR-082 tuning)."""

    id: uuid.UUID
    organization_id: uuid.UUID
    rule_type: str
    severity: str
    threshold_pct: Decimal | None
    cooldown_minutes: int
    enabled: bool


@dataclass(frozen=True, slots=True)
class DeliverySnapshot:
    """One ``alert_deliveries`` row (FR-084 attempt record)."""

    id: uuid.UUID
    organization_id: uuid.UUID
    alert_id: uuid.UUID
    channel: str
    status: str
    attempts: int
    last_attempt_at: datetime | None
    last_error: str | None
    provider_ref: str | None


@dataclass(frozen=True, slots=True)
class PreferenceSnapshot:
    """One ``notification_preferences`` row (per user)."""

    id: uuid.UUID
    organization_id: uuid.UUID
    user_id: uuid.UUID
    email_enabled: bool
    quiet_start: time | None
    quiet_end: time | None
    minimum_severity: str
    muted_rule_types: frozenset[str]


class AlertRepository(Protocol):
    """Alert persistence; dedupe is enforced by the (org, dedupe_key) index."""

    def get(self, alert_id: uuid.UUID, org_id: uuid.UUID) -> AlertSnapshot | None: ...

    def find_by_dedupe(self, org_id: uuid.UUID, dedupe_key: str) -> AlertSnapshot | None: ...

    def create(self, snapshot: AlertSnapshot) -> bool:
        """Insert the alert; return False when the dedupe key already exists.

        The False path is the exit gate's "exactly one alert": a duplicate is
        a NORMAL, expected outcome — not an exception.
        """

    def list(
        self,
        org_id: uuid.UUID,
        *,
        status: str | None = None,
        rule_type: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[AlertSnapshot]:
        """Newest-first (§7.5: index on (org, created_at DESC))."""

    def unread_count(self, org_id: uuid.UUID) -> int: ...

    def last_fired_for_entity(
        self, org_id: uuid.UUID, rule_type: str, entity_id: uuid.UUID
    ) -> datetime | None:
        """The newest alert of this (rule, entity) pair — the cool-down read."""

    def set_status(
        self, alert_id: uuid.UUID, org_id: uuid.UUID, *, status: str, at: datetime
    ) -> None:
        """read/acknowledge/resolve — timestamps recorded on the row itself."""


class AlertRuleRepository(Protocol):
    """The FR-082 tuning rows (one per org+type)."""

    def list(self, org_id: uuid.UUID) -> list[RuleSnapshot]: ...

    def get_by_type(self, org_id: uuid.UUID, rule_type: str) -> RuleSnapshot | None: ...

    def ensure_defaults(self, org_id: uuid.UUID, defaults: Sequence[RuleSnapshot]) -> None:
        """Insert any MISSING rule rows; never touch existing ones."""

    def update(
        self,
        rule_id: uuid.UUID,
        org_id: uuid.UUID,
        *,
        severity: str | None = None,
        threshold_pct: Decimal | None = None,
        cooldown_minutes: int | None = None,
        enabled: bool | None = None,
    ) -> RuleSnapshot:
        """FR-082 tuning; returns the updated row."""


class DeliveryRepository(Protocol):
    """One row per (alert, channel); attempts recorded on that row (FR-084)."""

    def find_target(
        self, org_id: uuid.UUID, alert_id: uuid.UUID, channel: str
    ) -> DeliverySnapshot | None: ...

    def create(self, snapshot: DeliverySnapshot) -> bool:
        """Insert; return False when the (alert, channel) row already exists."""

    def record_attempt(
        self,
        delivery_id: uuid.UUID,
        org_id: uuid.UUID,
        *,
        status: str,
        at: datetime,
        error: str | None = None,
        provider_ref: str | None = None,
    ) -> None:
        """Increment attempts and stamp the outcome — the FR-084 record."""

    def list_for_organization(
        self, org_id: uuid.UUID, *, limit: int = 200
    ) -> list[DeliverySnapshot]:
        """Newest-first bounded read (the send loop and the API list)."""


class PreferenceRepository(Protocol):
    """The per-user notification gate (FR-082)."""

    def get(self, org_id: uuid.UUID, user_id: uuid.UUID) -> PreferenceSnapshot | None: ...

    def upsert(self, snapshot: PreferenceSnapshot) -> PreferenceSnapshot:
        """Insert-or-update the user's row; returns the stored snapshot."""


class RecipientReader(Protocol):
    """The email address a delivery targets (resolved at SEND time, not earlier)."""

    def email_for_user(self, org_id: uuid.UUID, user_id: uuid.UUID) -> str | None: ...


class EmailSender(Protocol):
    """§12.5/ADR-012: email is an adapter port; no vendor is hardwired."""

    def send(self, *, to_email: str, subject: str, body: str) -> str:
        """Deliver one email; returns the provider reference. Raises on failure."""


class UnconfiguredEmailSender:
    """The DEFAULT adapter: refuses honestly (ADR-012 — no mandatory vendor).

    Raising the stable code lets the delivery service record a SKIPPED
    attempt with the reason instead of pretending an email went out.
    """

    def send(self, *, to_email: str, subject: str, body: str) -> str:
        raise AlertError(
            "No email provider is configured; set one in deployment settings "
            "to enable email notifications.",
            error_code=ALERT_EMAIL_UNCONFIGURED,
        )


def default_preference(org_id: uuid.UUID, user_id: uuid.UUID) -> PreferenceSnapshot:
    """The initial FR-082 row: in-app only, nothing muted, everything visible."""
    return PreferenceSnapshot(
        id=uuid.uuid4(),
        organization_id=org_id,
        user_id=user_id,
        email_enabled=False,
        quiet_start=None,
        quiet_end=None,
        minimum_severity="low",
        muted_rule_types=frozenset(),
    )


@dataclass(frozen=True, slots=True)
class NotificationContext:
    """What an evaluator needs to build one alert's §12.3 contract."""

    rule_type: str
    severity: str
    entity_type: str
    entity_id: uuid.UUID | None
    title: str
    summary: str
    evidence: dict[str, Any] = field(default_factory=dict)
    dedupe_key: str = ""
