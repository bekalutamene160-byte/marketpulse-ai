"""Scheduler lease ORM model (Phase 5, blueprint 9.1 leases).

A GLOBAL table — deliberately NOT tenant-scoped and WITHOUT row-level security,
like ``auth_sessions``: a lease coordinates INFRASTRUCTURE processes (exactly
one outbox dispatcher acting across worker processes), it is not tenant data.
The atomic acquire is an upsert that only succeeds when the existing lease is
expired or held by the same owner; ``lease_until`` is compared against the
DATABASE clock (now()) so API and worker machines never disagree about time.
The dispatcher renews its lease every pass, which doubles as the worker
heartbeat surfaced by GET /api/v1/admin/worker-health.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, String, func
from sqlalchemy.orm import Mapped, mapped_column

from marketpulse.infrastructure.db.base import Base


class SchedulerLeaseORM(Base):
    __tablename__ = "scheduler_leases"

    # "outbox_dispatcher" now; later phases add the collection scheduler, etc.
    name: Mapped[str] = mapped_column(String(64), primary_key=True)
    lease_until: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    owner: Mapped[str] = mapped_column(String(128), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())
