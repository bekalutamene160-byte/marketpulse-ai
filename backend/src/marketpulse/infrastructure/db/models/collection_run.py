"""Collection run ORM model (blueprint 7.4) — one bounded import/collection attempt.

Phase 4 uses it for CSV import batches; Phase 6 reuses it unchanged for website
collection, which is why the fields are connector-neutral (attempt, error
classification, timing). The batch-level counts live here; per-row outcomes live
in ``collection_run_items``. ``mapping_fingerprint`` carries the CSV idempotency
key (blueprint 8.4) so a repeated commit is DETECTABLE, not just unlikely.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import ForeignKey, Integer, String, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from marketpulse.infrastructure.db.base import Base

if TYPE_CHECKING:
    from marketpulse.infrastructure.db.models.evidence_item import EvidenceItemORM
    from marketpulse.infrastructure.db.models.organization import OrganizationORM
    from marketpulse.infrastructure.db.models.source import SourceORM


class CollectionRunORM(Base):
    __tablename__ = "collection_runs"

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
    # "csv_import" now; "web_collection" etc. arrive with their phases.
    run_type: Mapped[str] = mapped_column(String(24), nullable=False)
    # "running" -> "completed" ("failed" is for the Phase 5 durable worker).
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    records_seen: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    records_accepted: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    records_rejected: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # None | "row_validation" | "import_error" — the coarse failure class (7.4).
    error_classification: Mapped[str | None] = mapped_column(String(32), nullable=True)
    evidence_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("evidence_items.id", ondelete="SET NULL"),
        nullable=True,
    )
    mapping_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    started_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(nullable=True)

    organization: Mapped[OrganizationORM] = relationship("OrganizationORM", passive_deletes=True)
    source: Mapped[SourceORM] = relationship("SourceORM", passive_deletes=True)
    evidence: Mapped[EvidenceItemORM | None] = relationship("EvidenceItemORM", passive_deletes=True)
