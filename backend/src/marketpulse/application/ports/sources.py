"""The source connector contract (blueprint 8.3) — Phase 3 establishes the interface.

Every future connector (CSV import in Phase 4, website collection in Phase 6) MUST
implement this protocol. The contract separates concerns exactly as the blueprint
requires: connectors produce RAW data plus provenance; they never bypass central
validation, observation persistence, or audit. ``normalize`` receives the category
schema so category knowledge stays configuration-driven (ADR-006) and no connector
hardcodes category rules (execution contract rule 8).

Phase 3 ships the interface, the data types and an in-memory double; the first real
connector arrives with the CSV vertical slice. Defining the seam now keeps Phase 4
from inventing its own one-off contract.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any, Protocol, runtime_checkable

from marketpulse.domain.catalogue_schema import CategoryAttributeSchema


@dataclass(frozen=True, slots=True)
class InspectRequest:
    """What a connector needs to report what it CAN do (FR-011)."""

    source_url: str | None = None
    hints: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class SourceCapabilityReport:
    """Honest capability statement: what can and cannot be imported."""

    source_type: str
    can_list_products: bool
    can_read_prices: bool
    can_read_availability: bool
    supports_pagination: bool
    notes: str = ""


@dataclass(frozen=True, slots=True)
class FetchRequest:
    """One bounded fetch instruction (records are streamed, never all in memory)."""

    source_url: str | None = None
    max_records: int = 1000
    cursor: str | None = None


@dataclass(frozen=True, slots=True)
class RawRecord:
    """One untrusted record exactly as the source provided it, plus provenance."""

    external_id: str
    payload: dict[str, Any]
    source_url: str | None = None
    collected_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class NormalizedRecord:
    """A validated, category-shaped record ready for persistence."""

    external_id: str
    title: str
    brand: str | None
    model: str | None
    price: Decimal | None
    currency: str | None
    availability: str | None
    attributes: dict[str, Any]
    source_url: str | None
    collected_at: datetime


@dataclass(frozen=True, slots=True)
class SourceHealth:
    """Connector self-assessment for the monitoring center (FR-016, Phase 13 UI)."""

    is_healthy: bool
    detail: str = ""


@runtime_checkable
class SourceConnector(Protocol):
    """The seam every connector implements (blueprint 8.3)."""

    def inspect(self, request: InspectRequest) -> SourceCapabilityReport: ...

    async def fetch(self, request: FetchRequest) -> AsyncIterator[RawRecord]: ...

    def normalize(self, record: RawRecord, schema: CategoryAttributeSchema) -> NormalizedRecord: ...

    def health_check(self) -> SourceHealth: ...
