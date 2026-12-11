"""CSV import vertical slice: upload → mapping preview → validated commit (Phase 4).

Blueprint 8.4 + FR-013, in one use case:

1. ``upload``: strict limits, safe parse, evidence bytes to the ``EvidenceStorage``
   port (7.8: raw material NEVER sits in relational rows), an ``evidence_items``
   metadata row with checksum, and an audit event.
2. ``preview``: the owner's column mapping is validated against the file header
   and the category schema; then EVERY row is validated through the SAME code
   path the commit uses (:class:`FixtureImportService` in dry-run mode) — the
   preview can never disagree with what the commit will store. Nothing persists.
3. ``commit``: idempotency FIRST (8.4): the same file + mapping + source/category
   was already imported → return the prior batch, create NO new observations,
   unless ``force_reimport`` is explicitly set. Otherwise rows run through the
   fixture import service and a ``collection_run`` + per-row ``items`` record the
   batch report — rejected rows are inspectable by QUERY (the exit gate), and
   prior observations remain because observations are append-only (ADR-005).

The connector seam (blueprint 8.3): the mapping application happens in an
injected ``SourceConnector.normalize`` step, so the CSV path never grows its own
one-off mapping implementation and Phase 6 connectors reuse the same record
shapes. Validation, persistence and audit stay in central services — a connector
cannot bypass them.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from pathlib import PurePosixPath, PureWindowsPath
from typing import Any

from marketpulse.application.ports.catalogue import CategoryRepository, SourceRepository
from marketpulse.application.ports.evidence import EvidenceStorage
from marketpulse.application.ports.imports import CollectionRunRepository, EvidenceRepository
from marketpulse.application.ports.sources import (
    NormalizedRecord,
    RawRecord,
    SourceConnector,
)
from marketpulse.application.services.audit import AuditService
from marketpulse.application.services.catalogue import schema_from_json
from marketpulse.application.services.fixtures import (
    FixtureImportResult,
    FixtureImportService,
    RejectedRow,
)
from marketpulse.core.clock import Clock
from marketpulse.core.errors import AppError, ErrorCode
from marketpulse.core.ids import new_id
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.audit import AuditAction
from marketpulse.domain.catalogue_schema import CategoryAttributeSchema
from marketpulse.domain.csv_import import (
    ColumnMapping,
    CsvImportError,
    ParsedCsv,
    mapping_fingerprint,
    parse_csv,
    validate_mapping,
)
from marketpulse.domain.entities import (
    CategoryDefinition,
    CollectionRun,
    CollectionRunItem,
    EvidenceItem,
    Source,
)

_EVIDENCE_KIND = "csv_upload"
_STATUS_COMPLETED = "completed"
_STATUS_RUNNING = "running"
_ITEM_ACCEPTED = "accepted"
_ITEM_REJECTED = "rejected"
_ERROR_CODE_ROW_VALIDATION = "VALIDATION_ERROR"


@dataclass(frozen=True, slots=True)
class ImportUploadReport:
    """What the owner sees after upload: shape of the file, ready for mapping."""

    evidence_id: uuid.UUID
    source_id: uuid.UUID
    filename: str
    size_bytes: int
    checksum_sha256: str
    columns: tuple[str, ...]
    delimiter: str
    row_count: int
    sample_rows: list[dict[str, str]] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class ImportRowPreview:
    """One normalized row the commit WOULD store (from the dry-run plans)."""

    row_index: int
    display_name: str
    brand: str
    external_id: str
    price: str | None
    currency: str | None
    availability: str | None


@dataclass(frozen=True, slots=True)
class ImportPreviewReport:
    """FR-013's validation report: counts, per-row reasons, normalized samples."""

    evidence_id: uuid.UUID
    category_slug: str
    columns: tuple[str, ...]
    total_rows: int
    accepted: int
    rejected: list[RejectedRow] = field(default_factory=list)
    samples: list[ImportRowPreview] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class ImportCommitResult:
    """The commit outcome: a new batch, or the idempotent return of a prior one."""

    status: str  # "committed" | "duplicate"
    run_id: uuid.UUID
    accepted: int
    rejected: list[RejectedRow] = field(default_factory=list)
    product_ids: list[uuid.UUID] = field(default_factory=list)
    message: str = ""


@dataclass(frozen=True, slots=True)
class ImportRunDetail:
    """A batch plus its per-row outcomes (the "rejected rows are inspectable" read)."""

    run: CollectionRun
    items: list[CollectionRunItem]


class ImportService:
    """Orchestrates the CSV import slice on top of the central import path."""

    def __init__(
        self,
        *,
        evidence: EvidenceRepository,
        runs: CollectionRunRepository,
        storage: EvidenceStorage,
        fixtures: FixtureImportService,
        sources: SourceRepository,
        categories: CategoryRepository,
        audit: AuditService,
        clock: Clock,
        max_upload_bytes: int,
        max_rows: int,
    ) -> None:
        self._evidence = evidence
        self._runs = runs
        self._storage = storage
        self._fixtures = fixtures
        self._sources = sources
        self._categories = categories
        self._audit = audit
        self._clock = clock
        self._max_upload_bytes = max_upload_bytes
        self._max_rows = max_rows

    # --- 1) upload ---------------------------------------------------------
    def upload(
        self,
        ctx: TenantContext,
        *,
        source_id: uuid.UUID,
        filename: str,
        content_type: str | None,
        data: bytes,
    ) -> ImportUploadReport:
        self._require_source(ctx, source_id)
        safe_name = _safe_filename(filename)
        if len(data) > self._max_upload_bytes:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"The file exceeds the {self._max_upload_bytes // (1024 * 1024)} MB upload limit.",
                status_code=413,
                diagnostic=f"upload size {len(data)} > {self._max_upload_bytes}",
            )
        parsed = self._parse(data)

        stored = self._storage.put(
            organization_id=ctx.organization_id,
            kind=_EVIDENCE_KIND,
            filename=safe_name,
            content=data,
        )
        item = EvidenceItem(
            id=new_id(),
            organization_id=ctx.organization_id,
            source_id=source_id,
            kind=_EVIDENCE_KIND,
            original_filename=safe_name,
            content_type=content_type,
            size_bytes=len(data),
            checksum_sha256=stored.checksum_sha256,
            storage_key=stored.storage_key,
            created_by=ctx.user_id,
            created_at=self._clock.utcnow(),
        )
        self._evidence.add(item)
        self._audit.record(
            ctx=ctx,
            action=AuditAction.EVIDENCE_UPLOADED,
            entity_type="evidence_item",
            entity_id=item.id,
            metadata={"source_id": str(source_id), "size_bytes": len(data)},
        )
        return ImportUploadReport(
            evidence_id=item.id,
            source_id=source_id,
            filename=safe_name,
            size_bytes=len(data),
            checksum_sha256=stored.checksum_sha256,
            columns=parsed.header,
            delimiter=parsed.delimiter,
            row_count=parsed.row_count,
            sample_rows=parsed.sample(5),
        )

    # --- 2) preview (dry run: nothing persists) ----------------------------
    def preview(
        self,
        ctx: TenantContext,
        *,
        source_id: uuid.UUID,
        evidence_id: uuid.UUID,
        category_slug: str,
        mapping: ColumnMapping,
        connector: SourceConnector,
    ) -> ImportPreviewReport:
        category = self._require_category(ctx, category_slug)
        evidence = self._require_evidence(ctx, evidence_id, source_id)
        parsed = self._parse(self._storage.read(evidence.storage_key))
        schema = schema_from_json(category)
        self._require_mapping(mapping, parsed, schema)

        records, rejected = self._build_records(
            ctx=ctx, parsed=parsed, mapping=mapping, connector=connector, schema=schema
        )
        result = self._fixtures.import_records(
            ctx=ctx,
            category_slug=category_slug,
            source_id=source_id,
            records=records,
            observed_at=self._clock.utcnow(),
            dry_run=True,
        )
        rejected.extend(result.rejected)
        return ImportPreviewReport(
            evidence_id=evidence_id,
            category_slug=category_slug,
            columns=parsed.header,
            total_rows=parsed.row_count,
            accepted=result.accepted,
            rejected=rejected,
            samples=[
                ImportRowPreview(
                    row_index=plan.row_index,
                    display_name=plan.product.display_name,
                    brand=plan.product.brand,
                    external_id=plan.listing.external_id,
                    price=plan.price_str,
                    currency=plan.currency_str,
                    availability=plan.availability,
                )
                for plan in result.plans[:5]
            ],
        )

    # --- 3) commit (explicit confirmation, FR-013) -------------------------
    def commit(
        self,
        ctx: TenantContext,
        *,
        source_id: uuid.UUID,
        evidence_id: uuid.UUID,
        category_slug: str,
        mapping: ColumnMapping,
        connector: SourceConnector,
        force_reimport: bool = False,
    ) -> ImportCommitResult:
        category = self._require_category(ctx, category_slug)
        evidence = self._require_evidence(ctx, evidence_id, source_id)
        parsed = self._parse(self._storage.read(evidence.storage_key))
        schema = schema_from_json(category)
        self._require_mapping(mapping, parsed, schema)

        fingerprint = mapping_fingerprint(
            category_slug, source_id, mapping, evidence.checksum_sha256
        )
        if not force_reimport:
            existing = self._runs.find_completed(
                ctx.organization_id, source_id=source_id, fingerprint=fingerprint
            )
            if existing is not None:
                # Idempotency (8.4): the same file + mapping was already imported.
                self._audit.record(
                    ctx=ctx,
                    action=AuditAction.IMPORT_DUPLICATE_SKIPPED,
                    entity_type="collection_run",
                    entity_id=existing.id,
                    metadata={"source_id": str(source_id), "fingerprint": fingerprint[:16]},
                )
                return ImportCommitResult(
                    status="duplicate",
                    run_id=existing.id,
                    accepted=existing.records_accepted,
                    message=(
                        "This exact file and mapping were already imported; no new "
                        "observations were created. Pass force_reimport=true to import again."
                    ),
                )

        records, rejected = self._build_records(
            ctx=ctx, parsed=parsed, mapping=mapping, connector=connector, schema=schema
        )
        if not records and not rejected:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "The file has no data rows to import.",
                status_code=422,
            )
        now = self._clock.utcnow()
        run = CollectionRun(
            id=new_id(),
            organization_id=ctx.organization_id,
            source_id=source_id,
            run_type="csv_import",
            status=_STATUS_RUNNING,
            attempt=1,
            records_seen=len(records) + len(rejected),
            records_accepted=0,
            records_rejected=0,
            error_classification=None,
            evidence_id=evidence.id,
            mapping_fingerprint=fingerprint,
            started_at=now,
            finished_at=None,
        )
        self._runs.add(run)
        result = self._fixtures.import_records(
            ctx=ctx,
            category_slug=category_slug,
            source_id=source_id,
            records=records,
            observed_at=now,
        )
        rejected.extend(result.rejected)
        items = self._run_items(ctx, run.id, result, records)
        run = CollectionRun(
            id=run.id,
            organization_id=run.organization_id,
            source_id=run.source_id,
            run_type=run.run_type,
            status=_STATUS_COMPLETED,
            attempt=run.attempt,
            records_seen=run.records_seen,
            records_accepted=result.accepted,
            records_rejected=len(rejected),
            error_classification=None if not rejected else "row_validation",
            evidence_id=run.evidence_id,
            mapping_fingerprint=run.mapping_fingerprint,
            started_at=run.started_at,
            finished_at=self._clock.utcnow(),
        )
        self._runs.update(run)
        self._runs.add_items(items)
        self._audit.record(
            ctx=ctx,
            action=AuditAction.IMPORT_COMPLETED,
            entity_type="collection_run",
            entity_id=run.id,
            metadata={
                "source_id": str(source_id),
                "accepted": result.accepted,
                "rejected": len(rejected),
                "force": force_reimport,
            },
        )
        return ImportCommitResult(
            status="committed",
            run_id=run.id,
            accepted=result.accepted,
            rejected=rejected,
            product_ids=result.product_ids,
            message=f"Imported {result.accepted} row(s); {len(rejected)} rejected.",
        )

    # --- 4) history: batches and their per-row outcomes --------------------
    def list_runs(
        self,
        ctx: TenantContext,
        *,
        source_id: uuid.UUID | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> list[CollectionRun]:
        if source_id is not None:
            self._require_source(ctx, source_id)
        return self._runs.list_for_organization(
            ctx.organization_id, source_id=source_id, limit=limit, offset=offset
        )

    def get_run(
        self,
        ctx: TenantContext,
        run_id: uuid.UUID,
        *,
        item_status: str | None = None,
        item_limit: int = 500,
        item_offset: int = 0,
    ) -> ImportRunDetail:
        run = self._runs.get(run_id, ctx.organization_id)
        if run is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                "The import batch does not exist for this organization.",
                status_code=404,
                diagnostic=f"import run {run_id} not found in org {ctx.organization_id}",
            )
        items = self._runs.list_items(
            run_id, ctx.organization_id, status=item_status, limit=item_limit, offset=item_offset
        )
        return ImportRunDetail(run=run, items=items)

    # --- shared internals ---------------------------------------------------
    def _parse(self, data: bytes) -> ParsedCsv:
        try:
            return parse_csv(data, max_bytes=self._max_upload_bytes, max_rows=self._max_rows)
        except CsvImportError as exc:
            # Map the stable parse reasons onto HTTP semantics once, centrally.
            status_code = 413 if exc.reason in ("too_large", "too_many_rows") else 422
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                exc.message,
                status_code=status_code,
                diagnostic=f"csv parse rejected ({exc.reason})",
            ) from None

    def _build_records(
        self,
        *,
        ctx: TenantContext,
        parsed: ParsedCsv,
        mapping: ColumnMapping,
        connector: SourceConnector,
        schema: CategoryAttributeSchema,
    ) -> tuple[list[dict[str, Any]], list[RejectedRow]]:
        """Rows → RawRecords → connector.normalize → fixture-style record dicts.

        This is the ONLY place mapping application happens, and it goes through
        the connector (8.3): the CSV path and future connectors share shapes.
        A coercion failure rejects its row with a precise reason and continues.
        """
        now = self._clock.utcnow()
        external_column = mapping.fields.get("external_id")
        records: list[dict[str, Any]] = []
        rejected: list[RejectedRow] = []
        for index, row in enumerate(parsed.rows):
            raw_external = (row.get(external_column) or "") if external_column else ""
            raw = RawRecord(external_id=raw_external, payload=row, collected_at=now)
            try:
                normalized = connector.normalize(raw, schema)
            except CsvImportError as exc:
                rejected.append(RejectedRow(row_index=index, reason=exc.message))
                continue
            records.append(_normalized_to_record(normalized))
        return records, rejected

    def _run_items(
        self,
        ctx: TenantContext,
        run_id: uuid.UUID,
        result: FixtureImportResult,
        records: list[dict[str, Any]],
    ) -> list[CollectionRunItem]:
        """Persist per-row outcomes: accepted rows point at their product."""
        items: list[CollectionRunItem] = []
        for row in result.rejected:
            items.append(
                CollectionRunItem(
                    id=new_id(),
                    organization_id=ctx.organization_id,
                    run_id=run_id,
                    row_index=row.row_index,
                    status=_ITEM_REJECTED,
                    error_code=_ERROR_CODE_ROW_VALIDATION,
                    error_reason=row.reason,
                    external_id=None,
                    product_id=None,
                )
            )
        for row_index, product_id in zip(result.accepted_rows, result.product_ids, strict=True):
            external = records[row_index].get("external_id")
            items.append(
                CollectionRunItem(
                    id=new_id(),
                    organization_id=ctx.organization_id,
                    run_id=run_id,
                    row_index=row_index,
                    status=_ITEM_ACCEPTED,
                    error_code=None,
                    error_reason=None,
                    external_id=str(external) if external else None,
                    product_id=product_id,
                )
            )
        return items

    def _require_source(self, ctx: TenantContext, source_id: uuid.UUID) -> Source:
        source = self._sources.get(source_id, ctx.organization_id)
        if source is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                "The source does not exist for this organization.",
                status_code=404,
                diagnostic=f"import: unknown source id {source_id}",
            )
        return source

    def _require_category(self, ctx: TenantContext, category_slug: str) -> CategoryDefinition:
        category = self._categories.get_by_slug(category_slug, ctx.organization_id)
        if category is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                "The category does not exist for this organization.",
                status_code=404,
                diagnostic=f"import: unknown category slug {category_slug!r}",
            )
        return category

    def _require_evidence(
        self, ctx: TenantContext, evidence_id: uuid.UUID, source_id: uuid.UUID
    ) -> EvidenceItem:
        evidence = self._evidence.get(evidence_id, ctx.organization_id)
        if evidence is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                "The uploaded file does not exist for this organization.",
                status_code=404,
                diagnostic=f"import: unknown evidence id {evidence_id}",
            )
        if evidence.source_id != source_id:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "The uploaded file belongs to a different source.",
                status_code=422,
                diagnostic=f"evidence {evidence_id} has source {evidence.source_id}, "
                f"request pinned {source_id}",
            )
        return evidence

    def _require_mapping(
        self,
        mapping: ColumnMapping,
        parsed: ParsedCsv,
        schema: CategoryAttributeSchema,
    ) -> None:
        errors = validate_mapping(mapping, parsed.header, schema.property_names())
        if errors:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "The column mapping is not valid: " + " ".join(errors),
                status_code=422,
                diagnostic="; ".join(errors),
            )


def _normalized_to_record(normalized: NormalizedRecord) -> dict[str, Any]:
    """NormalizedRecord → the plain-dict record the fixture import path consumes."""
    return {
        "display_name": normalized.title,
        "brand": normalized.brand,
        "canonical_model": normalized.model,
        "external_id": normalized.external_id,
        "price": normalized.price,
        "currency": normalized.currency,
        "availability": normalized.availability,
        "attributes": normalized.attributes,
        "source_url": normalized.source_url,
        "listing_title": normalized.title,
    }


def _safe_filename(filename: str) -> str:
    """Strip any path components; require a short, .csv, non-hidden name."""
    name = PurePosixPath(filename or "").name
    name = PureWindowsPath(name).name  # also strip Windows-style separators
    name = name.strip()
    if not name or name.startswith("."):
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "A file name is required.",
            status_code=422,
            diagnostic=f"unusable upload filename {filename!r}",
        )
    if not name.lower().endswith(".csv"):
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Only .csv files are supported in this phase (XLSX comes later).",
            status_code=422,
            diagnostic=f"rejected filename {name!r}",
        )
    if len(name) > 200:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "The file name is too long (max 200 characters).",
            status_code=422,
        )
    return name
