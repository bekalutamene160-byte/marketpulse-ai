"""Source ORM model — provenance root + Phase 6 web lifecycle state.

Phase 3 established provenance only (FR-020, blueprint 7.3). Phase 6 adds the
web connection lifecycle (8.2/9.4): the URL, the owner-approval status, the
inspection capability snapshot (samples/robots/hints as JSONB — history per
inspection), the per-ability CURRENT state lives in ``source_capabilities``,
and the sync schedule + health fields the dispatcher sweep and the monitoring
views read (``last attempted`` vs ``last successful`` are separate, 9.4).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import Boolean, ForeignKey, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from marketpulse.infrastructure.db.base import Base

if TYPE_CHECKING:
    from marketpulse.infrastructure.db.models.organization import OrganizationORM


class SourceORM(Base):
    __tablename__ = "sources"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    # Closed set kept in the service layer: "manual" | "csv" | "web" | "api".
    source_type: Mapped[str] = mapped_column(String(16), nullable=False, default="manual")
    # FR-012: customer-owned and competitor data never mix; the flag travels with
    # the source from the first row so later phases inherit the separation.
    is_customer_owned: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # --- Phase 6: web lifecycle (8.2 approval gate + 9.4 schedule/health) ---
    # Closed set in the service layer: "pending" | "inspected" | "approved" |
    # "paused" | "blocked". CSV/manual sources are usable at creation (approved).
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="approved")
    source_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The full inspection snapshot (samples, robots, hints) — replaced per
    # inspection; the per-ability current state lives in source_capabilities.
    capability_report: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    last_inspected_at: Mapped[datetime | None] = mapped_column(nullable=True)
    last_sync_at: Mapped[datetime | None] = mapped_column(nullable=True)
    last_sync_ok_at: Mapped[datetime | None] = mapped_column(nullable=True)
    last_sync_error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_sync_error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    sync_failure_streak: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sync_cadence_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    next_sync_at: Mapped[datetime | None] = mapped_column(nullable=True)
    # The category the collection validates against (bound at approval; the
    # sweep and sync-now read the same binding).
    sync_category_slug: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Phase 7: the competitor this web source observes (monitoring setup after
    # the owner's approval; NULL for customer-owned or unlinked sources).
    competitor_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)

    created_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        nullable=False, server_default=func.now(), onupdate=func.now()
    )

    organization: Mapped[OrganizationORM] = relationship("OrganizationORM", passive_deletes=True)
