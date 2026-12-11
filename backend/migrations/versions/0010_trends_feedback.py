"""Trend signals, feedback items, themes (Phase 10, blueprint §10.3/10.4 + 7.4).

Three additive tables (no existing table changes; append-only rows untouched):

- ``trend_signals`` — §10.4's required fields: topic, geography, period, source,
  measure, unit, value, sample metadata (when the source provides it), collected
  date, methodology and limitations (both REQUIRED — FR-050). The UNIQUE
  (organization_id, topic, geography, period, source) index makes ingestion
  idempotent: the same external fact ingested twice is ONE signal. ``is_small_sample``
  is derived from the source's own sample metadata when it exists.
- ``feedback_items`` — §10.3's sanitized evidence: source, URL, published date,
  permission basis (FR-051), sanitized text (privacy filtering happened BEFORE
  storage), reuse-permitted flag, product/category association. UNIQUE
  (organization_id, source_name, external_ref) — a re-imported review is ONE item.
- ``feedback_themes`` — FR-052's derived interpretation: theme, stance, sample
  size, method + extractor version, EVIDENCE ITEM LINKS (mandatory), confidence,
  limitations, scope. UNIQUE (organization_id, scope_key, theme, stance) — the
  deterministic extractor's regeneration replaces a scope's themes atomically and
  can never duplicate (scope_key exists because SQL UNIQUEs treat NULLs as
  distinct).

RLS on every table (ADR-0022), least-privilege grants (ADR-0023). New audit actions
trends.ingested / feedback.ingested record the ingestion decisions; theme
regeneration is deterministic from items (re-derivable), so only ingestions audit.
"""

from __future__ import annotations

import os
import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0010"
down_revision: str | Sequence[str] | None = "0009"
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
    # --- trend signals (§10.4: external evidence with its methodology) --------
    op.create_table(
        "trend_signals",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("topic", sa.String(200), nullable=False),
        sa.Column("geography", sa.String(8), nullable=False),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("source_name", sa.String(200), nullable=False),
        sa.Column("source_url", sa.Text(), nullable=True),
        # measure: search_interest (closed set in the service)
        sa.Column("measure", sa.String(32), nullable=False),
        # unit: relative_0_100 (the anti-masquerade field, §13.6)
        sa.Column("unit", sa.String(32), nullable=False),
        sa.Column("value", sa.Numeric(8, 4), nullable=False),
        sa.Column("methodology", sa.Text(), nullable=False),
        sa.Column("limitations", sa.Text(), nullable=False),
        sa.Column("sample_metadata", postgresql.JSONB(), nullable=True),
        sa.Column("is_small_sample", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column(
            "collected_at",
            sa.TIMESTAMP(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "created_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint(
            "organization_id",
            "topic",
            "geography",
            "period_start",
            "period_end",
            "source_name",
            name="uq_trend_org_topic_geo_period_source",
        ),
    )
    op.create_index(
        "ix_trend_signals_org_created_at",
        "trend_signals",
        ["organization_id", sa.text("created_at DESC")],
    )
    op.create_index(
        "ix_trend_signals_org_topic_geo",
        "trend_signals",
        ["organization_id", "topic", "geography"],
    )

    # --- feedback items (§10.3: sanitized permitted evidence) -----------------
    op.create_table(
        "feedback_items",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("source_name", sa.String(200), nullable=False),
        sa.Column("source_url", sa.Text(), nullable=True),
        sa.Column("external_ref", sa.String(300), nullable=False),
        sa.Column("published_at", sa.Date(), nullable=False),
        # SANITIZED text: emails/phones/URLs stripped BEFORE storage (§10.3)
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("permission_basis", sa.Text(), nullable=False),
        sa.Column("reuse_permitted", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column(
            "product_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("products.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("category_slug", sa.String(64), nullable=True),
        sa.Column(
            "collected_at",
            sa.TIMESTAMP(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "created_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint(
            "organization_id", "source_name", "external_ref", name="uq_feedback_org_source_ref"
        ),
    )
    op.create_index(
        "ix_feedback_items_org_created_at",
        "feedback_items",
        ["organization_id", sa.text("created_at DESC")],
    )
    op.create_index(
        "ix_feedback_items_org_scope",
        "feedback_items",
        ["organization_id", "category_slug", "product_id"],
    )

    # --- feedback themes (FR-052: derived, linked, versioned) -----------------
    op.create_table(
        "feedback_themes",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("theme", sa.String(120), nullable=False),
        # stance: positive|negative|mixed|neutral (closed set in the service)
        sa.Column("stance", sa.String(16), nullable=False),
        sa.Column("sample_size", sa.Integer(), nullable=False),
        sa.Column("method", sa.String(64), nullable=False),
        sa.Column("extractor_version", sa.Integer(), nullable=False),
        # FR-052: the underlying item ids — an insight without links is invalid
        sa.Column("evidence_item_ids", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column("confidence", sa.Numeric(5, 4), nullable=False),
        sa.Column("is_small_sample", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("limitations", sa.Text(), nullable=False),
        sa.Column("scope_key", sa.String(320), nullable=False),
        sa.Column(
            "product_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("products.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("category_slug", sa.String(64), nullable=True),
        sa.Column(
            "created_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint(
            "organization_id",
            "scope_key",
            "theme",
            "stance",
            name="uq_theme_org_scope_theme_stance",
        ),
    )
    op.create_index(
        "ix_feedback_themes_org_created_at",
        "feedback_themes",
        ["organization_id", sa.text("created_at DESC")],
    )

    # --- row-level security (ADR-0022) on all three tables --------------------
    for table in ("trend_signals", "feedback_items", "feedback_themes"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {table}_tenant_isolation ON {table} "
            f"FOR ALL USING ({_tenant_predicate('organization_id')}) "
            f"WITH CHECK ({_tenant_predicate('organization_id')})"
        )

    # --- least-privilege grants (ADR-0023) --------------------------------
    app_role = _app_role()
    for table in ("trend_signals", "feedback_items", "feedback_themes"):
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO {app_role}")


def downgrade() -> None:
    op.drop_index("ix_feedback_themes_org_created_at", table_name="feedback_themes")
    op.drop_table("feedback_themes")
    op.drop_index("ix_feedback_items_org_scope", table_name="feedback_items")
    op.drop_index("ix_feedback_items_org_created_at", table_name="feedback_items")
    op.drop_table("feedback_items")
    op.drop_index("ix_trend_signals_org_topic_geo", table_name="trend_signals")
    op.drop_index("ix_trend_signals_org_created_at", table_name="trend_signals")
    op.drop_table("trend_signals")
