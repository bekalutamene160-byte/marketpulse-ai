"""The first real ``SourceConnector`` (blueprint 8.3): a CSV file upload.

The contract stays honest:

- ``normalize`` applies the owner's column mapping and per-schema value coercion
  to raw rows. It NEVER persists — validation, observation persistence and audit
  stay in the central services (ImportService + FixtureImportService), exactly
  as 8.3 requires of every connector.
- ``inspect`` reports capabilities TRUTHFULLY (FR-011): prices can be read only
  when a price column is mapped, pagination is always False because a file has
  no pages.
- ``health_check`` describes a push-based source: data changes when a new file
  is uploaded, never on a schedule (8.4).
- ``fetch`` streams the parsed rows it was constructed with. For a file upload
  this is the Phase 5 seam ("the customer makes the file available to a
  configured secure polling mechanism"); without rows it says so instead of
  pretending.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime

from marketpulse.application.ports.sources import (
    FetchRequest,
    InspectRequest,
    NormalizedRecord,
    RawRecord,
    SourceCapabilityReport,
    SourceConnector,
    SourceHealth,
)
from marketpulse.domain.catalogue_schema import CategoryAttributeSchema
from marketpulse.domain.csv_import import ColumnMapping, apply_mapping
from marketpulse.domain.normalization import normalize_currency, parse_price


class CsvConnector:
    """Adapter: CSV rows + the owner's column mapping → the shared contract."""

    def __init__(self, mapping: ColumnMapping, rows: list[dict[str, str]] | None = None) -> None:
        self._mapping = mapping
        self._rows = rows

    def inspect(self, request: InspectRequest) -> SourceCapabilityReport:
        return SourceCapabilityReport(
            source_type="csv",
            can_list_products=True,
            can_read_prices="price" in self._mapping.fields,
            can_read_availability="availability" in self._mapping.fields,
            supports_pagination=False,  # a file has no pages
            notes="Push-based: updates arrive when a new file is uploaded (8.4).",
        )

    async def fetch(self, request: FetchRequest) -> AsyncIterator[RawRecord]:
        """Return the raw-record stream for the stored rows (Phase 5 seam).

        The port's shape (blueprint 8.3) is a coroutine yielding an iterator, so
        callers ``await fetch(...)`` once and iterate the result. With no rows
        attached (a pure file-upload connector) it says so instead of pretending.
        """
        if self._rows is None:
            raise NotImplementedError(
                "fetch() needs parsed rows attached; a file upload has no remote to pull from."
            )
        return self._stream(request.max_records)

    def _stream(self, max_records: int) -> AsyncIterator[RawRecord]:
        async def _gen() -> AsyncIterator[RawRecord]:
            for index, row in enumerate(self._rows[:max_records] if self._rows else []):
                yield RawRecord(external_id=f"row-{index}", payload=row)

        return _gen()

    def normalize(self, record: RawRecord, schema: CategoryAttributeSchema) -> NormalizedRecord:
        """Map one raw row into a normalized record per the category schema.

        ``CsvImportError`` propagates: the import service catches it per row and
        rejects that row with the precise reason (row-level errors, FR-013).
        """
        values = apply_mapping(self._mapping, record.payload, schema)
        price_raw = values.get("price")
        currency_raw = values.get("currency")
        return NormalizedRecord(
            external_id=str(values.get("external_id") or record.external_id),
            title=str(values.get("display_name") or ""),
            brand=values.get("brand"),
            model=values.get("canonical_model"),
            price=parse_price(price_raw) if price_raw is not None else None,
            currency=normalize_currency(currency_raw) if currency_raw else None,
            availability=values.get("availability"),
            attributes=values.get("attributes", {}),
            source_url=values.get("source_url"),
            collected_at=record.collected_at or datetime.now(UTC),
        )

    def health_check(self) -> SourceHealth:
        return SourceHealth(
            is_healthy=True,
            detail="CSV source: healthy; data changes when a new file is uploaded.",
        )


# Structural conformance to the port: an instance must BE a SourceConnector
# (runtime_checkable) and type-check as one — enforced here, not just in tests.
_implementation_check: SourceConnector = CsvConnector(ColumnMapping(fields={}))  # noqa: F841
