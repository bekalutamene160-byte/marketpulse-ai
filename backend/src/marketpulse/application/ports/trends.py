"""Ports for global trends and customer voice (Phase 10, blueprint §10.3/10.4).

The application layer speaks THESE interfaces only:

- :class:`TrendRepository` — trend signal persistence with EXPLICIT
  insert-or-skip on the natural dedupe key (org+topic+geography+period+source).
- :class:`FeedbackItemRepository` — sanitized evidence persistence with the
  same explicit duplicate handling (org+source+external_ref).
- :class:`FeedbackThemeRepository` — the DERIVED theme rows with
  replace-scope semantics: regeneration deletes the scope's themes and inserts
  the new set in ONE transaction, so a re-extraction can never duplicate
  (FR-052) and readers never see a half-replaced scope.

Every operation is tenant-scoped by its explicit org id; RLS is the second
layer. Timestamps come from the caller's clock so tests are deterministic.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Protocol

from marketpulse.domain.feedback import FeedbackItemSnapshot, FeedbackThemeSnapshot
from marketpulse.domain.trends import TrendSnapshot


@dataclass(frozen=True, slots=True)
class IngestOutcome:
    """The honest ingestion result: counts, never inflated by duplicates."""

    created: int
    duplicates: int
    rejected: int


class TrendRepository(Protocol):
    """Trend signal persistence; idempotency via the natural unique index."""

    def find_by_key(
        self,
        org_id: uuid.UUID,
        *,
        topic: str,
        geography: str,
        period_start: date,
        period_end: date,
        source_name: str,
    ) -> TrendSnapshot | None: ...

    def create(self, snapshot: TrendSnapshot) -> bool:
        """Insert; return False when the natural key already exists."""

    def list(
        self,
        org_id: uuid.UUID,
        *,
        topic: str | None = None,
        geography: str | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> list[TrendSnapshot]:
        """Newest-first (§7.5: index on (org, created_at DESC))."""

    def get(self, signal_id: uuid.UUID, org_id: uuid.UUID) -> TrendSnapshot | None: ...

    def delete(self, signal_id: uuid.UUID, org_id: uuid.UUID) -> bool:
        """Remove one trend signal; False when it does not exist for the org."""


class FeedbackItemRepository(Protocol):
    """Sanitized evidence persistence; dedupe via (org, source, external_ref)."""

    def find_by_ref(
        self, org_id: uuid.UUID, source_name: str, external_ref: str
    ) -> FeedbackItemSnapshot | None: ...

    def create(self, snapshot: FeedbackItemSnapshot) -> bool: ...

    def list(
        self,
        org_id: uuid.UUID,
        *,
        product_id: uuid.UUID | None = None,
        category_slug: str | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> list[FeedbackItemSnapshot]: ...

    def list_for_scope(
        self,
        org_id: uuid.UUID,
        *,
        product_id: uuid.UUID | None,
        category_slug: str | None,
    ) -> Sequence[FeedbackItemSnapshot]:
        """The extraction input: every item of one scope (bounded by the caller)."""

    def delete(self, item_id: uuid.UUID, org_id: uuid.UUID) -> bool:
        """Remove one feedback item; False when it does not exist for the org."""


class FeedbackThemeRepository(Protocol):
    """The DERIVED themes; regeneration replaces a scope atomically (FR-052)."""

    def list(
        self,
        org_id: uuid.UUID,
        *,
        product_id: uuid.UUID | None = None,
        category_slug: str | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> list[FeedbackThemeSnapshot]: ...

    def replace_scope(
        self,
        org_id: uuid.UUID,
        *,
        scope_key: str,
        product_id: uuid.UUID | None,
        category_slug: str | None,
        themes: Sequence[FeedbackThemeSnapshot],
    ) -> int:
        """Delete the scope's themes, insert the new set; return the count.

        ONE transaction (the caller's): readers never see a half-replaced
        scope, and the UNIQUE (org, scope, theme, stance) index backstops the
        delete+insert against any duplicate within the set.
        """

    def get(self, theme_id: uuid.UUID, org_id: uuid.UUID) -> FeedbackThemeSnapshot | None: ...
