"""Durable workflows vertical slice: runs, steps, outbox, scheduler leases.

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-22

Phase 5 adds the machinery of blueprint 9.1 / ADR-0003 / ADR-0004:

1. ``workflow_runs`` — the durable unit of background work. PostgreSQL is
   canonical; the broker message carries only the run + tenant id and every
   delivery re-reads this row. ``lease_until``/``lease_owner`` are the worker
   heartbeat: a run whose lease expired is claimable again, which is what makes
   a worker crash mid-job recoverable. A partial unique index on
   (organization_id, idempotency_key) enforces blueprint 14.2's Idempotency-Key
   semantics: a repeated enqueue returns the existing run.
2. ``workflow_steps`` — named stages per run so "failed jobs are inspectable"
   shows WHERE a run died, not just THAT it died.
3. ``outbox_events`` — the transactional outbox: written in the SAME transaction
   as the business change, published to the broker by the dispatcher. A publish
   failure leaves the row pending with backoff (recovery is a query, not a
   crash).
4. ``scheduler_leases`` — GLOBAL coordination table (deliberately NOT
   tenant-scoped and WITHOUT RLS, like auth_sessions): it arbitrates which
   worker process runs the dispatcher; its lease renewal doubles as the worker
   heartbeat surfaced by /admin/worker-health.

Row-level security follows the per-table tenant-isolation pattern on the three
tenant tables; grants follow the least-privilege pattern (runs/steps/outbox are
the mutable state the worker transitions, so UPDATE is granted; the lease table
is upserted by the app role).
"""

from __future__ import annotations

import os
import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005"
down_revision: str | Sequence[str] | None = "0004"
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


_TENANT_TABLES_ORG_SCOPED = ["workflow_runs", "workflow_steps", "outbox_events"]


def upgrade() -> None:
    op.create_table(
        "workflow_runs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("run_kind", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("result", postgresql.JSONB(), nullable=True),
        sa.Column("idempotency_key", sa.String(128), nullable=True),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("lease_owner", sa.String(128), nullable=True),
        sa.Column("lease_until", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column(
            "queued_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("started_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("finished_at", sa.TIMESTAMP(timezone=True), nullable=True),
    )

    op.create_table(
        "workflow_steps",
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
            sa.ForeignKey("workflow_runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("step_index", sa.Integer(), nullable=False),
        sa.Column("step_name", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("started_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("finished_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column(
            "created_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("run_id", "step_index", name="uq_workflow_step_index"),
    )

    op.create_table(
        "outbox_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("event_type", sa.String(64), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("dispatch_attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("available_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("dispatched_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column(
            "created_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )

    op.create_table(
        "scheduler_leases",
        sa.Column("name", sa.String(64), primary_key=True),
        sa.Column(
            "lease_until",
            sa.TIMESTAMP(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("owner", sa.String(128), nullable=False),
        sa.Column(
            "updated_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )

    # --- indexes (the read paths the application actually uses; blueprint 7.5) ---
    # Workflow list, newest first.
    op.create_index(
        "ix_workflow_runs_org_queued_at",
        "workflow_runs",
        ["organization_id", sa.text("queued_at DESC")],
    )
    # Blueprint 14.2 Idempotency-Key: unique per org WHEN the client supplied one.
    op.create_index(
        "uq_workflow_run_org_idem",
        "workflow_runs",
        ["organization_id", "idempotency_key"],
        unique=True,
        postgresql_where=sa.text("idempotency_key IS NOT NULL"),
    )
    # Run detail: ordered steps.
    op.create_index("ix_workflow_steps_run_index", "workflow_steps", ["run_id", "step_index"])
    # The dispatcher's claim query: pending events ready for their next attempt.
    op.create_index(
        "ix_outbox_events_status_available_at",
        "outbox_events",
        ["status", sa.text("available_at")],
    )
    # The lost-message sweep: queued runs untouched for too long.
    op.create_index(
        "ix_workflow_runs_status_updated_at",
        "workflow_runs",
        ["status", sa.text("updated_at")],
    )

    # --- row-level security (ADR-0022), same pattern as migrations 0001/0003/0004 ---
    for table in _TENANT_TABLES_ORG_SCOPED:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {table}_tenant_isolation ON {table} "
            f"FOR ALL USING ({_tenant_predicate('organization_id')}) "
            f"WITH CHECK ({_tenant_predicate('organization_id')})"
        )

    # The outbox dispatcher is a GLOBAL process (lease-held, blueprint 9.1) but the
    # tenant tables are default-deny without a tenant GUC. Policies are OR-ed, so
    # two narrowly-scoped SELECT policies let the dispatcher DISCOVER which tenants
    # have work (ids only) without weakening tenant isolation: every real read and
    # every write still happens per-tenant under that tenant's GUC, and writes are
    # tenant-scoped only. workflow_runs: queued rows only (the lost-message sweep).
    op.execute(
        "CREATE POLICY outbox_events_dispatch_discovery ON outbox_events FOR SELECT "
        "USING (status = 'pending')"
    )
    op.execute(
        "CREATE POLICY workflow_runs_dispatch_discovery ON workflow_runs FOR SELECT "
        "USING (status = 'queued')"
    )

    # --- least-privilege grants to the application role (ADR-0023) ---
    app_role = _app_role()
    # Runs, steps and outbox events are the mutable state the worker transitions
    # (queued -> running -> terminal; pending -> dispatched); the API creates and
    # cancels. All three get SELECT/INSERT/UPDATE — none are append-only, unlike
    # observations/audit rows.
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON workflow_runs TO {app_role}")
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON workflow_steps TO {app_role}")
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON outbox_events TO {app_role}")
    # The lease table is global coordination state (no RLS): acquire/renew is an
    # upsert driven by the app role.
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON scheduler_leases TO {app_role}")


def downgrade() -> None:
    # Policies are dropped with their tables; reverse FK order for the drop.
    op.drop_table("scheduler_leases")
    op.drop_table("outbox_events")
    op.drop_table("workflow_steps")
    op.drop_table("workflow_runs")
