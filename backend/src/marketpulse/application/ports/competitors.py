"""Ports for competitor intelligence (Phase 7, blueprint 8.6/8.7 + 7.4).

The application layer speaks THESE interfaces only:

- :class:`CompetitorRepository` — lifecycle reads + targeted updates on the
  ``competitors`` rows. Each method writes exactly the columns its name says —
  no generic patch language (same rule as the Phase 6 source repository).
- :class:`CoverageRepository` — the ``competitor_category_coverage`` rows,
  replaced per competitor+category (FR-033/034).
- :class:`DiscoveryRequestRepository` — the ``discovery_requests`` workflow rows.
- :class:`SearchProvider` — the pluggable §8.6 discovery source. The default
  adapter is an UNCONFIGURED provider that answers honestly; the core product
  never requires a paid search API (§8.6: manual entries always work).

Every operation is tenant-scoped by its explicit org id; RLS is the second
layer. Timestamps come from the caller's clock so tests are deterministic.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol


@dataclass(frozen=True, slots=True)
class CompetitorSnapshot:
    """The lifecycle fields of one competitor row (read shape)."""

    id: uuid.UUID
    organization_id: uuid.UUID
    name: str
    canonical_url: str | None
    market: str | None
    notes: str | None
    lifecycle: str  # a CompetitorLifecycle value
    classification: str  # a CompetitorClassification value
    origin: str  # a CompetitorOrigin value
    verification: dict[str, Any] | None
    verified_at: datetime | None
    decided_at: datetime | None
    discovery_request_id: uuid.UUID | None = None
    discovery_evidence: dict[str, Any] | None = None
    unresolved_questions: tuple[str, ...] = ()
    discovered_at: datetime | None = None
    created_at: datetime = datetime.min.replace(tzinfo=None)  # set on every real row
    updated_at: datetime = datetime.min.replace(tzinfo=None)  # set on every real row


@dataclass(frozen=True, slots=True)
class CoverageRow:
    """One per-category coverage fact (replaced atomically per competitor)."""

    id: uuid.UUID
    organization_id: uuid.UUID
    competitor_id: uuid.UUID
    category_slug: str
    status: str  # a CoverageStatus value
    confidence: str | None  # a CoverageConfidence value, or None
    evidence: dict[str, Any] | None
    verified_at: datetime | None


@dataclass(frozen=True, slots=True)
class DiscoveryRequestSnapshot:
    """The workflow fields of one discovery request (read shape)."""

    id: uuid.UUID
    organization_id: uuid.UUID
    entry_path: str  # a DiscoveryEntryPath value
    market: str | None
    business_type: str | None
    category_slugs: tuple[str, ...]
    query: str | None
    status: str  # a DiscoveryRequestStatus value
    provider: str | None
    error_code: str | None
    error_message: str | None
    candidates_found: int
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class CandidateProposal:
    """One search-provider answer (§8.6: evidence, never an approval)."""

    name: str
    url: str | None = None
    market: str | None = None
    category_slug: str | None = None
    evidence: dict[str, Any] = field(default_factory=dict)
    unresolved_questions: tuple[str, ...] = ()


class CompetitorRepository(Protocol):
    """Lifecycle reads + targeted updates on ``competitors`` (tenant-scoped)."""

    def get_snapshot(
        self, competitor_id: uuid.UUID, org_id: uuid.UUID
    ) -> CompetitorSnapshot | None: ...

    def find_by_url(self, org_id: uuid.UUID, canonical_url: str) -> CompetitorSnapshot | None:
        """The dedupe read: one business record per canonical website."""

    def list_for_organization(
        self,
        org_id: uuid.UUID,
        *,
        lifecycle: str | None = None,
        search: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[CompetitorSnapshot]: ...

    def list_for_request(
        self, request_id: uuid.UUID, org_id: uuid.UUID
    ) -> list[CompetitorSnapshot]:
        """The candidates a discovery request produced (the review queue)."""

    def create(
        self,
        *,
        competitor_id: uuid.UUID,
        org_id: uuid.UUID,
        name: str,
        canonical_url: str | None,
        market: str | None,
        notes: str | None,
        lifecycle: str,
        classification: str,
        origin: str,
        verification: dict[str, Any] | None,
        verified_at: datetime | None,
        decided_at: datetime | None,
        discovery_request_id: uuid.UUID | None = None,
        discovery_evidence: dict[str, Any] | None = None,
        unresolved_questions: list[str] | None = None,
        discovered_at: datetime | None = None,
    ) -> None:
        """Insert a fully-formed competitor row (candidates and manual records)."""

    def set_lifecycle(
        self,
        competitor_id: uuid.UUID,
        org_id: uuid.UUID,
        lifecycle: str,
        *,
        decided_at: datetime | None,
    ) -> None: ...

    def record_verification(
        self,
        competitor_id: uuid.UUID,
        org_id: uuid.UUID,
        *,
        verification: dict[str, Any],
        verified_at: datetime,
        lifecycle: str,
    ) -> None: ...

    def update_details(
        self,
        competitor_id: uuid.UUID,
        org_id: uuid.UUID,
        *,
        name: str | None,
        market: str | None,
        notes: str | None,
        classification: str | None,
    ) -> None: ...

    def delete(self, competitor_id: uuid.UUID, org_id: uuid.UUID) -> None: ...

    def monitored_source_id(self, competitor_id: uuid.UUID, org_id: uuid.UUID) -> uuid.UUID | None:
        """The web source observing this competitor (monitoring link), if any."""


class CoverageRepository(Protocol):
    """The per-category coverage facts (FR-033/034)."""

    def list_for_competitor(
        self, org_id: uuid.UUID, competitor_id: uuid.UUID
    ) -> list[CoverageRow]: ...

    def upsert(
        self,
        *,
        row_id: uuid.UUID,
        org_id: uuid.UUID,
        competitor_id: uuid.UUID,
        category_slug: str,
        status: str,
        confidence: str | None,
        evidence: dict[str, Any] | None,
        verified_at: datetime | None,
    ) -> None: ...


class DiscoveryRequestRepository(Protocol):
    """The §8.6 workflow rows."""

    def list_recent(self, org_id: uuid.UUID, *, limit: int = 20) -> list[DiscoveryRequestSnapshot]:
        """v9.5: the org's recent requests, newest first (re-run review)."""

    def get_snapshot(
        self, request_id: uuid.UUID, org_id: uuid.UUID
    ) -> DiscoveryRequestSnapshot | None: ...

    def create(
        self,
        *,
        request_id: uuid.UUID,
        org_id: uuid.UUID,
        entry_path: str,
        market: str | None,
        business_type: str | None,
        category_slugs: Sequence[str],
        query: str | None,
        provider: str | None,
    ) -> None: ...

    def set_status(
        self,
        request_id: uuid.UUID,
        org_id: uuid.UUID,
        status: str,
        *,
        error_code: str | None = None,
        error_message: str | None = None,
        candidates_found: int | None = None,
    ) -> None: ...


class SearchProvider(Protocol):
    """The pluggable §8.6 discovery source: proposals OUT, approvals NEVER.

    Implementations must include their name (recorded on the request for
    provenance) and return plain proposals — candidates stay unmonitored until
    the owner approves (ADR-010).
    """

    name: str

    def search(
        self,
        *,
        market: str | None,
        business_type: str | None,
        category_slugs: Sequence[str],
        query: str | None,
        limit: int,
    ) -> list[CandidateProposal]: ...


class UnconfiguredSearchProvider:
    """The shipped default: search is optional, so its absence is HONEST (§8.6).

    The service translates the raised error into a stable
    ``DISCOVERY_PROVIDER_UNCONFIGURED`` outcome on the request row — the owner
    sees why discovery returned nothing instead of an empty success.
    """

    name = "none"

    def search(
        self,
        *,
        market: str | None,
        business_type: str | None,
        category_slugs: Sequence[str],
        query: str | None,
        limit: int,
    ) -> list[CandidateProposal]:
        from marketpulse.domain.competitors import (
            DISCOVERY_PROVIDER_UNCONFIGURED,
            CompetitorError,
        )

        raise CompetitorError(
            "No search provider is configured. Add competitors manually, or "
            "configure a discovery provider to search automatically.",
            error_code=DISCOVERY_PROVIDER_UNCONFIGURED,
        )
