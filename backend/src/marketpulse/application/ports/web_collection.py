"""Ports for the website connector (Phase 6, blueprint 8.2/8.3/8.5 + 7.3).

The application layer speaks THESE interfaces only:

- :class:`WebFetcher` — one bounded page fetch (the concrete adapter is the
  SSRF-checked ``PublicHttpFetcher``; tests inject fakes; a later Playwright
  fallback would implement this same port).
- :class:`WebSourceRepository` — lifecycle state on the ``sources`` row
  (status transitions, capability snapshot, schedule + health fields). Each
  method writes exactly the columns its name says — no generic patch language.
  The Phase 3 :class:`SourceRepository` stays untouched: provenance reads it.
- :class:`SourceCapabilityRepository` — the ``source_capabilities`` rows
  (the CURRENT verified state per ability, 7.4), replaced atomically per
  inspection.

Every operation is tenant-scoped by its explicit org id; RLS is the second
layer. Timestamps come from the caller's clock so tests are deterministic.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from marketpulse.application.ports.sources import (
    FetchRequest,
    InspectRequest,
    NormalizedRecord,
    RawRecord,
)
from marketpulse.domain.catalogue_schema import CategoryAttributeSchema
from marketpulse.domain.web_collection import (
    ExtractedPage,
    ExtractedProduct,
    FetchOutcome,
    WebCollectPolicy,
)


class WebFetcher(Protocol):
    """One bounded, policy-enforced page GET."""

    def fetch(self, url: str) -> FetchOutcome: ...


@dataclass(frozen=True, slots=True)
class SourceSnapshot:
    """The web-lifecycle fields of one source row (read shape)."""

    id: uuid.UUID
    organization_id: uuid.UUID
    name: str
    source_type: str
    is_customer_owned: bool
    status: str
    source_url: str | None
    capability_report: dict[str, Any] | None
    last_inspected_at: datetime | None
    last_sync_at: datetime | None
    last_sync_ok_at: datetime | None
    last_sync_error_code: str | None
    last_sync_error_message: str | None
    sync_failure_streak: int
    sync_cadence_seconds: int | None
    next_sync_at: datetime | None
    sync_category_slug: str | None
    created_at: datetime
    updated_at: datetime
    competitor_id: uuid.UUID | None = None


@dataclass(frozen=True, slots=True)
class SourceCapabilityRow:
    """One verified-ability row (the current projection of a capability)."""

    source_id: uuid.UUID
    capability: str  # a WebCapability value
    status: str  # a CapabilityStatus value
    detail: str
    verified_at: datetime


class WebSourceRepository(Protocol):
    """Lifecycle reads + targeted updates on ``sources`` (tenant-scoped)."""

    def get_snapshot(self, source_id: uuid.UUID, org_id: uuid.UUID) -> SourceSnapshot | None: ...

    def find_by_org_and_url(self, org_id: uuid.UUID, source_url: str) -> SourceSnapshot | None:
        """The existing source with this exact store URL in this org, or None.

        Backs the friendly duplicate-connect 409: the unique index
        (``uq_sources_org_url``) is the hard guarantee, this read is the
        human-facing pre-check that turns it into a useful error message.
        """
        ...

    def register_web(
        self,
        source: SourceSnapshot,
        *,
        cadence_seconds: int | None,
        next_sync_at: datetime | None,
    ) -> None:
        """Insert a web source row from a fully-formed snapshot (status pending)."""

    def register_api(
        self,
        source: SourceSnapshot,
        *,
        next_sync_at: datetime | None,
    ) -> None:
        """Insert an authorized-API source row (Phase 14; webhook-driven)."""

    def set_status(self, source_id: uuid.UUID, org_id: uuid.UUID, status: str) -> None: ...

    def delete_source(self, source_id: uuid.UUID, org_id: uuid.UUID) -> bool:
        """Remove the source row entirely (disconnect; FR-015)."""

    def record_inspection(
        self,
        source_id: uuid.UUID,
        org_id: uuid.UUID,
        *,
        report: dict[str, Any],
        status: str,
        inspected_at: datetime,
    ) -> None:
        """Persist the capability-report snapshot + inspection time + status."""

    def set_schedule(
        self,
        source_id: uuid.UUID,
        org_id: uuid.UUID,
        *,
        cadence_seconds: int | None,
        next_sync_at: datetime | None,
        category_slug: str | None,
    ) -> None:
        """The approved cadence, the next due time, and the category binding.

        The category is REQUIRED at approval (records validate against it) and
        travels with the source so ``sync-now`` and the dispatcher sweep read
        the same binding instead of guessing."""

    def record_sync_outcome(
        self,
        source_id: uuid.UUID,
        org_id: uuid.UUID,
        *,
        ok: bool,
        at: datetime,
        error_code: str | None,
        error_message: str | None,
        failure_streak: int,
        next_sync_at: datetime | None,
    ) -> None:
        """One collection attempt's health columns, all in one targeted write."""

    def list_due(self, org_id: uuid.UUID, *, now: datetime, limit: int) -> list[SourceSnapshot]:
        """Approved sources whose next_sync_at is due (tenant-scoped)."""

    def list_organizations_with_due(self, *, now: datetime, limit: int) -> list[uuid.UUID]:
        """Cross-tenant id-only discovery for the dispatcher sweep (0006 policy)."""


@dataclass(frozen=True, slots=True)
class FetchedPage:
    """One fetched page plus what extraction found on it (evidence + records).

    Both halves ride together so the collection service can store the page as
    evidence (7.8) and its records from the SAME walk — records and evidence
    are never separable for a web source.
    """

    outcome: FetchOutcome
    page: ExtractedPage


class WebInspector(Protocol):
    """Bounded inspection: the honest capability report (8.2 step 6)."""

    def inspect_detailed(self, request: InspectRequest) -> dict[str, Any]: ...


class WebPageSource(Protocol):
    """The collection walk plus the shared raw/normalized record contract.

    The concrete adapter is the infrastructure ``WebsiteConnector`` (it
    satisfies this structurally); tests inject fakes. The application layer
    sees ONLY this interface — never the adapter module.
    """

    def iter_pages(self, request: FetchRequest) -> Iterator[FetchedPage]: ...

    def raw_record(self, product: ExtractedProduct) -> RawRecord: ...

    def normalize(self, record: RawRecord, schema: CategoryAttributeSchema) -> NormalizedRecord: ...


class SourceCapabilityRepository(Protocol):
    """The per-ability verified state for one source (replace-on-inspect)."""

    def replace_for_source(
        self, org_id: uuid.UUID, source_id: uuid.UUID, rows: list[SourceCapabilityRow]
    ) -> None: ...

    def list_for_source(
        self, org_id: uuid.UUID, source_id: uuid.UUID
    ) -> list[SourceCapabilityRow]: ...


def policy_from_budgets(
    *,
    max_pages: int,
    inspect_max_pages: int,
    max_page_bytes: int,
    timeout_seconds: float,
    per_domain_interval_seconds: float,
    max_redirects: int,
    user_agent: str,
) -> tuple[WebCollectPolicy, WebCollectPolicy]:
    """The (collection, inspection) policy pair from Settings-bounded budgets."""
    collection = WebCollectPolicy(
        max_pages=max_pages,
        max_bytes_per_page=max_page_bytes,
        timeout_seconds=timeout_seconds,
        max_redirects=max_redirects,
        per_domain_interval_seconds=per_domain_interval_seconds,
        user_agent=user_agent,
    )
    inspection = WebCollectPolicy(
        max_pages=inspect_max_pages,
        max_bytes_per_page=max_page_bytes,
        timeout_seconds=timeout_seconds,
        max_redirects=max_redirects,
        per_domain_interval_seconds=per_domain_interval_seconds,
        user_agent=user_agent,
    )
    return collection, inspection
