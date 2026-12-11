"""SQL repositories for alerts and notifications (Phase 9, blueprint §12).

Same discipline as every repository here: the tenant id is on every query AND
the tenant GUC filters again underneath (the repository filter is for correct
results, RLS is for isolation), and every write flushes so read-your-own-writes
holds inside one unit of work. Rows map to the port read shapes — the
application layer never sees an ORM. The dedupe insert catches the unique
violation and reports False (a duplicate is a NORMAL outcome of the exit
gate's "exactly one alert" guarantee, not an error).
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from marketpulse.application.ports.alerts import (
    AlertSnapshot,
    DeliverySnapshot,
    PreferenceSnapshot,
    RuleSnapshot,
)
from marketpulse.infrastructure.db.models.alert import (
    AlertDeliveryORM,
    AlertORM,
    AlertRuleORM,
    NotificationPreferenceORM,
)


def _to_alert(row: AlertORM) -> AlertSnapshot:
    return AlertSnapshot(
        id=row.id,
        organization_id=row.organization_id,
        rule_id=row.rule_id,
        rule_type=row.rule_type,
        severity=row.severity,
        entity_type=row.entity_type,
        entity_id=row.entity_id,
        title=row.title,
        summary=row.summary,
        evidence=dict(row.evidence or {}),
        dedupe_key=row.dedupe_key,
        status=row.status,
        created_at=row.created_at,
        read_at=row.read_at,
        acknowledged_at=row.acknowledged_at,
        resolved_at=row.resolved_at,
    )


def _to_rule(row: AlertRuleORM) -> RuleSnapshot:
    return RuleSnapshot(
        id=row.id,
        organization_id=row.organization_id,
        rule_type=row.rule_type,
        severity=row.severity,
        threshold_pct=Decimal(row.threshold_pct) if row.threshold_pct is not None else None,
        cooldown_minutes=row.cooldown_minutes,
        enabled=row.enabled,
    )


def _to_delivery(row: AlertDeliveryORM) -> DeliverySnapshot:
    return DeliverySnapshot(
        id=row.id,
        organization_id=row.organization_id,
        alert_id=row.alert_id,
        channel=row.channel,
        status=row.status,
        attempts=row.attempts,
        last_attempt_at=row.last_attempt_at,
        last_error=row.last_error,
        provider_ref=row.provider_ref,
    )


def _to_prefs(row: NotificationPreferenceORM) -> PreferenceSnapshot:
    return PreferenceSnapshot(
        id=row.id,
        organization_id=row.organization_id,
        user_id=row.user_id,
        email_enabled=row.email_enabled,
        quiet_start=row.quiet_start,
        quiet_end=row.quiet_end,
        minimum_severity=row.minimum_severity,
        muted_rule_types=frozenset(row.muted_rule_types or []),
    )


class SqlAlchemyAlertRepository:
    """Alert persistence; dedupe enforced by the (org, dedupe_key) index."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def get(self, alert_id: uuid.UUID, org_id: uuid.UUID) -> AlertSnapshot | None:
        row = self._session.execute(
            select(AlertORM).where(AlertORM.id == alert_id, AlertORM.organization_id == org_id)
        ).scalar_one_or_none()
        return _to_alert(row) if row is not None else None

    def find_by_dedupe(self, org_id: uuid.UUID, dedupe_key: str) -> AlertSnapshot | None:
        row = self._session.execute(
            select(AlertORM).where(
                AlertORM.organization_id == org_id, AlertORM.dedupe_key == dedupe_key
            )
        ).scalar_one_or_none()
        return _to_alert(row) if row is not None else None

    def create(self, snapshot: AlertSnapshot) -> bool:
        # ONE "INSERT ... ON CONFLICT DO NOTHING RETURNING id" statement: a
        # dedupe hit is a successful no-op the transaction survives (a failed
        # savepoint recovery would poison the caller's session under psycopg).
        stmt = (
            pg_insert(AlertORM)
            .values(
                id=snapshot.id,
                organization_id=snapshot.organization_id,
                rule_id=snapshot.rule_id,
                rule_type=snapshot.rule_type,
                severity=snapshot.severity,
                entity_type=snapshot.entity_type,
                entity_id=snapshot.entity_id,
                title=snapshot.title,
                summary=snapshot.summary,
                evidence=dict(snapshot.evidence),
                dedupe_key=snapshot.dedupe_key,
                status=snapshot.status,
                created_at=snapshot.created_at,
            )
            .on_conflict_do_nothing(index_elements=["organization_id", "dedupe_key"])
            .returning(AlertORM.id)
        )
        inserted = self._session.execute(stmt).scalar_one_or_none()
        return inserted is not None

    def list(
        self,
        org_id: uuid.UUID,
        *,
        status: str | None = None,
        rule_type: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[AlertSnapshot]:
        stmt = select(AlertORM).where(AlertORM.organization_id == org_id)
        if status is not None:
            stmt = stmt.where(AlertORM.status == status)
        if rule_type is not None:
            stmt = stmt.where(AlertORM.rule_type == rule_type)
        stmt = stmt.order_by(AlertORM.created_at.desc()).limit(limit).offset(offset)
        rows = self._session.execute(stmt).scalars().all()
        return [_to_alert(r) for r in rows]

    def unread_count(self, org_id: uuid.UUID) -> int:
        return int(
            self._session.execute(
                select(func.count())
                .select_from(AlertORM)
                .where(AlertORM.organization_id == org_id, AlertORM.status == "unread")
            ).scalar_one()
        )

    def last_fired_for_entity(
        self, org_id: uuid.UUID, rule_type: str, entity_id: uuid.UUID
    ) -> datetime | None:
        row = self._session.execute(
            select(AlertORM.created_at)
            .where(
                AlertORM.organization_id == org_id,
                AlertORM.rule_type == rule_type,
                AlertORM.entity_id == entity_id,
            )
            .order_by(AlertORM.created_at.desc())
            .limit(1)
        ).first()
        return row[0] if row is not None else None

    def set_status(
        self, alert_id: uuid.UUID, org_id: uuid.UUID, *, status: str, at: datetime
    ) -> None:
        values: dict[str, Any] = {"status": status}
        if status == "read":
            values["read_at"] = at
        elif status == "acknowledged":
            values["acknowledged_at"] = at
        elif status == "resolved":
            values["resolved_at"] = at
        self._session.execute(
            update(AlertORM)
            .where(AlertORM.id == alert_id, AlertORM.organization_id == org_id)
            .values(**values)
        )
        self._session.flush()


class SqlAlchemyAlertRuleRepository:
    """The FR-082 tuning rows (one per org+type)."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def list(self, org_id: uuid.UUID) -> list[RuleSnapshot]:
        rows = (
            self._session.execute(
                select(AlertRuleORM)
                .where(AlertRuleORM.organization_id == org_id)
                .order_by(AlertRuleORM.rule_type.asc())
            )
            .scalars()
            .all()
        )
        return [_to_rule(r) for r in rows]

    def get_by_type(self, org_id: uuid.UUID, rule_type: str) -> RuleSnapshot | None:
        row = self._session.execute(
            select(AlertRuleORM).where(
                AlertRuleORM.organization_id == org_id,
                AlertRuleORM.rule_type == rule_type,
            )
        ).scalar_one_or_none()
        return _to_rule(row) if row is not None else None

    def ensure_defaults(self, org_id: uuid.UUID, defaults: Sequence[RuleSnapshot]) -> None:
        existing = {
            r.rule_type
            for r in self._session.execute(
                select(AlertRuleORM.rule_type).where(AlertRuleORM.organization_id == org_id)
            ).all()
        }
        for snapshot in defaults:
            if snapshot.rule_type in existing:
                continue
            self._session.add(
                AlertRuleORM(
                    id=snapshot.id,
                    organization_id=org_id,
                    rule_type=snapshot.rule_type,
                    severity=snapshot.severity,
                    threshold_pct=snapshot.threshold_pct,
                    cooldown_minutes=snapshot.cooldown_minutes,
                    enabled=snapshot.enabled,
                )
            )
        self._session.flush()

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
        row = self._session.execute(
            select(AlertRuleORM).where(
                AlertRuleORM.id == rule_id, AlertRuleORM.organization_id == org_id
            )
        ).scalar_one_or_none()
        if row is None:
            raise ValueError(f"rule {rule_id} not visible to org {org_id}")
        if severity is not None:
            row.severity = severity
        if threshold_pct is not None:
            row.threshold_pct = threshold_pct
        if cooldown_minutes is not None:
            row.cooldown_minutes = cooldown_minutes
        if enabled is not None:
            row.enabled = enabled
        self._session.flush()
        return _to_rule(row)


class SqlAlchemyDeliveryRepository:
    """One row per (alert, channel); attempts recorded on that row (FR-084)."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def find_target(
        self, org_id: uuid.UUID, alert_id: uuid.UUID, channel: str
    ) -> DeliverySnapshot | None:
        row = self._session.execute(
            select(AlertDeliveryORM).where(
                AlertDeliveryORM.organization_id == org_id,
                AlertDeliveryORM.alert_id == alert_id,
                AlertDeliveryORM.channel == channel,
            )
        ).scalar_one_or_none()
        return _to_delivery(row) if row is not None else None

    def create(self, snapshot: DeliverySnapshot) -> bool:
        row = AlertDeliveryORM(
            id=snapshot.id,
            organization_id=snapshot.organization_id,
            alert_id=snapshot.alert_id,
            channel=snapshot.channel,
            status=snapshot.status,
            attempts=snapshot.attempts,
            last_attempt_at=snapshot.last_attempt_at,
            last_error=snapshot.last_error,
            provider_ref=snapshot.provider_ref,
        )
        self._session.add(row)
        try:
            with self._session.begin_nested():  # SAVEPOINT: a duplicate must
                self._session.flush()  # not poison the caller's tx
        except IntegrityError:
            return False
        return True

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
        self._session.execute(
            update(AlertDeliveryORM)
            .where(
                AlertDeliveryORM.id == delivery_id,
                AlertDeliveryORM.organization_id == org_id,
            )
            .values(
                status=status,
                attempts=AlertDeliveryORM.attempts + 1,
                last_attempt_at=at,
                last_error=error,
                provider_ref=provider_ref,
                updated_at=at,
            )
        )
        self._session.flush()

    def list_for_organization(
        self, org_id: uuid.UUID, *, limit: int = 200
    ) -> list[DeliverySnapshot]:
        rows = (
            self._session.execute(
                select(AlertDeliveryORM)
                .where(AlertDeliveryORM.organization_id == org_id)
                .order_by(AlertDeliveryORM.created_at.desc())
                .limit(limit)
            )
            .scalars()
            .all()
        )
        return [_to_delivery(r) for r in rows]


class SqlAlchemyPreferenceRepository:
    """The per-user notification gate (FR-082)."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def get(self, org_id: uuid.UUID, user_id: uuid.UUID) -> PreferenceSnapshot | None:
        row = self._session.execute(
            select(NotificationPreferenceORM).where(
                NotificationPreferenceORM.organization_id == org_id,
                NotificationPreferenceORM.user_id == user_id,
            )
        ).scalar_one_or_none()
        return _to_prefs(row) if row is not None else None

    def upsert(self, snapshot: PreferenceSnapshot) -> PreferenceSnapshot:
        row = self._session.execute(
            select(NotificationPreferenceORM).where(
                NotificationPreferenceORM.organization_id == snapshot.organization_id,
                NotificationPreferenceORM.user_id == snapshot.user_id,
            )
        ).scalar_one_or_none()
        if row is None:
            row = NotificationPreferenceORM(
                id=snapshot.id,
                organization_id=snapshot.organization_id,
                user_id=snapshot.user_id,
            )
            self._session.add(row)
        row.email_enabled = snapshot.email_enabled
        row.quiet_start = snapshot.quiet_start
        row.quiet_end = snapshot.quiet_end
        row.minimum_severity = snapshot.minimum_severity
        row.muted_rule_types = sorted(snapshot.muted_rule_types)
        self._session.flush()
        return _to_prefs(row)


class SqlAlchemyRecipientReader:
    """The email address a delivery targets.

    Users are GLOBAL (no organization_id — memberships scope them), so the
    read is by user id; the caller's TenantContext guarantees the user belongs
    to the org, and RLS never sees this table.
    """

    def __init__(self, session: Session) -> None:
        from marketpulse.infrastructure.db.models.user import UserORM

        self._users = UserORM
        self._session = session

    def email_for_user(self, org_id: uuid.UUID, user_id: uuid.UUID) -> str | None:
        row = self._session.execute(
            select(self._users.email).where(self._users.id == user_id)
        ).first()
        return row[0] if row is not None else None
