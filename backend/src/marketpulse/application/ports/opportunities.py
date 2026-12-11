"""Ports for the opportunity engine (Phase 11, blueprint §10.5 + §14).

The application layer speaks THESE interfaces only:

- :class:`OpportunityInputsProvider` — the NARROW read seam over the other
  domains' verified data (own product counts, negative/positive themes, trend
  signals). The engine never reaches into Phase 3/8/10 internals; the
  provider is the composition point. Its contract: gather the RECENT evidence
  for one category and report when the newest of it was collected (freshness
  is computed by the domain).
- :class:`OpportunityRepository` — candidate persistence with UPSERT that
  PRESERVES the owner's review state (status + notes survive regeneration)
  and explicit evidence-link replacement per candidate (same transaction).
- :class:`OpportunitySettingsRepository` — the FR-061 configuration row
  (weights + fit categories), created-on-first-read with the domain defaults.

Every operation is tenant-scoped by its explicit org id; RLS is the second
layer. Timestamps come from the caller's clock so tests are deterministic.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from marketpulse.domain.opportunities import (
    CategoryInputs,
    EvidenceSnapshot,
    OpportunitySnapshot,
)


@dataclass(frozen=True, slots=True)
class OpportunitySettingsSnapshot:
    """One ``opportunity_settings`` row (read shape)."""

    organization_id: uuid.UUID
    weights: dict[str, float]
    fit_categories: list[dict[str, object]]  # [{slug, display_name, fit}]
    location: str | None
    customer_segment: str | None
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class RefreshOutcome:
    """The honest refresh result: what the engine did, in counts."""

    generated: int
    updated: int
    preserved: int  # protected statuses kept (their score may still refresh)
    skipped_rejected: int


class OpportunityInputsProvider(Protocol):
    """Gathers the REAL evidence for one fit category (the composition seam)."""

    def gather(self, org_id: uuid.UUID, category_slug: str) -> CategoryInputs:
        """Product count + recent themes + matching trends for the category."""
        ...


class OpportunityRepository(Protocol):
    """Candidate persistence; review state survives regeneration."""

    def find_by_category(
        self, org_id: uuid.UUID, category_slug: str
    ) -> OpportunitySnapshot | None: ...

    def upsert(
        self,
        snapshot: OpportunitySnapshot,
        evidence: Sequence[dict[str, object]],
        *,
        preserve_status: bool,
    ) -> bool:
        """Insert-or-update the candidate and REPLACE its evidence links.

        With ``preserve_status`` the existing row's status/notes/created_at
        are kept (updated_at advances); without it the row is created fresh.
        Returns True when a row was created, False when updated.
        """

    def list(
        self,
        org_id: uuid.UUID,
        *,
        status: str | None = None,
        category_slug: str | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> list[OpportunitySnapshot]:
        """Newest-first (§7.5: index on (org, created_at DESC))."""

    def get(self, opportunity_id: uuid.UUID, org_id: uuid.UUID) -> OpportunitySnapshot | None: ...

    def evidence_for(
        self, org_id: uuid.UUID, opportunity_id: uuid.UUID
    ) -> Sequence[EvidenceSnapshot]: ...

    def set_status(
        self,
        opportunity_id: uuid.UUID,
        org_id: uuid.UUID,
        *,
        status: str,
        owner_notes: str | None,
        at: datetime,
    ) -> bool:
        """The owner's review decision; False when the candidate is absent."""


class OpportunitySettingsRepository(Protocol):
    """The FR-061 configuration row, one per organization."""

    def get(self, org_id: uuid.UUID) -> OpportunitySettingsSnapshot | None: ...

    def upsert(
        self,
        org_id: uuid.UUID,
        *,
        weights: dict[str, float],
        fit_categories: list[dict[str, object]],
        location: str | None,
        customer_segment: str | None,
        at: datetime,
    ) -> OpportunitySettingsSnapshot: ...
