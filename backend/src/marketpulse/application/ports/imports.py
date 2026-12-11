"""Ports: import-batch repository contracts (Phase 4, blueprint 5.4).

Same discipline as the catalogue ports: pure domain entities in and out, the
tenant id explicit on every call, no hidden globals. Row-level security
(migration 0004) is the defense in depth that keeps a repository bug from
becoming a cross-tenant leak.
"""

from __future__ import annotations

import uuid
from typing import Protocol

from marketpulse.domain.entities import CollectionRun, CollectionRunItem, EvidenceItem


class EvidenceRepository(Protocol):
    """Metadata rows for stored raw artifacts (blueprint 7.8)."""

    def add(self, item: EvidenceItem) -> None: ...
    def get(self, evidence_id: uuid.UUID, org_id: uuid.UUID) -> EvidenceItem | None: ...


class CollectionRunRepository(Protocol):
    """Import/collection batch history with per-row outcomes (blueprint 7.4)."""

    def add(self, run: CollectionRun) -> None: ...
    def update(self, run: CollectionRun) -> None: ...
    def add_items(self, items: list[CollectionRunItem]) -> None: ...
    def get(self, run_id: uuid.UUID, org_id: uuid.UUID) -> CollectionRun | None: ...
    def list_for_organization(
        self,
        org_id: uuid.UUID,
        *,
        source_id: uuid.UUID | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> list[CollectionRun]: ...

    def count_for_source(self, org_id: uuid.UUID, *, source_id: uuid.UUID, run_type: str) -> int:
        """Attempts so far for one source and run type (per-attempt history)."""

    def list_items(
        self,
        run_id: uuid.UUID,
        org_id: uuid.UUID,
        *,
        status: str | None = None,
        limit: int = 500,
        offset: int = 0,
    ) -> list[CollectionRunItem]: ...
    def find_completed(
        self, org_id: uuid.UUID, *, source_id: uuid.UUID, fingerprint: str
    ) -> CollectionRun | None:
        """The idempotency lookup: a finished run with this exact fingerprint."""
        ...
