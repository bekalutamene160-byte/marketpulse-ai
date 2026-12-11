"""Authorized-API source tables (Phase 14, §7.4/§7.5 + §15.6 + FR-014).

Additive migration — no existing table changes:

- ``source_credentials`` — one row per API connection (unique ``source_id``):
  the connector's secrets as ONE Fernet ciphertext (``encrypted_payload``)
  plus a ``key_version`` for future key rotation. Plaintext secrets never
  touch the database (FR-014).
- ``webhook_events`` — every provider delivery: provider event id, topic,
  signature result, small extracted payload digest, status and the workflow
  run that reconciled it. UNIQUE ``(source_id, provider_event_id)`` is the
  §7.5 idempotency guarantee: a redelivered webhook can never enqueue a
  second reconciliation (§15.6: dedupe BEFORE work).

RLS on both tables (ADR-0022), least-privilege grants (ADR-0023).
"""

from __future__ import annotations

import os
import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0014"
down_revision: str | Sequence[str] | None = "0013"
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
    return f"{column}::text = current_setting('app.tenant_id', true)"


def upgrade() -> None:
    op.create_table(
        "source_credentials",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "source_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("sources.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("provider", sa.String(32), nullable=False),
        # One Fernet ciphertext: consumer key/secret + webhook secret together.
        sa.Column("encrypted_payload", sa.Text(), nullable=False),
        sa.Column("key_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column(
            "created_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("source_id", name="uq_source_credentials_source"),
    )

    op.create_table(
        "webhook_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "source_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("sources.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("topic", sa.String(64), nullable=False),
        sa.Column("provider_event_id", sa.String(128), nullable=False),
        sa.Column("signature_valid", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("payload", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("body_sha256", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="accepted"),
        sa.Column("workflow_run_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "received_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("processed_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.UniqueConstraint(
            "source_id", "provider_event_id", name="uq_webhook_events_source_event"
        ),
    )
    op.create_index(
        "ix_webhook_events_org_received_at",
        "webhook_events",
        ["organization_id", sa.text("received_at DESC")],
    )

    # --- row-level security (ADR-0022) -----------------------------------------
    for table in ("source_credentials", "webhook_events"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {table}_tenant_isolation ON {table} "
            f"FOR ALL USING ({_tenant_predicate('organization_id')}) "
            f"WITH CHECK ({_tenant_predicate('organization_id')})"
        )

    # --- least-privilege grants (ADR-0023) --------------------------------
    app_role = _app_role()
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON source_credentials TO {app_role}")
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON webhook_events TO {app_role}")


def downgrade() -> None:
    op.drop_index("ix_webhook_events_org_received_at", table_name="webhook_events")
    op.drop_table("webhook_events")
    op.drop_table("source_credentials")
