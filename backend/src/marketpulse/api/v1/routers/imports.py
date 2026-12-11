"""CSV import endpoints (Phase 4, FR-013): upload → preview → commit → history.

All four write paths are OWNER/ADMIN-only (``require_write_role``): imports
change the catalogue. Upload takes RAW bytes (``application/octet-stream``) —
no multipart parser, one less attack surface; size/row/type limits are enforced
in the service (blueprint 8.4). Preview and commit are separate endpoints with
an explicit confirmation between them (FR-013). Commit answers 200 with a
``status`` field: ``"committed"`` for a new batch, ``"duplicate"`` for the
idempotent return of a prior batch (blueprint 8.4) — the client shows the
message, no row changes happened.

Reads (batch history + per-row outcomes) are tenant-scoped like every other
endpoint; rejected rows are inspectable via ``GET /imports/{run_id}``.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Body, Query, status
from pydantic import BaseModel, ConfigDict, Field

from marketpulse.api.deps import (
    ImportServiceDep,
    TenantContextDep,
    WriteRoleDep,
    build_csv_connector,
    require_write_role,
)
from marketpulse.application.services.imports import (
    ImportCommitResult,
    ImportPreviewReport,
    ImportUploadReport,
)
from marketpulse.domain.csv_import import ColumnMapping

router = APIRouter(tags=["imports"])


class ImportUploadResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    evidence_id: uuid.UUID
    source_id: uuid.UUID
    filename: str
    size_bytes: int
    checksum_sha256: str
    columns: list[str]
    delimiter: str
    row_count: int
    sample_rows: list[dict[str, str]]


class ImportPreviewRequest(BaseModel):
    evidence_id: uuid.UUID
    category_slug: str = Field(min_length=1, max_length=64)
    mapping: dict[str, str] = Field(
        min_length=1, description="import field (or attributes.<name>) -> CSV column"
    )


class RejectedRowResponse(BaseModel):
    row_index: int
    reason: str


class ImportRowPreviewResponse(BaseModel):
    row_index: int
    display_name: str
    brand: str
    external_id: str
    price: str | None
    currency: str | None
    availability: str | None


class ImportPreviewResponse(BaseModel):
    evidence_id: uuid.UUID
    category_slug: str
    columns: list[str]
    total_rows: int
    accepted: int
    rejected: list[RejectedRowResponse]
    samples: list[ImportRowPreviewResponse]


class ImportCommitRequest(ImportPreviewRequest):
    force_reimport: bool = False


class ImportCommitResponse(BaseModel):
    status: str  # "committed" | "duplicate"
    run_id: uuid.UUID
    accepted: int
    rejected: list[RejectedRowResponse]
    product_ids: list[uuid.UUID]
    message: str


class CollectionRunResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    source_id: uuid.UUID
    run_type: str
    status: str
    attempt: int
    records_seen: int
    records_accepted: int
    records_rejected: int
    error_classification: str | None
    evidence_id: uuid.UUID | None
    mapping_fingerprint: str | None
    started_at: datetime
    finished_at: datetime | None


class CollectionRunItemResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    run_id: uuid.UUID
    row_index: int
    status: str
    error_code: str | None
    error_reason: str | None
    external_id: str | None
    product_id: uuid.UUID | None


class ImportRunDetailResponse(BaseModel):
    run: CollectionRunResponse
    items: list[CollectionRunItemResponse]


@router.post(
    "/sources/{source_id}/import/upload",
    response_model=ImportUploadResponse,
    status_code=status.HTTP_201_CREATED,
)
def upload_import_file(
    source_id: uuid.UUID,
    ctx: TenantContextDep,
    svc: ImportServiceDep,
    role: WriteRoleDep,
    filename: Annotated[str, Query(min_length=1, max_length=200)],
    content_type: Annotated[str | None, Query()] = None,
    data: Annotated[bytes, Body(media_type="application/octet-stream")] = b"",
) -> ImportUploadResponse:
    """Upload one CSV file for a source: strict limits, checksum, evidence stored."""
    require_write_role(role)
    report = svc.upload(
        ctx, source_id=source_id, filename=filename, content_type=content_type, data=data
    )
    return _upload_response(report)


@router.post("/sources/{source_id}/import/preview", response_model=ImportPreviewResponse)
def preview_import(
    source_id: uuid.UUID,
    ctx: TenantContextDep,
    svc: ImportServiceDep,
    role: WriteRoleDep,
    body: ImportPreviewRequest,
) -> ImportPreviewResponse:
    """Validate the mapping and EVERY row without persisting anything (FR-013)."""
    require_write_role(role)
    report = svc.preview(
        ctx,
        source_id=source_id,
        evidence_id=body.evidence_id,
        category_slug=body.category_slug,
        mapping=ColumnMapping(fields=body.mapping),
        connector=build_csv_connector(body.mapping),
    )
    return _preview_response(report)


@router.post("/sources/{source_id}/import/commit", response_model=ImportCommitResponse)
def commit_import(
    source_id: uuid.UUID,
    ctx: TenantContextDep,
    svc: ImportServiceDep,
    role: WriteRoleDep,
    body: ImportCommitRequest,
) -> ImportCommitResponse:
    """Commit an import (explicit confirmation). Idempotent per file+mapping (8.4)."""
    require_write_role(role)
    result = svc.commit(
        ctx,
        source_id=source_id,
        evidence_id=body.evidence_id,
        category_slug=body.category_slug,
        mapping=ColumnMapping(fields=body.mapping),
        connector=build_csv_connector(body.mapping),
        force_reimport=body.force_reimport,
    )
    return _commit_response(result)


@router.get("/imports", response_model=list[CollectionRunResponse])
def list_import_runs(
    ctx: TenantContextDep,
    svc: ImportServiceDep,
    source_id: uuid.UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[CollectionRunResponse]:
    """Import batch history, newest first, optionally filtered to one source."""
    return [
        CollectionRunResponse.model_validate(run)
        for run in svc.list_runs(ctx, source_id=source_id, limit=limit, offset=offset)
    ]


@router.get("/imports/{run_id}", response_model=ImportRunDetailResponse)
def get_import_run(
    run_id: uuid.UUID,
    ctx: TenantContextDep,
    svc: ImportServiceDep,
    item_status: Annotated[str | None, Query(pattern="^(accepted|rejected)$")] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 500,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ImportRunDetailResponse:
    """One batch with its per-row outcomes — rejected rows are inspectable here."""
    detail = svc.get_run(ctx, run_id, item_status=item_status, item_limit=limit, item_offset=offset)
    return ImportRunDetailResponse(
        run=CollectionRunResponse.model_validate(detail.run),
        items=[CollectionRunItemResponse.model_validate(item) for item in detail.items],
    )


def _upload_response(report: ImportUploadReport) -> ImportUploadResponse:
    return ImportUploadResponse(
        evidence_id=report.evidence_id,
        source_id=report.source_id,
        filename=report.filename,
        size_bytes=report.size_bytes,
        checksum_sha256=report.checksum_sha256,
        columns=list(report.columns),
        delimiter=report.delimiter,
        row_count=report.row_count,
        sample_rows=report.sample_rows,
    )


def _preview_response(report: ImportPreviewReport) -> ImportPreviewResponse:
    return ImportPreviewResponse(
        evidence_id=report.evidence_id,
        category_slug=report.category_slug,
        columns=list(report.columns),
        total_rows=report.total_rows,
        accepted=report.accepted,
        rejected=[
            RejectedRowResponse(row_index=r.row_index, reason=r.reason) for r in report.rejected
        ],
        samples=[
            ImportRowPreviewResponse(
                row_index=s.row_index,
                display_name=s.display_name,
                brand=s.brand,
                external_id=s.external_id,
                price=s.price,
                currency=s.currency,
                availability=s.availability,
            )
            for s in report.samples
        ],
    )


def _commit_response(result: ImportCommitResult) -> ImportCommitResponse:
    return ImportCommitResponse(
        status=result.status,
        run_id=result.run_id,
        accepted=result.accepted,
        rejected=[
            RejectedRowResponse(row_index=r.row_index, reason=r.reason) for r in result.rejected
        ],
        product_ids=result.product_ids,
        message=result.message,
    )
