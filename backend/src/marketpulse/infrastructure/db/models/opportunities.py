"""Opportunity ORM models (Phase 11, blueprint §10.5 + §7.4).

``opportunities`` (score/confidence stored separately, the reproducible factor
breakdown, the FR-064 texts, review status + owner notes), ``opportunity_evidence``
(explicit supporting/contradicting links with JSONB references to the REAL
underlying rows), ``opportunity_settings`` (the FR-061 configuration: weights +
fit). The uniqueness rules live in migration 0011.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from marketpulse.infrastructure.db.base import Base

if TYPE_CHECKING:
    from marketpulse.infrastructure.db.models.organization import OrganizationORM


class OpportunityORM(Base):
    __tablename__ = "opportunities"
    __table_args__ = (
        UniqueConstraint("organization_id", "category_slug", name="uq_opportunity_org_category"),
        Index("ix_opportunities_org_created_at", "organization_id", text("created_at DESC")),
        Index("ix_opportunities_org_status", "organization_id", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    category_slug: Mapped[str] = mapped_column(String(64), nullable=False)
    display_name: Mapped[str] = mapped_column(String(200), nullable=False)
    # score and confidence are SEPARATE numbers (FR-062)
    score: Mapped[Decimal] = mapped_column(Numeric(5, 1), nullable=False)
    confidence: Mapped[Decimal] = mapped_column(Numeric(4, 2), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="new")
    score_version: Mapped[int] = mapped_column(Integer, nullable=False)
    # the exit gate: reproducible from this stored breakdown
    factor_breakdown: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    why: Mapped[str] = mapped_column(Text, nullable=False)
    assumptions: Mapped[str] = mapped_column(Text, nullable=False)
    limitations: Mapped[str] = mapped_column(Text, nullable=False)
    validate_next: Mapped[str] = mapped_column(Text, nullable=False)
    owner_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())

    organization: Mapped[OrganizationORM] = relationship("OrganizationORM", passive_deletes=True)


class OpportunityEvidenceORM(Base):
    __tablename__ = "opportunity_evidence"
    __table_args__ = (
        Index("ix_opportunity_evidence_org_opp", "organization_id", "opportunity_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    opportunity_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("opportunities.id", ondelete="CASCADE"),
        nullable=False,
    )
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    source_type: Mapped[str] = mapped_column(String(32), nullable=False)
    ref: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())

    organization: Mapped[OrganizationORM] = relationship("OrganizationORM", passive_deletes=True)


class OpportunitySettingsORM(Base):
    __tablename__ = "opportunity_settings"
    __table_args__ = (UniqueConstraint("organization_id", name="uq_opportunity_settings_org"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    weights: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    fit_categories: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list
    )
    location: Mapped[str | None] = mapped_column(String(120), nullable=True)
    customer_segment: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())

    organization: Mapped[OrganizationORM] = relationship("OrganizationORM", passive_deletes=True)
