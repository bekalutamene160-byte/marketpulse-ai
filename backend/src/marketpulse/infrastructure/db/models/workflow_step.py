"""Workflow step ORM model (Phase 5, blueprint 9.1 ``workflow_steps``).

One named stage of a run. Steps give failure inspection its granularity — the
run row shows WHAT failed and the step rows show WHERE (fetch, extraction,
normalization, ... in later phases) — so "failed jobs are inspectable" is a
SELECT, not a log dive (blueprint 9.1). Status transitions mirror the run's:
``pending -> running -> succeeded | failed``; a cancellation between steps
marks not-yet-started steps ``skipped`` and the run ``cancelled``.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import ForeignKey, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from marketpulse.infrastructure.db.base import Base

if TYPE_CHECKING:
    from marketpulse.infrastructure.db.models.workflow_run import WorkflowRunORM


class WorkflowStepORM(Base):
    __tablename__ = "workflow_steps"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    run_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("workflow_runs.id", ondelete="CASCADE"),
        nullable=False,
    )
    step_index: Mapped[int] = mapped_column(Integer, nullable=False)
    step_name: Mapped[str] = mapped_column(String(64), nullable=False)
    # "pending" | "running" | "succeeded" | "failed" | "skipped" | "cancelled"
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    started_at: Mapped[datetime | None] = mapped_column(nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())

    run: Mapped[WorkflowRunORM] = relationship(
        "WorkflowRunORM", back_populates="steps", passive_deletes=True
    )
