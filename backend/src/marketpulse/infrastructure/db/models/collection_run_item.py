"""Collection run item ORM model (blueprint 7.4) — one row's outcome in a batch.

Rejected rows are first-class records: row index, machine-readable error code
and a human reason — the "rejected rows are inspectable" exit gate is a SELECT
on this table, not a log line. Accepted rows point at the product the row
produced or updated. INSERT-only for the application role.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from sqlalchemy import ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from marketpulse.infrastructure.db.base import Base

if TYPE_CHECKING:
    from marketpulse.infrastructure.db.models.collection_run import CollectionRunORM
    from marketpulse.infrastructure.db.models.organization import OrganizationORM
    from marketpulse.infrastructure.db.models.product import ProductORM


class CollectionRunItemORM(Base):
    __tablename__ = "collection_run_items"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    run_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("collection_runs.id", ondelete="CASCADE"),
        nullable=False,
    )
    # One outcome per row per run; retries (Phase 5) get their own item row.
    row_index: Mapped[int] = mapped_column(Integer, nullable=False)
    # "accepted" | "rejected" (closed set, validated in the service).
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    external_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    product_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("products.id", ondelete="SET NULL"),
        nullable=True,
    )

    run: Mapped[CollectionRunORM] = relationship("CollectionRunORM", passive_deletes=True)
    organization: Mapped[OrganizationORM] = relationship("OrganizationORM", passive_deletes=True)
    product: Mapped[ProductORM | None] = relationship("ProductORM", passive_deletes=True)

    __table_args__ = (UniqueConstraint("run_id", "row_index", name="uq_run_item_row"),)
