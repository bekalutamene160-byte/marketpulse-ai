"""Ports for product matching (Phase 8, blueprint 10.1 + 7.4).

The application layer speaks THESE interfaces only:

- :class:`MatchRepository` — lifecycle reads + targeted writes on the
  ``product_matches`` rows. Proposal replacement is EXPLICIT (clear pending →
  insert) so re-proposing a listing can never silently overwrite a human
  decision: confirmed rows are only ever changed by confirm/reject.
- :class:`MatchCandidateReader` — the facts both sides of a comparison need:
  the competitor listing's bundle, and the CUSTOMER catalogue candidates for a
  category (products with at least one listing via a customer-owned source —
  competitor records never compete with each other).

Every operation is tenant-scoped by its explicit org id; RLS is the second
layer. Timestamps come from the caller's clock so tests are deterministic.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any, Protocol


@dataclass(frozen=True, slots=True)
class MatchSnapshot:
    """One ``product_matches`` row (read shape)."""

    id: uuid.UUID
    organization_id: uuid.UUID
    listing_id: uuid.UUID
    product_id: uuid.UUID
    match_type: str  # exact|probable|ambiguous
    status: str  # confirmed|pending|rejected
    score: Decimal
    method: str  # identifier|identity|rules
    matched_fields: tuple[str, ...]
    conflicts: tuple[str, ...]
    detail: dict[str, Any]
    category_slug: str
    schema_version: int
    proposed_at: datetime
    reviewer_id: uuid.UUID | None
    reviewed_at: datetime | None
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class CompetitorListingFacts:
    """The competitor side of a comparison (the engine's left input)."""

    listing_id: uuid.UUID
    competitor_product_id: uuid.UUID  # the auto-created product behind the listing
    category_slug: str
    brand: str
    canonical_model: str | None
    sku: str | None
    gtin: str | None
    attributes: dict[str, Any] = field(default_factory=dict)
    title: str | None = None
    source_is_customer_owned: bool = False


@dataclass(frozen=True, slots=True)
class CustomerCandidate:
    """One customer catalogue candidate (the engine's right input)."""

    product_id: uuid.UUID
    category_slug: str
    brand: str
    canonical_model: str | None
    sku: str | None
    gtin: str | None
    attributes: dict[str, Any] = field(default_factory=dict)
    title: str | None = None


class MatchRepository(Protocol):
    """Lifecycle reads + targeted writes on ``product_matches`` (tenant-scoped)."""

    def get_snapshot(self, match_id: uuid.UUID, org_id: uuid.UUID) -> MatchSnapshot | None: ...

    def find_pair(
        self, org_id: uuid.UUID, listing_id: uuid.UUID, product_id: uuid.UUID
    ) -> MatchSnapshot | None:
        """The dedupe read: one row per (listing, product) pair."""

    def list_for_organization(
        self,
        org_id: uuid.UUID,
        *,
        status: str | None = None,
        product_id: uuid.UUID | None = None,
        listing_id: uuid.UUID | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[MatchSnapshot]: ...

    def create(self, snapshot: MatchSnapshot) -> None:
        """Insert a fully-formed proposal row (exact/probable/ambiguous)."""

    def clear_pending(self, listing_id: uuid.UUID, org_id: uuid.UUID) -> None:
        """Delete this listing's PENDING rows only — confirmed ones are history."""

    def set_status(
        self,
        match_id: uuid.UUID,
        org_id: uuid.UUID,
        *,
        status: str,
        reviewer_id: uuid.UUID | None,
        reviewed_at: datetime,
    ) -> None:
        """The human decision: confirmed/rejected + reviewer + time."""


class MatchCandidateReader(Protocol):
    """The comparison inputs (competitor facts + customer candidates)."""

    def competitor_listing(
        self, listing_id: uuid.UUID, org_id: uuid.UUID
    ) -> CompetitorListingFacts | None: ...

    def customer_candidates(self, org_id: uuid.UUID, category_slug: str) -> list[CustomerCandidate]:
        """Products with ≥1 listing via a customer-owned source, in the category."""

    def listings_for_source(self, source_id: uuid.UUID, org_id: uuid.UUID) -> Sequence[uuid.UUID]:
        """The listing ids a collection run proposed for (bounded by the caller)."""

    def product_ids_for_listings(
        self, org_id: uuid.UUID, listing_ids: Sequence[uuid.UUID]
    ) -> dict[uuid.UUID, uuid.UUID]:
        """listing → the (competitor) product its observations live under."""

    def describe_listings(
        self, org_id: uuid.UUID, listing_ids: Sequence[uuid.UUID]
    ) -> dict[uuid.UUID, str]:
        """listing id → display title (the review queue's context)."""

    def describe_products(
        self, org_id: uuid.UUID, product_ids: Sequence[uuid.UUID]
    ) -> dict[uuid.UUID, str]:
        """product id → display name (the review queue's context)."""
