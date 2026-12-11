"""Category/product catalogue: categories, sources, products, listings, observations.

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-21

Phase 3 adds the catalogue slice of blueprint 7.4 (ADR-005/006):

1. ``category_definitions`` — per-tenant category configuration with a VERSIONED
   attribute schema (bumped on every change; products remember the version they
   validated against).
2. ``sources`` — minimal provenance root for listings/observations. Credentials,
   capabilities and schedules arrive with their own phases (4/5/6).
3. ``products`` — the category-neutral canonical identity (FR-020). Category
   attributes live ONLY in the JSONB ``attributes`` object. ``current_*`` columns
   are the replaceable projection of the latest accepted observation; the
   append-only history lives in ``product_observations`` (ADR-005).
4. ``product_variants`` / ``product_listings`` — variants (FR-023) and source-
   specific representations; the (source_id, external_id) unique constraint makes
   repeated imports idempotent (FR-046).
5. ``product_observations`` — append-only normalized facts with provenance
   (blueprint 7.3). The application role gets SELECT/INSERT only: no UPDATE/DELETE
   grant exists, so even a repository bug cannot rewrite history (FR-044).

Row-level security follows migration 0001's per-table tenant-isolation pattern on
``organization_id`` for every new table; indexes cover the read paths the
application actually uses (list by category, history by product/time).
"""

from __future__ import annotations

import os
import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003"
down_revision: str | Sequence[str] | None = "0002"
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


_TENANT_TABLES_ORG_SCOPED = [
    "category_definitions",
    "sources",
    "products",
    "product_variants",
    "product_listings",
    "product_observations",
]


def upgrade() -> None:
    op.create_table(
        "category_definitions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("slug", sa.String(64), nullable=False),
        sa.Column("display_name", sa.String(200), nullable=False),
        # Bumped on EVERY schema change; products remember the version they used.
        sa.Column("schema_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column(
            "attributes_schema",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "comparison_profile",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "created_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("organization_id", "slug", name="uq_category_org_slug"),
    )

    op.create_table(
        "sources",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("source_type", sa.String(16), nullable=False, server_default="manual"),
        # FR-012: customer-owned and competitor data never mix.
        sa.Column("is_customer_owned", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column(
            "created_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )

    op.create_table(
        "products",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "category_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("category_definitions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("display_name", sa.String(300), nullable=False),
        sa.Column("brand", sa.String(120), nullable=False),
        sa.Column("manufacturer", sa.String(120), nullable=True),
        sa.Column("canonical_model", sa.String(200), nullable=True),
        sa.Column("sku", sa.String(64), nullable=True),
        sa.Column("gtin", sa.String(32), nullable=True),
        sa.Column("canonical_url", sa.String(500), nullable=True),
        sa.Column("attributes", postgresql.JSONB(), nullable=False),
        sa.Column("attributes_schema_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("identity_key", sa.String(500), nullable=False),
        sa.Column("lifecycle_status", sa.String(16), nullable=False, server_default="active"),
        # NUMERIC, never float (blueprint 7.7).
        sa.Column("current_price", sa.Numeric(14, 4), nullable=True),
        sa.Column("current_currency", sa.String(3), nullable=True),
        sa.Column("current_availability", sa.String(16), nullable=True),
        sa.Column("last_observed_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("organization_id", "identity_key", name="uq_product_org_identity"),
    )

    op.create_table(
        "product_variants",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "product_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("products.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("sku", sa.String(64), nullable=True),
        sa.Column(
            "attributes", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")
        ),
        sa.Column(
            "created_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )

    op.create_table(
        "product_listings",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "product_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("products.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "source_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("sources.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("external_id", sa.String(200), nullable=False),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("listing_url", sa.String(500), nullable=True),
        sa.Column("listing_status", sa.String(16), nullable=False, server_default="active"),
        sa.Column(
            "first_seen_at",
            sa.TIMESTAMP(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "last_seen_at",
            sa.TIMESTAMP(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "created_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("source_id", "external_id", name="uq_listing_source_external"),
    )

    op.create_table(
        "product_observations",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "organization_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "product_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("products.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "listing_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("product_listings.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "source_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("sources.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("capture_method", sa.String(16), nullable=False),
        sa.Column("observed_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column(
            "collected_at",
            sa.TIMESTAMP(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("price", sa.Numeric(14, 4), nullable=True),
        sa.Column("currency", sa.String(3), nullable=True),
        sa.Column("availability", sa.String(16), nullable=True),
        sa.Column(
            "attributes_snapshot",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("source_url", sa.String(500), nullable=True),
        sa.Column("content_hash", sa.String(64), nullable=True),
        sa.Column("quality_status", sa.String(16), nullable=False, server_default="accepted"),
    )

    # --- indexes (the read paths the application uses; blueprint 7.5) ---
    op.create_index("ix_products_org_category", "products", ["organization_id", "category_id"])
    op.create_index(
        "ix_product_variants_org_product", "product_variants", ["organization_id", "product_id"]
    )
    op.create_index(
        "ix_product_listings_org_product", "product_listings", ["organization_id", "product_id"]
    )
    # The time-series read path (history endpoint, later: price charts/alerts).
    op.create_index(
        "ix_product_observations_product_observed_at",
        "product_observations",
        ["product_id", sa.text("observed_at DESC")],
    )
    op.create_index(
        "ix_product_observations_org_collected_at",
        "product_observations",
        ["organization_id", sa.text("collected_at DESC")],
    )

    # --- row-level security (ADR-0022), same pattern as migration 0001 ---
    for table in _TENANT_TABLES_ORG_SCOPED:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {table}_tenant_isolation ON {table} "
            f"FOR ALL USING ({_tenant_predicate('organization_id')}) "
            f"WITH CHECK ({_tenant_predicate('organization_id')})"
        )

    # --- least-privilege grants to the application role (ADR-0023) ---
    app_role = _app_role()
    # Categories/sources/products: full tenant-scoped lifecycle.
    op.execute(
        f"GRANT SELECT, INSERT, UPDATE ON category_definitions, sources, products TO {app_role}"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON product_variants, product_listings TO {app_role}")
    # Observations are APPEND-ONLY: no UPDATE/DELETE grant exists at all (FR-044),
    # so history cannot be rewritten even by a compromised application layer.
    op.execute(f"GRANT SELECT, INSERT ON product_observations TO {app_role}")


def downgrade() -> None:
    # Policies are dropped with their tables; reverse FK order for the drop.
    op.drop_table("product_observations")
    op.drop_table("product_listings")
    op.drop_table("product_variants")
    op.drop_table("products")
    op.drop_table("sources")
    op.drop_table("category_definitions")
