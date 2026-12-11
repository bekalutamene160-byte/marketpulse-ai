"""Product match ORM model (Phase 8, blueprint 7.4 ``product_matches``).

One row per (listing, product) pair: the engine's proposal (type/score/method/
matched fields/conflicts) plus the human decision (status/reviewer/review
time). The ONE-CONFIRMED-MATCH-PER-LISTING guarantee lives in migration 0008's
partial unique index; §7.4's ``competitor_product_listings`` semantics are
merged here (documented in the migration).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import ForeignKey, Index, Integer, Numeric, String, func, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from marketpulse.infrastructure.db.base import Base

if TYPE_CHECKING:
    from marketpulse.infrastructure.db.models.organization import OrganizationORM
    from marketpulse.infrastructure.db.models.product import ProductORM
    from marketpulse.infrastructure.db.models.product_listing import ProductListingORM


class ProductMatchORM(Base):
    __tablename__ = "product_matches"
    __table_args__ = (
        Index(
            "uq_match_listing_confirmed",
            "organization_id",
            "listing_id",
            unique=True,
            postgresql_where=(text("status = 'confirmed'")),
        ),
        Index("ix_matches_org_status", "organization_id", "status"),
        Index("ix_matches_product", "product_id", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    listing_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("product_listings.id", ondelete="CASCADE"),
        nullable=False,
    )
    product_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("products.id", ondelete="CASCADE"),
        nullable=False,
    )
    # Closed sets validated in the service (domain/matching.py):
    # match_type: exact|probable|ambiguous; status: confirmed|pending|rejected
    match_type: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    score: Mapped[Decimal] = mapped_column(Numeric(5, 4), nullable=False)
    # method: identifier|identity|rules — the reproducible HOW (§21)
    method: Mapped[str] = mapped_column(String(16), nullable=False)
    matched_fields: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, default=list)
    conflicts: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, default=list)
    detail: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    category_slug: Mapped[str] = mapped_column(String(64), nullable=False)
    schema_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    proposed_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())
    reviewer_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(nullable=True)
    created_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        nullable=False, server_default=func.now(), onupdate=func.now()
    )

    organization: Mapped[OrganizationORM] = relationship("OrganizationORM", passive_deletes=True)
    listing: Mapped[ProductListingORM] = relationship("ProductListingORM", passive_deletes=True)
    product: Mapped[ProductORM] = relationship("ProductORM", passive_deletes=True)
