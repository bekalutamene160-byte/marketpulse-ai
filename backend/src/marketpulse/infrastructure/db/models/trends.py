"""Trend/feedback ORM models (Phase 10, blueprint §10.3/10.4 + §7.4).

Three rows-spaces: ``trend_signals`` (external evidence with mandatory
methodology/limitations — the anti-masquerade model), ``feedback_items``
(sanitized permitted evidence), ``feedback_themes`` (derived, linked,
versioned). The uniqueness rules that make ingestion idempotent and theme
regeneration non-duplicating live in migration 0010.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import Boolean, Date, ForeignKey, Index, Integer, Numeric, String, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from marketpulse.infrastructure.db.base import Base

if TYPE_CHECKING:
    from marketpulse.infrastructure.db.models.organization import OrganizationORM
    from marketpulse.infrastructure.db.models.product import ProductORM


class TrendSignalORM(Base):
    __tablename__ = "trend_signals"
    __table_args__ = (
        Index("ix_trend_signals_org_created_at", "organization_id", text("created_at DESC")),
        Index("ix_trend_signals_org_topic_geo", "organization_id", "topic", "geography"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    topic: Mapped[str] = mapped_column(String(200), nullable=False)
    geography: Mapped[str] = mapped_column(String(8), nullable=False)
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    period_end: Mapped[date] = mapped_column(Date, nullable=False)
    source_name: Mapped[str] = mapped_column(String(200), nullable=False)
    source_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    # measure/unit: closed sets validated in the service (domain/trends.py);
    # the unit IS the anti-masquerade field (§13.6)
    measure: Mapped[str] = mapped_column(String(32), nullable=False)
    unit: Mapped[str] = mapped_column(String(32), nullable=False)
    value: Mapped[Decimal] = mapped_column(Numeric(8, 4), nullable=False)
    methodology: Mapped[str] = mapped_column(Text, nullable=False)
    limitations: Mapped[str] = mapped_column(Text, nullable=False)
    sample_metadata: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    is_small_sample: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    collected_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())
    created_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())

    organization: Mapped[OrganizationORM] = relationship("OrganizationORM", passive_deletes=True)


class FeedbackItemORM(Base):
    __tablename__ = "feedback_items"
    __table_args__ = (
        Index("ix_feedback_items_org_created_at", "organization_id", text("created_at DESC")),
        Index("ix_feedback_items_org_scope", "organization_id", "category_slug", "product_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    source_name: Mapped[str] = mapped_column(String(200), nullable=False)
    source_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    external_ref: Mapped[str] = mapped_column(String(300), nullable=False)
    published_at: Mapped[date] = mapped_column(Date, nullable=False)
    # SANITIZED: the privacy filter ran before storage (§10.3)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    permission_basis: Mapped[str] = mapped_column(Text, nullable=False)
    reuse_permitted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    product_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("products.id", ondelete="SET NULL"),
        nullable=True,
    )
    category_slug: Mapped[str | None] = mapped_column(String(64), nullable=True)
    collected_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())
    created_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())

    organization: Mapped[OrganizationORM] = relationship("OrganizationORM", passive_deletes=True)
    product: Mapped[ProductORM] = relationship("ProductORM", passive_deletes=True)


class FeedbackThemeORM(Base):
    __tablename__ = "feedback_themes"
    __table_args__ = (
        Index("ix_feedback_themes_org_created_at", "organization_id", text("created_at DESC")),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    theme: Mapped[str] = mapped_column(String(120), nullable=False)
    # stance: positive|negative|mixed|neutral (closed set in the service)
    stance: Mapped[str] = mapped_column(String(16), nullable=False)
    sample_size: Mapped[int] = mapped_column(Integer, nullable=False)
    method: Mapped[str] = mapped_column(String(64), nullable=False)
    extractor_version: Mapped[int] = mapped_column(Integer, nullable=False)
    # FR-052: the underlying item ids — mandatory links
    evidence_item_ids: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, default=list)
    confidence: Mapped[Decimal] = mapped_column(Numeric(5, 4), nullable=False)
    is_small_sample: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    limitations: Mapped[str] = mapped_column(Text, nullable=False)
    # scope_key exists because SQL UNIQUEs treat NULLs as distinct
    scope_key: Mapped[str] = mapped_column(String(320), nullable=False)
    product_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("products.id", ondelete="SET NULL"),
        nullable=True,
    )
    category_slug: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())

    organization: Mapped[OrganizationORM] = relationship("OrganizationORM", passive_deletes=True)
    product: Mapped[ProductORM] = relationship("ProductORM", passive_deletes=True)
