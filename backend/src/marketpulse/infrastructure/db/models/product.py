"""Product ORM model (Phase 3, FR-020) — the category-neutral canonical identity.

Universal identity fields only; category-specific values live in the JSONB
``attributes`` object validated against the category schema. ``current_*`` columns
are the REPLACEABLE projection of the latest accepted observation (ADR-005); the
append-only history lives in ``product_observations``. Money is NUMERIC, never
floating point (blueprint 7.7). ``identity_key`` is unique per tenant.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import ForeignKey, Numeric, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from marketpulse.infrastructure.db.base import Base

if TYPE_CHECKING:
    from marketpulse.infrastructure.db.models.category import CategoryDefinitionORM
    from marketpulse.infrastructure.db.models.organization import OrganizationORM


class ProductORM(Base):
    __tablename__ = "products"
    __table_args__ = (
        UniqueConstraint("organization_id", "identity_key", name="uq_product_org_identity"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    category_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("category_definitions.id", ondelete="CASCADE"),
        nullable=False,
    )
    display_name: Mapped[str] = mapped_column(String(300), nullable=False)
    brand: Mapped[str] = mapped_column(String(120), nullable=False)
    manufacturer: Mapped[str | None] = mapped_column(String(120), nullable=True)
    canonical_model: Mapped[str | None] = mapped_column(String(200), nullable=True)
    sku: Mapped[str | None] = mapped_column(String(64), nullable=True)
    gtin: Mapped[str | None] = mapped_column(String(32), nullable=True)
    canonical_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    attributes: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    attributes_schema_version: Mapped[int] = mapped_column(nullable=False, default=1)
    identity_key: Mapped[str] = mapped_column(String(500), nullable=False)
    # Closed set in the service layer: "active" | "retired".
    lifecycle_status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    # Current projection (replaceable; history is not — ADR-005).
    current_price: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    current_currency: Mapped[str | None] = mapped_column(String(3), nullable=True)
    current_availability: Mapped[str | None] = mapped_column(String(16), nullable=True)
    last_observed_at: Mapped[datetime | None] = mapped_column(nullable=True)
    created_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())

    organization: Mapped[OrganizationORM] = relationship("OrganizationORM", passive_deletes=True)
    category: Mapped[CategoryDefinitionORM] = relationship(
        "CategoryDefinitionORM", passive_deletes=True
    )
