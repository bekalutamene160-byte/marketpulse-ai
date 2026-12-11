"""Workflow run ORM model (Phase 5, blueprint 9.1 ``workflow_runs``).

The durable unit of background work. PostgreSQL is canonical (ADR-0003): the
broker message carries only ``run_id`` + ``organization_id`` and every delivery
re-reads this row, which is what makes duplicate deliveries harmless (the claim
below is a conditional UPDATE, so a second worker claims nothing) and a worker
crash recoverable (a run whose ``lease_until`` expired is claimable again).

``status`` transitions (closed set, service/worker-validated):

    queued -> running -> succeeded
                       -> failed   (permanent error, or retries exhausted)
    queued  -> cancelled          (owner cancellation)
    running -> cancelled          (cooperative: checked between steps)

``idempotency_key`` is unique per organization when present (partial unique
index, migration 0005) — blueprint 14.2 requires an ``Idempotency-Key`` for
client-triggered operations that create workflows.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import ForeignKey, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from marketpulse.infrastructure.db.base import Base

if TYPE_CHECKING:
    from marketpulse.infrastructure.db.models.organization import OrganizationORM
    from marketpulse.infrastructure.db.models.workflow_step import WorkflowStepORM


class WorkflowRunORM(Base):
    __tablename__ = "workflow_runs"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    # "system.ping" / "system.fail" / "system.fail_transient" now; Phase 6 adds
    # the first real collection kinds (blueprint 9.2 pipeline).
    run_kind: Mapped[str] = mapped_column(String(64), nullable=False)
    # "queued" | "running" | "succeeded" | "failed" | "cancelled"
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The worker heartbeat (blueprint 9.1): set on claim, renewed between steps.
    lease_owner: Mapped[str | None] = mapped_column(String(128), nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(nullable=True)
    queued_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(nullable=True)

    organization: Mapped[OrganizationORM] = relationship("OrganizationORM", passive_deletes=True)
    steps: Mapped[list[WorkflowStepORM]] = relationship(
        "WorkflowStepORM",
        back_populates="run",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="WorkflowStepORM.step_index",
    )
