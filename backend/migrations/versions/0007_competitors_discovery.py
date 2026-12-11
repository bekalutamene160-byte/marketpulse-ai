"""Competitor records, category coverage, and discovery requests (Phase 7).

Blueprint §20 Phase 7 + §7.4 + FR-030..036 + ADR-010:

- ``competitors`` — ONE business record per competitor (canonical website,
  market, notes, lifecycle, classification). The lifecycle is the §4.2 ladder
  (candidate/verified/approved/monitored/paused/rejected) enforced in the
  service layer (closed set, like ``sources.status`` in 0006); ``classification``
  is the owner's evidence-based label (direct/adjacent/potential/irrelevant).
  The partial unique index on (organization_id, canonical_url) makes "one
  competitor may cover laptops and smartphones without duplicate business
  records" a DATABASE guarantee, not just a service check — the same approach
  as uq_sources_org_url in 0006 (the service normalizes the URL consistently).
- ``competitor_category_coverage`` — the category facts stored SEPARATELY from
  the business (FR-033/034, §8.7): per competitor+category coverage status,
  confidence, evidence, verification date. Unique per (org, competitor, slug).
- ``discovery_requests`` — each §8.6 workflow run: entry path (guided or
  question-driven), what was asked, the workflow state, and an HONEST failure
  record when no search provider is configured (the core product must work
  without one). Candidates are created as ``competitors`` rows with
  lifecycle=candidate — never a separate auto-monitored thing (ADR-010).
- ``sources.competitor_id`` — the monitoring link: an approved competitor's
  website becomes a regular Phase 6 web source (existing lifecycle, cadence,
  web_collect machinery, health, backoff — no new worker path). NULL for
  customer-owned sources; ON DELETE SET NULL so removing a competitor record
  never silently deletes a collection endpoint.

Grants follow the least-privilege pattern: all three new tables get full DML
(coverage and lifecycle rows are mutable state), RLS on all of them.
"""

from __future__ import annotations

import os
import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0007"
down_revision: str | Sequence[str] | None = "0006"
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
    # --- 1) discovery_requests: the §8.6 workflow runs (no deps; created first
    # because competitors.discovery_request_id carries its FK) --------------
    op.create_table(
        "discovery_requests",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        # entry_path: guided|question
        sa.Column("entry_path", sa.String(16), nullable=False),
        sa.Column("market", sa.String(120), nullable=True),
        sa.Column("business_type", sa.String(120), nullable=True),
        sa.Column("category_slugs", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column("query", sa.Text(), nullable=True),
        # status: requested|searching|candidates_found|verifying|owner_review|completed
        sa.Column("status", sa.String(24), nullable=False, server_default="requested"),
        # The provider that answered (NULL = none configured — the honest
        # "search provider is optional" contract of §8.6).
        sa.Column("provider", sa.String(64), nullable=True),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("candidates_found", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "created_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )

    # --- 2) competitors: one business record per rival (§7.4, §8.7) --------
    op.create_table(
        "competitors",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("canonical_url", sa.Text(), nullable=True),
        sa.Column("market", sa.String(120), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        # Closed sets enforced in the service layer (same as sources.status):
        # lifecycle: candidate|verified|approved|monitored|paused|rejected
        sa.Column("lifecycle", sa.String(16), nullable=False, server_default="candidate"),
        # classification: direct|adjacent|potential|irrelevant
        sa.Column("classification", sa.String(16), nullable=False, server_default="potential"),
        # origin: manual|discovery
        sa.Column("origin", sa.String(16), nullable=False, server_default="manual"),
        # The honest verification snapshot (what the bounded check actually saw);
        # separate from the category coverage rows, which carry per-category facts.
        sa.Column("verification", postgresql.JSONB(), nullable=True),
        sa.Column("verified_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("decided_at", sa.TIMESTAMP(timezone=True), nullable=True),
        # --- discovery provenance (8.6: every candidate carries evidence,
        # unresolved questions, discovery timestamp, and its request link) ---
        sa.Column(
            "discovery_request_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("discovery_requests.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("discovery_evidence", postgresql.JSONB(), nullable=True),
        sa.Column("unresolved_questions", postgresql.JSONB(), nullable=True),
        sa.Column("discovered_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )

    # --- 3) competitor_category_coverage: the category facts (FR-033/034) --
    op.create_table(
        "competitor_category_coverage",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "competitor_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("competitors.id", ondelete="CASCADE"),
            nullable=False,
        ),
        # The slug of a configured category_definitions row (validated in the
        # service; categories are per-org so a plain FK cannot express this).
        sa.Column("category_slug", sa.String(64), nullable=False),
        # status: verified|not_verified|unknown
        sa.Column("status", sa.String(16), nullable=False, server_default="unknown"),
        # confidence: high|medium|low (NULL = not assessed)
        sa.Column("confidence", sa.String(8), nullable=True),
        sa.Column("evidence", postgresql.JSONB(), nullable=True),
        sa.Column("verified_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint(
            "organization_id",
            "competitor_id",
            "category_slug",
            name="uq_competitor_coverage",
        ),
    )

    # --- 4) sources.competitor_id: the monitoring link (§8.7) ---------------
    op.add_column(
        "sources",
        sa.Column(
            "competitor_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("competitors.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )

    # --- 5) indexes (the read paths the application actually uses; 7.5) ----
    # One competitor per canonical website per tenant (dedupe guarantee).
    op.create_index(
        "uq_competitors_org_url",
        "competitors",
        ["organization_id", "canonical_url"],
        unique=True,
        postgresql_where=sa.text("canonical_url IS NOT NULL"),
    )
    # List/filter by lifecycle (the approval queue + list page).
    op.create_index("ix_competitors_org_lifecycle", "competitors", ["organization_id", "lifecycle"])
    # The request -> candidates queue read.
    op.create_index("ix_competitors_discovery_request", "competitors", ["discovery_request_id"])
    # Coverage reads per competitor (profile page).
    op.create_index(
        "ix_competitor_coverage_competitor",
        "competitor_category_coverage",
        ["competitor_id", "category_slug"],
    )
    # The competitor profile's source-health read.
    op.create_index("ix_sources_competitor", "sources", ["organization_id", "competitor_id"])

    # --- 6) row-level security (ADR-0022) -----------------------------------
    for table in ("competitors", "competitor_category_coverage", "discovery_requests"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {table}_tenant_isolation ON {table} "
            f"FOR ALL USING ({_tenant_predicate('organization_id')}) "
            f"WITH CHECK ({_tenant_predicate('organization_id')})"
        )

    # --- 7) least-privilege grants (ADR-0023) -------------------------------
    app_role = _app_role()
    for table in ("competitors", "competitor_category_coverage", "discovery_requests"):
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO {app_role}")


def downgrade() -> None:
    op.drop_index("ix_sources_competitor", table_name="sources")
    op.drop_column("sources", "competitor_id")
    op.drop_table("discovery_requests")
    op.drop_index("ix_competitor_coverage_competitor", table_name="competitor_category_coverage")
    op.drop_table("competitor_category_coverage")
    op.drop_index("ix_competitors_discovery_request", table_name="competitors")
    op.drop_index("ix_competitors_org_lifecycle", table_name="competitors")
    op.drop_index("uq_competitors_org_url", table_name="competitors")
    op.drop_table("competitors")
