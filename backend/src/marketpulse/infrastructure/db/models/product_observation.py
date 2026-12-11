"""Product observation ORM model (Phase 3) — APPEND-ONLY normalized facts (ADR-005).

The application never updates or deletes a row here (enforced by grants: the app
role gets SELECT/INSERT only, blueprint 7.4). Each row is one time-stamped,
source-attributed fact: price/currency/availability plus a snapshot of the
product's attributes at observation time. Provenance fields follow blueprint 7.3.
Index (product_id, observed_at DESC) serves the history/time-series read path.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import ForeignKey, Index, Numeric, String, func, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from marketpulse.infrastructure.db.base import Base


class ProductObservationORM(Base):
    __tablename__ = "product_observations"
    __table_args__ = (
        Index(
            "ix_product_observations_product_observed_at",
            "product_id",
            text("observed_at DESC"),
        ),
        Index(
            "ix_product_observations_org_collected_at",
            "organization_id",
            text("collected_at DESC"),
        ),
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
    # Nullable: an observation may exist before/without a known listing page.
    listing_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("product_listings.id", ondelete="SET NULL"),
        nullable=True,
    )
    source_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("sources.id", ondelete="CASCADE"),
        nullable=False,
    )
    # Closed set in the service layer: "manual" | "csv" | "web" | "api".
    capture_method: Mapped[str] = mapped_column(String(16), nullable=False)
    observed_at: Mapped[datetime] = mapped_column(nullable=False)
    collected_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())
    price: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), nullable=True)
    currency: Mapped[str | None] = mapped_column(String(3), nullable=True)
    # "in_stock" | "out_of_stock" | "preorder" | "unknown" — absence of data is
    # "unknown", never an inferred stock state (blueprint 7.2).
    availability: Mapped[str | None] = mapped_column(String(16), nullable=True)
    attributes_snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    source_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # "accepted" | "rejected" | "flagged" — closed set, service-layer validated.
    quality_status: Mapped[str] = mapped_column(String(16), nullable=False, default="accepted")

    product = relationship("ProductORM", passive_deletes=True)
