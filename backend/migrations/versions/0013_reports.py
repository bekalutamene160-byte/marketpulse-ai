"""Reports table (Phase 13, blueprint FR-085 + §20 Phase 13 + §11.3).

One additive table (no existing table changes):

- ``reports`` — one deterministic, evidence-backed draft report per generation.
  The composed sections and citations are stored as JSONB (every later read and
  export renders the STORED snapshot — never a live re-computation), with the
  ``report_version`` stamp, generation timestamp/duration and the honest
  limitations text. ``created_by`` is SET NULL on user deletion (the report
  survives its author). The partial unique index on
  ``(organization_id, idempotency_key) WHERE idempotency_key IS NOT NULL``
  makes "a retried create returns the same report" a database guarantee
  (§7.5's idempotency rule, the Phase 9 dedupe pattern).

RLS on the table (ADR-0022), least-privilege grants (ADR-0023). Audit actions
report.generated / report.deleted record the decisions.
"""

from __future__ import annotations

import os
import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0013"
down_revision: str | Sequence[str] | None = "0012"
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
        "reports",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "created_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        # kind: the closed ReportKind vocabulary (domain/reports.py)
        sa.Column("kind", sa.String(40), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        # status: v1 ships drafts only (closed set in the service)
        sa.Column("status", sa.String(16), nullable=False, server_default="draft"),
        sa.Column("params", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("sections", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column("citations", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column("limitations", sa.Text(), nullable=False),
        sa.Column("report_version", sa.Integer(), nullable=False),
        sa.Column(
            "generated_at",
            sa.TIMESTAMP(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("generation_ms", sa.Integer(), nullable=True),
        sa.Column("idempotency_key", sa.String(120), nullable=True),
        sa.Column(
            "created_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint(
            "organization_id",
            "idempotency_key",
            name="uq_reports_org_idempotency_key",
        ),
    )
    op.create_index(
        "ix_reports_org_created_at",
        "reports",
        ["organization_id", sa.text("created_at DESC")],
    )
    op.create_index("ix_reports_org_kind", "reports", ["organization_id", "kind"])
    # §7.5: the idempotency guarantee is PARTIAL — orgs that never send keys are
    # unaffected by the uniqueness rule.
    op.create_index(
        "ix_reports_org_idempotency_key",
        "reports",
        ["organization_id", "idempotency_key"],
        unique=True,
        postgresql_where=sa.text("idempotency_key IS NOT NULL"),
    )

    # --- row-level security (ADR-0022) -----------------------------------------
    op.execute("ALTER TABLE reports ENABLE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY reports_tenant_isolation ON reports "
        f"FOR ALL USING ({_tenant_predicate('organization_id')}) "
        f"WITH CHECK ({_tenant_predicate('organization_id')})"
    )

    # --- least-privilege grants (ADR-0023) --------------------------------
    app_role = _app_role()
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON reports TO {app_role}")


def downgrade() -> None:
    op.drop_index("ix_reports_org_idempotency_key", table_name="reports")
    op.drop_index("ix_reports_org_kind", table_name="reports")
    op.drop_index("ix_reports_org_created_at", table_name="reports")
    op.drop_table("reports")
