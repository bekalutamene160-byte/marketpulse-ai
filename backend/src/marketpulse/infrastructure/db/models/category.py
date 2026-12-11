"""Category definition ORM model (Phase 3, ADR-006) — tenant-scoped configuration.

A category is the tenant's OWN configuration: slug, versioned attribute schema and
comparison profile. RLS on ``organization_id`` keeps every tenant's categories
separate; the (organization_id, slug) unique constraint makes slugs stable per
tenant while two tenants may both define ``laptops``.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import ForeignKey, Integer, String, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from marketpulse.infrastructure.db.base import Base

if TYPE_CHECKING:
    from marketpulse.infrastructure.db.models.organization import OrganizationORM


class CategoryDefinitionORM(Base):
    __tablename__ = "category_definitions"
    __table_args__ = (UniqueConstraint("organization_id", "slug", name="uq_category_org_slug"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    slug: Mapped[str] = mapped_column(String(64), nullable=False)
    display_name: Mapped[str] = mapped_column(String(200), nullable=False)
    # Bumped on EVERY schema change (ADR-006); products remember the version they
    # were validated against so history stays interpretable after evolution.
    schema_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    attributes_schema: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    comparison_profile: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    created_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())

    organization: Mapped[OrganizationORM] = relationship("OrganizationORM", passive_deletes=True)
