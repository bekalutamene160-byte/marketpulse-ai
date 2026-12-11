"""Product matches: competitor listings mapped to canonical products (Phase 8).

Blueprint §20 Phase 8 + §7.4 + §10.1: the ``product_matches`` entity —
"listing/product pair, match type, score, rationale, reviewer, status". The
§7.4 ``competitor_product_listings`` entity (competitor listing → canonical
product mapping) is consciously MERGED here: identical semantics (a competitor
listing mapped to the customer's canonical product), one table, no duplicated
truth — the owning service documents the decision.

Shape decisions:
- ``match_type``: exact|probable|ambiguous (the engine's 10.1 ladder; a human
  decision maps a proposal to confirmed/rejected — `unmatched` is a RESULT,
  never a row, and `rejected` lives in ``status``).
- ``status``: confirmed|pending|rejected. exact/probable auto-confirm at
  proposal time (method recorded); ambiguous lands ``pending`` in the review
  queue; confirm/reject sets reviewer + reviewed_at.
- ONE CONFIRMED MATCH PER LISTING is a database guarantee: partial unique
  index on (organization_id, listing_id) WHERE status='confirmed'. Multiple
  PENDING candidates per listing are legal (ambiguity means alternatives).
- ``score`` Numeric(5,4) (0..1); ``method`` records HOW the score was produced
  (identifier|identity|rules) so any match is reproducible from stored inputs
  (§21: score reproducible from stored inputs).
- RLS on the table (ADR-0022), least-privilege grants (ADR-0023); rows are
  mutable state (status transitions) so full DML.
- NO changes to append-only tables: price_observations stay exactly as they
  are (7.2/FR-044); the variant bucket key is DERIVED deterministically at
  read time (domain/price_intelligence.variant_key), never denormalized.
"""

from __future__ import annotations

import os
import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0008"
down_revision: str | Sequence[str] | None = "0007"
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
    op.create_table(
        "product_matches",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "listing_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("product_listings.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "product_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("products.id", ondelete="CASCADE"),
            nullable=False,
        ),
        # match_type: exact|probable|ambiguous (10.1; closed set in the service)
        sa.Column("match_type", sa.String(16), nullable=False),
        # status: confirmed|pending|rejected (human decisions recorded)
        sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("score", sa.Numeric(5, 4), nullable=False),
        # method: identifier|identity|rules (how the score was produced)
        sa.Column("method", sa.String(16), nullable=False),
        sa.Column("matched_fields", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column("conflicts", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column("detail", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("category_slug", sa.String(64), nullable=False),
        sa.Column("schema_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column(
            "proposed_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "reviewer_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("reviewed_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("organization_id", "listing_id", "product_id", name="uq_match_pair"),
    )

    # --- indexes (the read paths the application actually uses; 7.5) ----
    # ONE CONFIRMED match per listing (the database guarantee).
    op.create_index(
        "uq_match_listing_confirmed",
        "product_matches",
        ["organization_id", "listing_id"],
        unique=True,
        postgresql_where=sa.text("status = 'confirmed'"),
    )
    # The review queue + filtered lists.
    op.create_index("ix_matches_org_status", "product_matches", ["organization_id", "status"])
    # Per-product reads (the price intelligence comparison).
    op.create_index("ix_matches_product", "product_matches", ["product_id", "status"])

    # --- row-level security (ADR-0022) -----------------------------------
    op.execute("ALTER TABLE product_matches ENABLE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY product_matches_tenant_isolation ON product_matches "
        f"FOR ALL USING ({_tenant_predicate('organization_id')}) "
        f"WITH CHECK ({_tenant_predicate('organization_id')})"
    )

    # --- least-privilege grants (ADR-0023) --------------------------------
    app_role = _app_role()
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON product_matches TO {app_role}")


def downgrade() -> None:
    op.drop_index("ix_matches_product", table_name="product_matches")
    op.drop_index("ix_matches_org_status", table_name="product_matches")
    op.drop_index("uq_match_listing_confirmed", table_name="product_matches")
    op.drop_table("product_matches")
