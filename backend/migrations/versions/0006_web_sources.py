"""Universal public website connector: source lifecycle, capabilities, schedule.

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-23

Phase 6 (blueprint 8.2/8.5/9.4, ADR-016):

1. ``sources`` new columns — the web connection lifecycle: ``source_url``,
   ``status`` (closed set: pending/inspected/approved/paused/blocked; existing
   manual/csv rows default ``approved`` because they are usable at creation),
   the inspection capability SNAPSHOT (JSONB: samples/robots/hints per
   inspection), the sync schedule (``sync_cadence_seconds``,
   ``next_sync_at``, ``sync_category_slug`` — the dispatcher sweep's due key
   and the collection's validation binding) and the health fields the
   monitoring views read (``last attempted`` and ``last successful`` are
   SEPARATE, blueprint 9.4; ``sync_failure_streak`` drives the 9.4 backoff).
2. ``source_capabilities`` — the per-ability CURRENT verified state (one row
   per capability per source, replaced atomically per inspection). History is
   the JSONB snapshot; present state is this table (7.2's pattern applied to
   capabilities).
3. A NARROW cross-tenant SELECT policy on ``sources`` (the dispatcher's
   due-source discovery, ids only) — the exact pattern migration 0005
   established for the outbox: discovery sees only approved+due rows, every
   real read/write stays tenant-scoped under the org's GUC.
4. Indexes: partial unique ``(organization_id, source_url)`` (one web source
   per URL per tenant), the due-scan partial index for the sweep, and an
   org+status index for source lists.

Grants follow the least-privilege pattern: sources already had SELECT/INSERT/
UPDATE (0003); source_capabilities is mutable state (replace-on-inspect needs
DELETE as well).
"""

from __future__ import annotations

import os
import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0006"
down_revision: str | Sequence[str] | None = "0005"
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
    # --- 1) sources: the web lifecycle columns (all nullable/defaulted so the
    # existing manual/csv rows keep their meaning: usable at creation). ---
    op.add_column(
        "sources", sa.Column("status", sa.String(16), nullable=False, server_default="approved")
    )
    op.add_column("sources", sa.Column("source_url", sa.Text(), nullable=True))
    op.add_column("sources", sa.Column("capability_report", postgresql.JSONB(), nullable=True))
    op.add_column(
        "sources", sa.Column("last_inspected_at", sa.TIMESTAMP(timezone=True), nullable=True)
    )
    op.add_column("sources", sa.Column("last_sync_at", sa.TIMESTAMP(timezone=True), nullable=True))
    op.add_column(
        "sources", sa.Column("last_sync_ok_at", sa.TIMESTAMP(timezone=True), nullable=True)
    )
    op.add_column("sources", sa.Column("last_sync_error_code", sa.String(64), nullable=True))
    op.add_column("sources", sa.Column("last_sync_error_message", sa.Text(), nullable=True))
    op.add_column(
        "sources",
        sa.Column("sync_failure_streak", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column("sources", sa.Column("sync_cadence_seconds", sa.Integer(), nullable=True))
    op.add_column("sources", sa.Column("next_sync_at", sa.TIMESTAMP(timezone=True), nullable=True))
    op.add_column("sources", sa.Column("sync_category_slug", sa.String(64), nullable=True))

    # --- 2) source_capabilities: the current per-ability verified state. ---
    op.create_table(
        "source_capabilities",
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
        sa.Column("capability", sa.String(32), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("detail", sa.Text(), nullable=False, server_default=""),
        sa.Column(
            "verified_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("source_id", "capability", name="uq_source_capability"),
    )

    # --- 3) indexes (the read paths the application actually uses; 7.5) ---
    # One web source per URL per tenant.
    op.create_index(
        "uq_sources_org_url",
        "sources",
        ["organization_id", "source_url"],
        unique=True,
        postgresql_where=sa.text("source_url IS NOT NULL"),
    )
    # Source lists per org and status.
    op.create_index("ix_sources_org_status", "sources", ["organization_id", "status"])
    # The dispatcher sweep's due scan (partial: only approved scheduled rows).
    op.create_index(
        "ix_sources_due_scan",
        "sources",
        ["next_sync_at"],
        postgresql_where=sa.text(
            "source_type = 'web' AND status = 'approved' AND next_sync_at IS NOT NULL"
        ),
    )
    # Capability reads per source.
    op.create_index(
        "ix_source_capabilities_source", "source_capabilities", ["source_id", "capability"]
    )

    # --- 4) row-level security (ADR-0022) ---
    op.execute("ALTER TABLE source_capabilities ENABLE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY source_capabilities_tenant_isolation ON source_capabilities "
        f"FOR ALL USING ({_tenant_predicate('organization_id')}) "
        f"WITH CHECK ({_tenant_predicate('organization_id')})"
    )
    # The dispatcher's due-source DISCOVERY is cross-tenant but NARROW (ids of
    # approved+due rows only, like 0005's outbox policy): every real read and
    # write still happens per-org under that org's tenant GUC.
    op.execute(
        "CREATE POLICY sources_sync_discovery ON sources FOR SELECT "
        "USING (source_type = 'web' AND status = 'approved' "
        "AND next_sync_at IS NOT NULL AND next_sync_at <= now())"
    )

    # --- 5) least-privilege grants (ADR-0023) ---
    app_role = _app_role()
    # sources already has SELECT/INSERT/UPDATE from migration 0003 (the status
    # transitions are exactly what UPDATE is for). Capabilities are replaced on
    # inspection: SELECT/INSERT/DELETE — no UPDATE (rows are never mutated).
    op.execute(f"GRANT SELECT, INSERT, DELETE ON source_capabilities TO {app_role}")


def downgrade() -> None:
    op.drop_table("source_capabilities")
    op.drop_index("ix_sources_due_scan", table_name="sources")
    op.drop_index("ix_sources_org_status", table_name="sources")
    op.drop_index("uq_sources_org_url", table_name="sources")
    op.drop_column("sources", "sync_category_slug")
    op.drop_column("sources", "next_sync_at")
    op.drop_column("sources", "sync_cadence_seconds")
    op.drop_column("sources", "sync_failure_streak")
    op.drop_column("sources", "last_sync_error_message")
    op.drop_column("sources", "last_sync_error_code")
    op.drop_column("sources", "last_sync_ok_at")
    op.drop_column("sources", "last_sync_at")
    op.drop_column("sources", "last_inspected_at")
    op.drop_column("sources", "capability_report")
    op.drop_column("sources", "source_url")
    op.drop_column("sources", "status")
