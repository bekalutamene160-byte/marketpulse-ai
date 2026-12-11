"""Source capability ORM model (Phase 6, blueprint 7.4 ``source_capabilities``).

The CURRENT verified state per ability for one source — the projection that
``owner approval`` gates on and the monitoring center will read. Replaced
atomically on every inspection (one DELETE+INSERT in the service transaction);
the full inspection SNAPSHOT (samples, robots, hints) lives in
``sources.capability_report`` JSONB, so history is the snapshot, present
state is this table (7.2's append-only facts + current projections, applied
to capabilities).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import ForeignKey, String, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from marketpulse.infrastructure.db.base import Base

if TYPE_CHECKING:
    from marketpulse.infrastructure.db.models.organization import OrganizationORM
    from marketpulse.infrastructure.db.models.source import SourceORM


class SourceCapabilityORM(Base):
    __tablename__ = "source_capabilities"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    source_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("sources.id", ondelete="CASCADE"),
        nullable=False,
    )
    # Closed sets validated in the service: capability in WebCapability,
    # status in CapabilityStatus (domain/web_collection.py).
    capability: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    detail: Mapped[str] = mapped_column(Text, nullable=False, default="")
    verified_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())

    __table_args__ = (UniqueConstraint("source_id", "capability", name="uq_source_capability"),)

    organization: Mapped[OrganizationORM] = relationship("OrganizationORM", passive_deletes=True)
    source: Mapped[SourceORM] = relationship("SourceORM", passive_deletes=True)
