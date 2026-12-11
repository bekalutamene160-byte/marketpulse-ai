"""Reports API (Phase 13, blueprint §14's Reports routes + FR-085).

- ``POST /reports`` — generate a draft (member+; the report is a reversible
  internal write, §11.3). An optional ``Idempotency-Key`` header makes a
  retried create return the SAME report (§14.2; a partial unique index makes
  that a database guarantee).
- ``GET /reports`` / ``GET /reports/{id}`` — the stored snapshots (member+).
- ``GET /reports/{id}/export?format=markdown|csv`` — the deterministic export
  of the STORED snapshot (the exit gate's "export a report"; FR-085's PDF is
  deliberately later — the honest v1 formats are dependency-free).
- ``DELETE /reports/{id}`` — owner/admin only (the undo of §11.3's reversible
  write); observations and history are never touched.

Stable error codes live in ``diagnostic``; the envelope message carries the
human cause (the Phase 0 rule). Every state change is audited by the service.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Header, Query, Response
from pydantic import BaseModel, ConfigDict, Field

from marketpulse.api.deps import (
    ReportServiceDep,
    TenantContextDep,
    WriteRoleDep,
    require_write_role,
)
from marketpulse.domain.reports import ReportSnapshot

router = APIRouter(prefix="/reports", tags=["reports"])


class ReportSectionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    title: str
    rows: list[dict[str, Any]]
    notes: str | None = None


class ReportCitationResponse(BaseModel):
    entity_type: str
    entity_id: str
    label: str
    url: str | None = None
    observed_at: str | None = None


class ReportResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    kind: str
    title: str
    status: str
    params: dict[str, Any]
    sections: list[ReportSectionResponse]
    citations: list[ReportCitationResponse]
    limitations: str
    report_version: int
    generated_at: datetime
    generation_ms: int | None
    created: bool = False


class ReportCreateRequest(BaseModel):
    kind: str = Field(min_length=1, max_length=40)
    title: str = Field(min_length=1, max_length=200)
    params: dict[str, Any] = Field(default_factory=dict)


@router.post("", response_model=ReportResponse, status_code=201)
def create_report(
    body: ReportCreateRequest,
    ctx: TenantContextDep,
    svc: ReportServiceDep,
    role: WriteRoleDep,
    response: Response,
    idempotency_key: str | None = Header(default=None, max_length=120),
) -> ReportResponse:
    """§14's POST /reports — compose and persist one evidence-backed draft.

    The optional ``Idempotency-Key`` header (§14.2) makes a retried create
    return the SAME report: 200 with the stored row, never a second 201.
    Creating is a tenant write (FR-003, server-enforced): owner/admin only —
    the same gate the analyst ask flow uses.
    """
    require_write_role(role)
    snapshot, created = svc.generate(
        ctx,
        kind=body.kind,
        title=body.title,
        params=body.params,
        idempotency_key=idempotency_key,
    )
    if not created:
        response.status_code = 200
    return _report(snapshot, created=created)


@router.get("", response_model=list[ReportResponse])
def list_reports(
    ctx: TenantContextDep,
    svc: ReportServiceDep,
    kind: str | None = Query(default=None, max_length=40),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> list[ReportResponse]:
    """Newest-first drafts for the caller's organization."""
    return [_report(row) for row in svc.list(ctx, kind=kind, limit=limit, offset=offset)]


@router.get("/{report_id}", response_model=ReportResponse)
def get_report(
    report_id: uuid.UUID, ctx: TenantContextDep, svc: ReportServiceDep
) -> ReportResponse:
    """One stored snapshot with its sections and citations."""
    return _report(svc.get(ctx, report_id))


@router.get("/{report_id}/export")
def export_report(
    report_id: uuid.UUID,
    ctx: TenantContextDep,
    svc: ReportServiceDep,
    export_format: str = Query(default="markdown", alias="format", max_length=10),
) -> Response:
    """The exit gate's export: a deterministic render of the stored snapshot."""
    filename, content = svc.export(ctx, report_id, fmt=export_format)
    media_type = (
        "text/markdown; charset=utf-8" if export_format == "markdown" else "text/csv; charset=utf-8"
    )
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.delete("/{report_id}", status_code=204)
def delete_report(
    report_id: uuid.UUID,
    ctx: TenantContextDep,
    svc: ReportServiceDep,
    role: WriteRoleDep,
) -> Response:
    """§11.3's reversibility: an owner/admin removes a draft (audited)."""
    require_write_role(role)
    svc.delete(ctx, report_id)
    return Response(status_code=204)


def _report(snapshot: ReportSnapshot, *, created: bool = False) -> ReportResponse:
    sections = [
        ReportSectionResponse(
            title=section.title,
            rows=[dict(row) for row in section.rows],
            notes=section.notes,
        )
        for section in snapshot.sections
    ]
    return ReportResponse(
        id=snapshot.id,
        kind=snapshot.kind,
        title=snapshot.title,
        status=snapshot.status,
        params=dict(snapshot.params),
        sections=sections,
        citations=[
            ReportCitationResponse(
                entity_type=str(item.get("entity_type")),
                entity_id=str(item.get("entity_id")),
                label=str(item.get("label") or ""),
                observed_at=item.get("observed_at"),
            )
            for item in snapshot.citations
        ],
        limitations=snapshot.limitations,
        report_version=snapshot.report_version,
        generated_at=snapshot.generated_at,
        generation_ms=snapshot.generation_ms,
        created=created,
    )
