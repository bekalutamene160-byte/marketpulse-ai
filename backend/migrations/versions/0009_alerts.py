"""Alerts, rules, deliveries, and preferences (Phase 9, blueprint §12 + 7.4).

Four additive tables (no existing table changes; append-only rows untouched):

- ``alerts`` — §7.4's entity: type/severity, tenant, entity, dedupe key,
  evidence, status (+ read/acknowledged/resolved times). The UNIQUE
  (organization_id, dedupe_key) index is the exit gate's guarantee: a test
  price change creates EXACTLY ONE alert no matter how often evaluation
  re-runs (the keys are deterministic — domain/alerts.py). Index
  (organization_id, created_at DESC) per §7.5's list reads.
- ``alert_rules`` — FR-082 tuning: one rule per (org, type) with threshold,
  severity, cool-down, enabled. A default set is ensured by the service.
- ``alert_deliveries`` — FR-084: one row per (org, alert, channel); attempts,
  last error, provider reference. Queued is never reported as delivered.
- ``notification_preferences`` — FR-082 per user: email enabled, quiet hours,
  minimum severity, muted rule types.

RLS on every table (ADR-0022), least-privilege grants (ADR-0023). No new audit
actions: the alert row IS the durable record of its own read/acknowledge state
(timestamps on the row), and delivery attempts live on the delivery row —
duplicating them into the audit trail would be noise, not provenance.
"""

from __future__ import annotations

import os
import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0009"
down_revision: str | Sequence[str] | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ROLE_NAME = re.compile(r"^[a-z][a-z0-9_]{0,62}$")


def _app_role() -> str:
    role = os.environ.get("MP_DB_APP_ROLE", "marketpulse_app")
    if not _ROLE_NAME.match(role):
        raise RuntimeError(
            f"MP_DB_APP_ROLE {role!r} is not a safe role name "
            "(must start with a lowercase letter and contain only a-z0-9_)."
        )
    return role


def _tenant_predicate(column: str) -> str:
    """The USING/WITH CHECK expression against the tenant GUC (NULL when unset)."""
    return f"{column}::text = current_setting('app.tenant_id', true)"


def upgrade() -> None:
    # --- alert rules (FR-082: the owner tunes thresholds/severity/cooldown) ---
    op.create_table(
        "alert_rules",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        # rule_type: price_change|source_health|new_competitor_listing|
        # match_needs_review (closed set in the service; §12.2's producer-backed kinds)
        sa.Column("rule_type", sa.String(48), nullable=False),
        # severity: info|low|medium|high|critical (§12.3)
        sa.Column("severity", sa.String(16), nullable=False, server_default="medium"),
        sa.Column("threshold_pct", sa.Numeric(6, 2), nullable=True),
        sa.Column("cooldown_minutes", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column(
            "created_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("organization_id", "rule_type", name="uq_rule_org_type"),
    )

    # --- alerts (§7.4 entity + §12.3 quality contract) -----------------------
    op.create_table(
        "alerts",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "rule_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("alert_rules.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("rule_type", sa.String(48), nullable=False),
        sa.Column("severity", sa.String(16), nullable=False),
        # entity_type: product|source|competitor_listing|product_match
        sa.Column("entity_type", sa.String(32), nullable=False),
        sa.Column("entity_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        # §12.3 evidence: before/after, observation ids, source, confidence,
        # freshness, extractor version, why-fired, labelled suggestion.
        sa.Column("evidence", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("dedupe_key", sa.String(300), nullable=False),
        # status: unread|read|acknowledged|resolved (closed set in the service)
        sa.Column("status", sa.String(16), nullable=False, server_default="unread"),
        sa.Column(
            "created_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("read_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("acknowledged_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("resolved_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.UniqueConstraint("organization_id", "dedupe_key", name="uq_alert_org_dedupe"),
    )
    op.create_index(
        "ix_alerts_org_created_at", "alerts", ["organization_id", sa.text("created_at DESC")]
    )
    op.create_index("ix_alerts_org_status", "alerts", ["organization_id", "status"])

    # --- deliveries (FR-084: attempts/retries/failures recorded) -------------
    op.create_table(
        "alert_deliveries",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "alert_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("alerts.id", ondelete="CASCADE"),
            nullable=False,
        ),
        # channel: email (§12.5 first release; in-app IS the alert row)
        sa.Column("channel", sa.String(16), nullable=False),
        # status: pending|sent|failed|skipped (closed set in the service)
        sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_attempt_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("provider_ref", sa.String(300), nullable=True),
        sa.Column(
            "created_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("organization_id", "alert_id", "channel", name="uq_delivery_target"),
    )

    # --- preferences (FR-082, per user) ---------------------------------------
    op.create_table(
        "notification_preferences",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("email_enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("quiet_start", sa.Time(), nullable=True),
        sa.Column("quiet_end", sa.Time(), nullable=True),
        sa.Column("minimum_severity", sa.String(16), nullable=False, server_default="low"),
        sa.Column("muted_rule_types", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column(
            "created_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("organization_id", "user_id", name="uq_prefs_org_user"),
    )

    # --- row-level security (ADR-0022) on all four tables --------------------
    for table, column in (
        ("alert_rules", "organization_id"),
        ("alerts", "organization_id"),
        ("alert_deliveries", "organization_id"),
        ("notification_preferences", "organization_id"),
    ):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {table}_tenant_isolation ON {table} "
            f"FOR ALL USING ({_tenant_predicate(column)}) "
            f"WITH CHECK ({_tenant_predicate(column)})"
        )

    # --- least-privilege grants (ADR-0023) --------------------------------
    app_role = _app_role()
    for table in ("alert_rules", "alerts", "alert_deliveries", "notification_preferences"):
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO {app_role}")


def downgrade() -> None:
    op.drop_table("notification_preferences")
    op.drop_table("alert_deliveries")
    op.drop_index("ix_alerts_org_status", table_name="alerts")
    op.drop_index("ix_alerts_org_created_at", table_name="alerts")
    op.drop_table("alerts")
    op.drop_table("alert_rules")
