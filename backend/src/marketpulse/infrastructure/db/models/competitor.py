"""Competitor intelligence ORM models (Phase 7, blueprint 7.4 + 8.6/8.7).

- ``CompetitorORM`` — ONE business record per rival. Lifecycle/classification
  are closed sets validated in the service layer (same rule as
  ``sources.status``); the discovery-provenance columns carry §8.6's candidate
  facts (evidence, unresolved questions, request link, discovery time).
- ``CompetitorCategoryCoverageORM`` — the per-category facts stored SEPARATELY
  from the business (FR-033/034); unique per (org, competitor, category).
- ``DiscoveryRequestORM`` — one §8.6 workflow run; its candidates are
  ``CompetitorORM`` rows pointing back at it.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import ForeignKey, String, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from marketpulse.infrastructure.db.base import Base

if TYPE_CHECKING:
    from marketpulse.infrastructure.db.models.organization import OrganizationORM


class CompetitorORM(Base):
    __tablename__ = "competitors"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    canonical_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    market: Mapped[str | None] = mapped_column(String(120), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Closed sets validated in the service (domain/competitors.py):
    # lifecycle: candidate|verified|approved|monitored|paused|rejected
    lifecycle: Mapped[str] = mapped_column(String(16), nullable=False, default="candidate")
    # classification: direct|adjacent|potential|irrelevant
    classification: Mapped[str] = mapped_column(String(16), nullable=False, default="potential")
    # origin: manual|discovery
    origin: Mapped[str] = mapped_column(String(16), nullable=False, default="manual")
    # The honest verification snapshot (what the bounded check actually saw).
    verification: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    verified_at: Mapped[datetime | None] = mapped_column(nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(nullable=True)
    # --- discovery provenance (8.6) ---
    discovery_request_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("discovery_requests.id", ondelete="SET NULL"),
        nullable=True,
    )
    discovery_evidence: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    unresolved_questions: Mapped[list[Any] | None] = mapped_column(JSONB, nullable=True)
    discovered_at: Mapped[datetime | None] = mapped_column(nullable=True)

    created_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        nullable=False, server_default=func.now(), onupdate=func.now()
    )

    organization: Mapped[OrganizationORM] = relationship("OrganizationORM", passive_deletes=True)
    coverage: Mapped[list[CompetitorCategoryCoverageORM]] = relationship(
        "CompetitorCategoryCoverageORM",
        passive_deletes=True,
        cascade="all, delete-orphan",
        back_populates="competitor",
    )


class CompetitorCategoryCoverageORM(Base):
    __tablename__ = "competitor_category_coverage"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    competitor_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("competitors.id", ondelete="CASCADE"),
        nullable=False,
    )
    # The slug of a configured category_definitions row (validated in service).
    category_slug: Mapped[str] = mapped_column(String(64), nullable=False)
    # status: verified|not_verified|unknown; confidence: high|medium|low|NULL
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="unknown")
    confidence: Mapped[str | None] = mapped_column(String(8), nullable=True)
    evidence: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    verified_at: Mapped[datetime | None] = mapped_column(nullable=True)
    created_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        UniqueConstraint(
            "organization_id", "competitor_id", "category_slug", name="uq_competitor_coverage"
        ),
    )

    competitor: Mapped[CompetitorORM] = relationship(
        "CompetitorORM", passive_deletes=True, back_populates="coverage"
    )


class DiscoveryRequestORM(Base):
    __tablename__ = "discovery_requests"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    # entry_path: guided|question
    entry_path: Mapped[str] = mapped_column(String(16), nullable=False)
    market: Mapped[str | None] = mapped_column(String(120), nullable=True)
    business_type: Mapped[str | None] = mapped_column(String(120), nullable=True)
    category_slugs: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, default=list)
    query: Mapped[str | None] = mapped_column(Text, nullable=True)
    # status: requested|searching|candidates_found|verifying|owner_review|completed
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="requested")
    # The provider that answered (NULL = none configured — the honest contract).
    provider: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    candidates_found: Mapped[int] = mapped_column(nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        nullable=False, server_default=func.now(), onupdate=func.now()
    )

    organization: Mapped[OrganizationORM] = relationship("OrganizationORM", passive_deletes=True)
