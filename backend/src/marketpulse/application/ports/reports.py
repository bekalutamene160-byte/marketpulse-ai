"""Ports for reports (Phase 13, blueprint FR-085 + §20 Phase 13).

The application layer speaks THESE interfaces only:

- :class:`ReportInputsProvider` — the NARROW read seam over the other domains'
  verified data (catalogue counts, source health, competitor records, price
  comparables, opportunity candidates). The composer never reaches into Phase
  3/6/7/8/11 internals; the provider is the composition point. Its four gather
  methods each return the input dataclass the matching domain composer
  consumes. Bucket safety for prices (Phase 8's currency/variant rule) is the
  provider's contract: only like-for-like prices are gathered.
- :class:`ReportRepository` — draft persistence (save / get / list / delete /
  idempotency lookup). Deletes are the §11.3 "reversible internal write"
  story: the owner removes a draft; nothing else is touched.

Every operation is tenant-scoped by its explicit org id; RLS is the second
layer. Timestamps come from the caller's clock so tests are deterministic.
"""

from __future__ import annotations

import uuid
from typing import Protocol

from marketpulse.domain.reports import (
    CompetitorInputs,
    OpportunityInputs,
    PriceInputs,
    ReportSnapshot,
    SnapshotInputs,
)


class ReportInputsProvider(Protocol):
    """Gathers the real rows one report kind is composed from."""

    def gather_snapshot(self, org_id: uuid.UUID) -> SnapshotInputs: ...

    def gather_prices(self, org_id: uuid.UUID, *, category_slug: str | None) -> PriceInputs: ...

    def gather_competitors(self, org_id: uuid.UUID) -> CompetitorInputs: ...

    def gather_opportunities(self, org_id: uuid.UUID) -> OpportunityInputs: ...


class ReportRepository(Protocol):
    """Draft persistence; every read and write is org-scoped."""

    def save(self, snapshot: ReportSnapshot) -> bool:
        """Insert the draft; returns True when created (idempotent caller)."""

    def get(self, report_id: uuid.UUID, org_id: uuid.UUID) -> ReportSnapshot | None: ...

    def find_by_idempotency_key(self, org_id: uuid.UUID, key: str) -> ReportSnapshot | None: ...

    def list(
        self,
        org_id: uuid.UUID,
        *,
        kind: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[ReportSnapshot]:
        """Newest-first (§7.5: index on (org, created_at DESC))."""

    def delete(self, report_id: uuid.UUID, org_id: uuid.UUID) -> bool:
        """Remove the draft row; False when absent or foreign."""


__all__ = ["ReportInputsProvider", "ReportRepository"]
