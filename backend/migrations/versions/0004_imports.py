"""CSV import vertical slice: evidence items, collection runs, run items.

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-22

Phase 4 adds the import slice of blueprint 7.4 (FR-013, blueprint 8.4):

1. ``evidence_items`` — METADATA for raw artifacts. The bytes themselves live
   OUTSIDE the database via the ``EvidenceStorage`` port (blueprint 7.8: local
   filesystem in development, object storage in deployment); Postgres keeps the
   checksum, size, tenant, capture time and the server-generated storage key.
   INSERT-only for the application role: provenance is never rewritten.
2. ``collection_runs`` — one bounded import attempt: source, status, counts
   (seen/accepted/rejected), error classification, evidence reference, and the
   idempotency fingerprint (file checksum + mapping + source + category, 8.4).
3. ``collection_run_items`` — per-row outcomes: rejected rows carry a row index,
   machine error code and human reason, so "rejected rows are inspectable" is a
   SELECT, not a log line. INSERT-only.

Row-level security follows the per-table tenant-isolation pattern on
``organization_id``; indexes cover the read paths the application uses (batch
history newest-first, the idempotency lookup, rejected-row inspection).
"""

from __future__ import annotations

import os
import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004"
down_revision: str | Sequence[str] | None = "0003"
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


_TENANT_TABLES_ORG_SCOPED = ["evidence_items", "collection_runs", "collection_run_items"]


def upgrade() -> None:
    op.create_table(
        "evidence_items",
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
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("original_filename", sa.String(200), nullable=False),
        sa.Column("content_type", sa.String(120), nullable=True),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("checksum_sha256", sa.String(64), nullable=False),
        sa.Column("storage_key", sa.String(300), nullable=False),
        sa.Column(
            "created_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "created_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )

    op.create_table(
        "collection_runs",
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
        sa.Column("run_type", sa.String(24), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("records_seen", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("records_accepted", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("records_rejected", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error_classification", sa.String(32), nullable=True),
        sa.Column(
            "evidence_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("evidence_items.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("mapping_fingerprint", sa.String(64), nullable=True),
        sa.Column(
            "started_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("finished_at", sa.TIMESTAMP(timezone=True), nullable=True),
    )

    op.create_table(
        "collection_run_items",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "run_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("collection_runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("row_index", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.Column("error_reason", sa.Text(), nullable=True),
        sa.Column("external_id", sa.String(200), nullable=True),
        sa.Column(
            "product_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("products.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.UniqueConstraint("run_id", "row_index", name="uq_run_item_row"),
    )

    # --- indexes (the read paths the application actually uses; blueprint 7.5) ---
    op.create_index(
        "ix_evidence_items_org_created_at",
        "evidence_items",
        ["organization_id", sa.text("created_at DESC")],
    )
    op.create_index(
        "ix_evidence_items_org_checksum", "evidence_items", ["organization_id", "checksum_sha256"]
    )
    # Batch history, newest first, optionally per source.
    op.create_index(
        "ix_collection_runs_org_started_at",
        "collection_runs",
        ["organization_id", sa.text("started_at DESC")],
    )
    # The idempotency lookup: same source + fingerprint, completed.
    op.create_index(
        "ix_collection_runs_fingerprint",
        "collection_runs",
        ["organization_id", "source_id", "mapping_fingerprint"],
    )
    # Rejected-row inspection and per-run paging.
    op.create_index(
        "ix_collection_run_items_run_status",
        "collection_run_items",
        ["run_id", "status", "row_index"],
    )

    # --- row-level security (ADR-0022), same pattern as migrations 0001/0003 ---
    for table in _TENANT_TABLES_ORG_SCOPED:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {table}_tenant_isolation ON {table} "
            f"FOR ALL USING ({_tenant_predicate('organization_id')}) "
            f"WITH CHECK ({_tenant_predicate('organization_id')})"
        )

    # --- least-privilege grants to the application role (ADR-0023) ---
    app_role = _app_role()
    # Evidence and run items are INSERT-only: raw provenance and row outcomes are
    # immutable facts (FR-044 discipline extended to the import slice).
    op.execute(f"GRANT SELECT, INSERT ON evidence_items, collection_run_items TO {app_role}")
    # Runs are updated once per batch: running -> completed with final counts.
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON collection_runs TO {app_role}")


def downgrade() -> None:
    # Policies are dropped with their tables; reverse FK order for the drop.
    op.drop_table("collection_run_items")
    op.drop_table("collection_runs")
    op.drop_table("evidence_items")
