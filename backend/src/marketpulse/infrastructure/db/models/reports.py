"""Report ORM model (Phase 13, blueprint FR-085 + §7.4).

``reports`` — one deterministic, evidence-backed draft report per generation:
the composed sections and citations live as JSONB (the stored snapshot is what
every later read and export renders — never a live re-computation), with the
``report_version``, generation timestamp/duration and the honest limitations
text. The optional ``idempotency_key`` (unique per org, partial index in
migration 0013) makes a retried create return the same report. Sections and
citations are bounded JSONB documents (a few KB), not unbounded blobs — the
§7.8 rule about large artifacts applies to page HTML, not to these.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from marketpulse.infrastructure.db.base import Base

if TYPE_CHECKING:
    from marketpulse.infrastructure.db.models.organization import OrganizationORM
    from marketpulse.infrastructure.db.models.user import UserORM


class ReportORM(Base):
    __tablename__ = "reports"
    __table_args__ = (
        Index("ix_reports_org_created_at", "organization_id", text("created_at DESC")),
        Index("ix_reports_org_kind", "organization_id", "kind"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    kind: Mapped[str] = mapped_column(String(40), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="draft")
    params: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    sections: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)
    citations: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)
    limitations: Mapped[str] = mapped_column(Text, nullable=False)
    report_version: Mapped[int] = mapped_column(Integer, nullable=False)
    generated_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())
    generation_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())

    organization: Mapped[OrganizationORM] = relationship("OrganizationORM", passive_deletes=True)

    # The author may be deleted later; the report survives with a null author
    # (same FK policy pattern as workflow evidence references).
    author: Mapped[UserORM | None] = relationship("UserORM", passive_deletes=True)
