"""Product listing ORM model (Phase 3) — a source-specific product representation.

A listing is NOT the product: it is one source's page/offer for it (blueprint 4).
``external_id`` is the source's own identifier; the (source_id, external_id)
unique constraint is what makes repeated imports idempotent (FR-046). The listing
lifecycle (``active``/``removed``/``unknown``) is observed, never inferred from a
partial scrape (blueprint 7.2).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import ForeignKey, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from marketpulse.infrastructure.db.base import Base

if TYPE_CHECKING:
    from marketpulse.infrastructure.db.models.organization import OrganizationORM
    from marketpulse.infrastructure.db.models.product import ProductORM
    from marketpulse.infrastructure.db.models.source import SourceORM


class ProductListingORM(Base):
    __tablename__ = "product_listings"
    __table_args__ = (
        UniqueConstraint("source_id", "external_id", name="uq_listing_source_external"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    product_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("products.id", ondelete="CASCADE"),
        nullable=False,
    )
    source_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("sources.id", ondelete="CASCADE"),
        nullable=False,
    )
    external_id: Mapped[str] = mapped_column(String(200), nullable=False)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    listing_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # Closed set in the service layer: "active" | "removed" | "unknown".
    listing_status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    first_seen_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())
    last_seen_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())
    created_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())

    organization: Mapped[OrganizationORM] = relationship("OrganizationORM", passive_deletes=True)
    product: Mapped[ProductORM] = relationship("ProductORM", passive_deletes=True)
    source: Mapped[SourceORM] = relationship("SourceORM", passive_deletes=True)
