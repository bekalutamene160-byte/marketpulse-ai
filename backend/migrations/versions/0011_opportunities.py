"""Opportunities, evidence links, settings (Phase 11, blueprint §10.5 + 7.4).

Three additive tables (no existing table changes):

- ``opportunities`` — one candidate per (org, category_slug): the score and
  confidence are STORED SEPARATELY (FR-062), the factor breakdown JSONB stores
  every factor's value/weight/availability/input summary so the score is
  reproducible from stored inputs (the exit gate), and the FR-064 texts (why /
  assumptions / limitations / validate-next) travel with the row. UNIQUE
  (organization_id, category_slug) makes refresh an UPSERT — review status and
  owner notes survive regeneration.
- ``opportunity_evidence`` — explicit supporting/contradicting links
  (§10.5): source_type + a JSONB reference to the REAL underlying row (theme
  id/name, trend topic/value, the counted product fact) + a human summary.
- ``opportunity_settings`` — one row per organization: the owner-tunable
  factor weights (FR-061 "weights are configuration") and the business fit
  (categories with per-category fit, location, customer segment).

RLS on every table (ADR-0022), least-privilege grants (ADR-0023). Audit
actions opportunities.refreshed / opportunities.status_changed record the
decisions; settings changes audit as settings.updated.
"""

from __future__ import annotations

import os
import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0011"
down_revision: str | Sequence[str] | None = "0010"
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
    # --- the candidates (score + confidence stored separately) -----------------
    op.create_table(
        "opportunities",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("category_slug", sa.String(64), nullable=False),
        sa.Column("display_name", sa.String(200), nullable=False),
        sa.Column("score", sa.Numeric(5, 1), nullable=False),
        sa.Column("confidence", sa.Numeric(4, 2), nullable=False),
        # status: new|under_review|accepted|rejected (closed set in the service)
        sa.Column("status", sa.String(16), nullable=False, server_default="new"),
        sa.Column("score_version", sa.Integer(), nullable=False),
        # the exit gate: the score is reproducible from THIS stored breakdown
        sa.Column("factor_breakdown", postgresql.JSONB(), nullable=False),
        sa.Column("why", sa.Text(), nullable=False),
        sa.Column("assumptions", sa.Text(), nullable=False),
        sa.Column("limitations", sa.Text(), nullable=False),
        sa.Column("validate_next", sa.Text(), nullable=False),
        sa.Column("owner_notes", sa.Text(), nullable=True),
        sa.Column(
            "created_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("organization_id", "category_slug", name="uq_opportunity_org_category"),
    )
    op.create_index(
        "ix_opportunities_org_created_at",
        "opportunities",
        ["organization_id", sa.text("created_at DESC")],
    )
    op.create_index("ix_opportunities_org_status", "opportunities", ["organization_id", "status"])

    # --- the explicit evidence links (supporting AND contradicting) ------------
    op.create_table(
        "opportunity_evidence",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "opportunity_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("opportunities.id", ondelete="CASCADE"),
            nullable=False,
        ),
        # kind: supporting|contradicting; source_type: local_gap|feedback_theme|
        # trend_signal|owner_input (closed sets in the service)
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("source_type", sa.String(32), nullable=False),
        sa.Column("ref", postgresql.JSONB(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column(
            "created_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_index(
        "ix_opportunity_evidence_org_opp",
        "opportunity_evidence",
        ["organization_id", "opportunity_id"],
    )

    # --- the owner's configuration (FR-061 + §13.7 fit) ------------------------
    op.create_table(
        "opportunity_settings",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.UniqueConstraint("organization_id", name="uq_opportunity_settings_org"),
        # weights: factor -> float (validated in the service; FR-061)
        sa.Column("weights", postgresql.JSONB(), nullable=False),
        # fit: [{slug, display_name, fit 0..1}] — the owner's strategic input
        sa.Column("fit_categories", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column("location", sa.String(120), nullable=True),
        sa.Column("customer_segment", sa.Text(), nullable=True),
        sa.Column(
            "created_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )

    # --- row-level security (ADR-0022) on all three tables --------------------
    for table in ("opportunities", "opportunity_evidence", "opportunity_settings"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {table}_tenant_isolation ON {table} "
            f"FOR ALL USING ({_tenant_predicate('organization_id')}) "
            f"WITH CHECK ({_tenant_predicate('organization_id')})"
        )

    # --- least-privilege grants (ADR-0023) --------------------------------
    app_role = _app_role()
    for table in ("opportunities", "opportunity_evidence", "opportunity_settings"):
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO {app_role}")


def downgrade() -> None:
    op.drop_index("ix_opportunity_evidence_org_opp", table_name="opportunity_evidence")
    op.drop_table("opportunity_evidence")
    op.drop_index("ix_opportunities_org_status", table_name="opportunities")
    op.drop_index("ix_opportunities_org_created_at", table_name="opportunities")
    op.drop_table("opportunities")
    op.drop_table("opportunity_settings")
