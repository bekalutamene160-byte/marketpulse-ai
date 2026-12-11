"""The report use cases (Phase 13, blueprint FR-085 + §20 Phase 13).

``ReportService`` orchestrates one decision per report, audited:

- **generate** (§14's POST /reports and §11.3's ``create_report_draft`` tool —
  both paths run through THIS method so the tool can never bypass validation,
  composition, or audit): validate the kind/params/title against the domain's
  closed vocabulary, honor the optional idempotency key (a retried POST returns
  the SAME report — a partial unique index makes that a database guarantee),
  GATHER the real rows through the provider, COMPOSE deterministically via the
  domain composer, and persist the draft with its limitations text,
  ``report_version``, generation time, and duration.
- **read** (list / get): tenant-scoped reads; the sections and citations come
  straight from the stored snapshot.
- **export** (§14's GET /reports/{id}/export): a deterministic render of the
  stored snapshot — Markdown (human-readable tables) or CSV (lossless long
  format). The render happens from the STORED row, so an export is always
  exactly what was generated.
- **delete**: the §11.3 reversibility story — an owner/admin removes a draft;
  observations, products, and history are untouched.

No I/O beyond the ports; the clock and audit writer are injected.
"""

from __future__ import annotations

import uuid

from marketpulse.application.ports.reports import (
    ReportInputsProvider,
    ReportRepository,
)
from marketpulse.application.services.audit import AuditService
from marketpulse.core.clock import Clock
from marketpulse.core.errors import AppError, ErrorCode
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.audit import AuditAction
from marketpulse.domain.reports import (
    EXPORT_FORMATS,
    REPORT_STATUS_DRAFT,
    REPORT_VERSION,
    CompetitorInputs,
    OpportunityInputs,
    PriceInputs,
    ReportKind,
    ReportSnapshot,
    SnapshotInputs,
    compose_report,
    export_filename,
    limitations_for,
    render_csv,
    render_markdown,
    validate_idempotency_key,
    validate_params,
    validate_title,
)

_LIST_LIMIT_MAX = 200


class ReportService:
    """Generate, read, export, and delete evidence-backed report drafts."""

    def __init__(
        self,
        *,
        reports: ReportRepository,
        inputs: ReportInputsProvider,
        audit: AuditService,
        clock: Clock,
    ) -> None:
        self._reports = reports
        self._inputs = inputs
        self._audit = audit
        self._clock = clock

    # --- generate (the deterministic composition run) ---------------------------

    def generate(
        self,
        ctx: TenantContext,
        *,
        kind: str,
        title: str,
        params: dict[str, object] | None = None,
        idempotency_key: str | None = None,
    ) -> tuple[ReportSnapshot, bool]:
        """Compose and persist one draft; returns (snapshot, created).

        With an idempotency key, a repeated call returns the SAME stored report
        (``created=False``) instead of a second draft — the retry is a no-op,
        exactly like Phase 9's dedupe keys.
        """
        clean_params = dict(params or {})
        problems = (
            validate_params(kind, clean_params)
            + validate_title(title)
            + validate_idempotency_key(idempotency_key)
        )
        if problems:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "; ".join(problems),
                status_code=422,
                diagnostic="REPORT_REQUEST_INVALID",
            )
        if idempotency_key is not None:
            existing = self._reports.find_by_idempotency_key(
                ctx.organization_id, idempotency_key.strip()
            )
            if existing is not None:
                return existing, False

        started = self._clock.utcnow()
        inputs = self._gather_inputs(ctx.organization_id, kind, clean_params)
        sections, citations = compose_report(kind, inputs)
        finished = self._clock.utcnow()
        generation_ms = max(0, int((finished - started).total_seconds() * 1000))
        now = finished
        snapshot = ReportSnapshot(
            id=uuid.uuid4(),
            organization_id=ctx.organization_id,
            created_by=ctx.user_id,
            kind=kind,
            title=title.strip(),
            status=REPORT_STATUS_DRAFT,
            params=clean_params,
            sections=sections,
            citations=citations,
            limitations=limitations_for(kind),
            report_version=REPORT_VERSION,
            generated_at=now,
            generation_ms=generation_ms,
            idempotency_key=idempotency_key.strip() if idempotency_key else None,
            created_at=now,
        )
        self._reports.save(snapshot)
        row_count = sum(len(section.rows) for section in sections)
        self._audit.record(
            ctx=ctx,
            action=AuditAction.REPORT_GENERATED,
            entity_type="reports",
            entity_id=snapshot.id,
            metadata={
                "kind": kind,
                "sections": len(sections),
                "rows": row_count,
                "report_version": REPORT_VERSION,
            },
        )
        return snapshot, True

    def _gather_inputs(
        self, org_id: uuid.UUID, kind: str, params: dict[str, object]
    ) -> SnapshotInputs | PriceInputs | CompetitorInputs | OpportunityInputs:
        """The narrow provider call for the requested kind (kind -> inputs)."""
        if kind == ReportKind.MARKET_SNAPSHOT.value:
            return self._inputs.gather_snapshot(org_id)
        if kind == ReportKind.PRICE_POSITION.value:
            slug = params.get("category_slug")
            selected = str(slug).strip() if isinstance(slug, str) and slug.strip() else None
            return self._inputs.gather_prices(org_id, category_slug=selected)
        if kind == ReportKind.COMPETITOR_OVERVIEW.value:
            return self._inputs.gather_competitors(org_id)
        if kind == ReportKind.OPPORTUNITY_REVIEW.value:
            return self._inputs.gather_opportunities(org_id)
        raise AppError(  # pragma: no cover - validate_params rejects this first
            ErrorCode.VALIDATION_ERROR,
            f"Unknown report kind {kind!r}.",
            status_code=422,
            diagnostic="REPORT_REQUEST_INVALID",
        )

    # --- reads -------------------------------------------------------------------

    def list(
        self,
        ctx: TenantContext,
        *,
        kind: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[ReportSnapshot]:
        if kind is not None and kind not in ReportKind:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Unknown report kind {kind!r}.",
                status_code=422,
                diagnostic="REPORT_KIND_INVALID",
            )
        if limit < 1 or limit > _LIST_LIMIT_MAX or offset < 0:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "limit must be 1..200 and offset must be >= 0.",
                status_code=422,
                diagnostic="REPORT_PAGINATION_INVALID",
            )
        return self._reports.list(ctx.organization_id, kind=kind, limit=limit, offset=offset)

    def get(self, ctx: TenantContext, report_id: uuid.UUID) -> ReportSnapshot:
        snapshot = self._reports.get(report_id, ctx.organization_id)
        if snapshot is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                "The report does not exist for this organization.",
                status_code=404,
                diagnostic=f"REPORT_NOT_FOUND: {report_id}",
            )
        return snapshot

    # --- export (FR-085; deterministic renders of the STORED row) -----------------

    def export(self, ctx: TenantContext, report_id: uuid.UUID, *, fmt: str) -> tuple[str, str]:
        """Returns (filename, content); content type is the router's decision."""
        if fmt not in EXPORT_FORMATS:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Unknown export format {fmt!r}; allowed: {', '.join(EXPORT_FORMATS)}.",
                status_code=422,
                diagnostic="REPORT_EXPORT_FORMAT_INVALID",
            )
        snapshot = self.get(ctx, report_id)
        content = render_markdown(snapshot) if fmt == "markdown" else render_csv(snapshot)
        return export_filename(snapshot, fmt), content

    # --- delete (§11.3's reversible internal write) --------------------------------

    def delete(self, ctx: TenantContext, report_id: uuid.UUID) -> None:
        deleted = self._reports.delete(report_id, ctx.organization_id)
        if not deleted:
            raise AppError(
                ErrorCode.NOT_FOUND,
                "The report does not exist for this organization.",
                status_code=404,
                diagnostic=f"REPORT_NOT_FOUND: {report_id}",
            )
        self._audit.record(
            ctx=ctx,
            action=AuditAction.REPORT_DELETED,
            entity_type="reports",
            entity_id=report_id,
        )
