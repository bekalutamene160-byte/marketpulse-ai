"""One bounded website collection attempt (Phase 6, blueprint 8.5 + 9.2).

This is the worker-side engine behind the ``web_collect`` step: it walks the
connector's pages, stores each page as evidence (7.8: raw HTML NEVER lives in
relational rows), normalizes records through the SHARED connector contract,
and persists them through the CENTRAL validated path (``FixtureImportService``
— 8.3: a connector never bypasses central validation/persistence). It records
the ``collection_runs``/``collection_run_items`` batch report and updates the
source's health + schedule in the same pass:

- success: ``last_sync_ok_at`` set, failure streak reset,
  ``next_sync_at = now + cadence`` (no cadence → manual-only, no next due).
- failure: error code/message recorded, streak incremented,
  ``next_sync_at = now + cadence * 2^streak`` (capped) — a broken source is
  backed off, never hammered (9.4) and never silently forgotten.

Failure semantics (18.2): policy violations (:class:`UrlPolicyError`) are
PERMANENT — denied/blocked sources stop safely with a stable code; network
failures (:class:`TransientFetchError`) are TRANSIENT and retried with
backoff by the workflow runtime. Either way the attempt is inspectable: the
run row carries the classification and the source row carries the health.

The batch report is per ATTEMPT (``attempt`` = prior attempts + 1), so a
retried collection keeps its failed attempt's history instead of overwriting
it — provenance is append-only here too.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any
from urllib.parse import urlsplit

from marketpulse.application.ports.catalogue import CategoryRepository
from marketpulse.application.ports.evidence import EvidenceStorage
from marketpulse.application.ports.imports import CollectionRunRepository, EvidenceRepository
from marketpulse.application.ports.sources import FetchRequest
from marketpulse.application.ports.web_collection import (
    SourceSnapshot,
    WebPageSource,
    WebSourceRepository,
)
from marketpulse.application.services.audit import AuditService
from marketpulse.application.services.catalogue import schema_from_json
from marketpulse.application.services.fixtures import (
    FixtureImportService,
    RejectedRow,
)
from marketpulse.core.clock import Clock
from marketpulse.core.errors import AppError
from marketpulse.core.ids import new_id
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.audit import AuditAction
from marketpulse.domain.entities import (
    CategoryDefinition,
    CollectionRun,
    CollectionRunItem,
    EvidenceItem,
)
from marketpulse.domain.web_collection import (
    TransientFetchError,
    UrlPolicyError,
    WebCollectPolicy,
    failure_backoff_seconds,
)
from marketpulse.domain.workflows import PermanentWorkflowError, TransientWorkflowError

_EVIDENCE_KIND = "web_page"
_RUN_TYPE = "web_collection"
_ITEM_ACCEPTED = "accepted"
_ITEM_REJECTED = "rejected"
_ERROR_CODE_ROW_VALIDATION = "VALIDATION_ERROR"
_CAPTURE_METHOD = "web"

# Stable stage codes on top of the policy codes (18.1): which pipeline stage
# failed must be answerable from the run row alone (9.2).
WEB_SOURCE_MISSING = "WEB_SOURCE_MISSING"
WEB_SOURCE_NOT_APPROVED = "WEB_SOURCE_NOT_APPROVED"
WEB_SOURCE_MISSING_URL = "WEB_SOURCE_MISSING_URL"
WEB_CATEGORY_MISSING = "WEB_CATEGORY_MISSING"

#: The URL→filename sanitizer: hostnames/paths reduce to safe filename parts.
_UNSAFE_FILENAME = re.compile(r"[^a-z0-9.-]+")
_MAX_EVIDENCE_FILENAME_CHARS = 180


@dataclass(frozen=True, slots=True)
class WebCollectionResult:
    """The step result: small, JSON, rideable on the workflow step row."""

    run_id: uuid.UUID
    pages_fetched: int
    records_seen: int
    records_accepted: int
    records_rejected: int
    evidence_ids: list[uuid.UUID] = field(default_factory=list)
    product_ids: list[uuid.UUID] = field(default_factory=list)


class WebCollectionService:
    """The collection use case: connector pages → central persistence → health."""

    def __init__(
        self,
        *,
        web_sources: WebSourceRepository,
        categories: CategoryRepository,
        runs: CollectionRunRepository,
        evidence: EvidenceRepository,
        storage: EvidenceStorage,
        fixtures: FixtureImportService,
        audit: AuditService,
        clock: Clock,
        policy: WebCollectPolicy,
        connector: WebPageSource,
        transaction_factory: Callable[[], AbstractContextManager[Any]] | None = None,
    ) -> None:
        self._web_sources = web_sources
        self._categories = categories
        self._runs = runs
        self._evidence = evidence
        self._storage = storage
        self._fixtures = fixtures
        self._audit = audit
        self._clock = clock
        self._policy = policy
        self._connector = connector
        # The worker passes ``session.begin`` so each phase commits on its own
        # (no pooled connection held across network I/O); API/tests run inside
        # the caller's transaction (nullcontext).
        self._tx = transaction_factory or nullcontext

    def collect(
        self, ctx: TenantContext, *, source_id: uuid.UUID, category_slug: str
    ) -> WebCollectionResult:
        """One collection attempt; raises Permanent/Transient workflow errors."""
        snapshot = self._web_sources.get_snapshot(source_id, ctx.organization_id)
        if snapshot is None:
            raise PermanentWorkflowError(
                "The web source does not exist for this organization.",
                error_code=WEB_SOURCE_MISSING,
            )
        if snapshot.status != "approved":
            raise PermanentWorkflowError(
                f"The source is {snapshot.status}; only approved sources collect.",
                error_code=WEB_SOURCE_NOT_APPROVED,
            )
        if not snapshot.source_url:
            raise PermanentWorkflowError(
                "The source has no catalogue URL.",
                error_code=WEB_SOURCE_MISSING_URL,
            )
        category = self._categories.get_by_slug(category_slug, ctx.organization_id)
        if category is None:
            raise PermanentWorkflowError(
                f"The category {category_slug!r} does not exist for this organization.",
                error_code=WEB_CATEGORY_MISSING,
            )

        with self._tx():
            now = self._clock.utcnow()
            attempt = (
                self._runs.count_for_source(
                    ctx.organization_id, source_id=source_id, run_type=_RUN_TYPE
                )
                + 1
            )
            run = CollectionRun(
                id=new_id(),
                organization_id=ctx.organization_id,
                source_id=source_id,
                run_type=_RUN_TYPE,
                status="running",
                attempt=attempt,
                records_seen=0,
                records_accepted=0,
                records_rejected=0,
                error_classification=None,
                evidence_id=None,
                mapping_fingerprint=None,  # schedule idempotency lives on the workflow
                started_at=now,
                finished_at=None,
            )
            self._runs.add(run)

        try:
            result = self._crawl_and_persist(
                ctx, run=run, snapshot=snapshot, category=category, observed_at=now
            )
        except UrlPolicyError as exc:
            self._finish_failure(
                ctx,
                run,
                classification="policy_denied",
                error_code=exc.error_code,
                message=exc.message,
            )
            raise PermanentWorkflowError(exc.message, error_code=exc.error_code) from None
        except TransientFetchError as exc:
            self._finish_failure(
                ctx,
                run,
                classification="web_fetch",
                error_code=exc.error_code,
                message=exc.message,
            )
            raise TransientWorkflowError(exc.message, error_code=exc.error_code) from None
        except AppError as exc:
            # Central-path validation failures are permanent input problems.
            classification = "collection_error" if exc.status_code >= 500 else "row_validation"
            code = "WEB_COLLECTION_FAILED"
            self._finish_failure(
                ctx,
                run,
                classification=classification,
                error_code=code,
                message=exc.message,
            )
            if exc.status_code < 500:
                raise PermanentWorkflowError(exc.message, error_code=code) from None
            raise TransientWorkflowError(exc.message, error_code=code) from exc
        except Exception as exc:
            # Extract/normalize/persist failures of unknown shape: transient by
            # default (18.2); the run row says WHERE it hurt.
            message = f"{exc.__class__.__name__}: {exc}"
            self._finish_failure(
                ctx,
                run,
                classification="collection_error",
                error_code="WEB_COLLECTION_FAILED",
                message=message,
            )
            raise TransientWorkflowError(message, error_code="WEB_COLLECTION_FAILED") from exc

        # Success: health columns, streak reset, next due time (9.4).
        with self._tx():
            at = self._clock.utcnow()
            cadence = snapshot.sync_cadence_seconds
            next_sync = None if cadence is None else at + timedelta(seconds=cadence)
            self._web_sources.record_sync_outcome(
                source_id,
                ctx.organization_id,
                ok=True,
                at=at,
                error_code=None,
                error_message=None,
                failure_streak=0,
                next_sync_at=next_sync,
            )
            self._audit.record(
                ctx=ctx,
                action=AuditAction.WEB_COLLECTION_COMPLETED,
                entity_type="collection_run",
                entity_id=run.id,
                metadata={
                    "source_id": str(source_id),
                    "pages": result.pages_fetched,
                    "accepted": result.records_accepted,
                    "rejected": result.records_rejected,
                },
            )
        return result

    # --- the crawl/persist walk ---------------------------------------------

    def _crawl_and_persist(
        self,
        ctx: TenantContext,
        *,
        run: CollectionRun,
        snapshot: SourceSnapshot,
        category: CategoryDefinition,
        observed_at: object,
    ) -> WebCollectionResult:
        """Iterate connector pages: evidence per page, records per product.

        Records dedupe by external_id WITHIN the run (a product listed on both
        the index and a detail page is one record per run); repeats across
        RUNS are history (append-only observations, ADR-005). A page-fetch
        error stops the walk — pages already collected stay persisted and the
        failure is recorded (partial success is reported, never hidden).
        """
        schema = schema_from_json(category)
        request = FetchRequest(
            source_url=snapshot.source_url,
            max_records=self._policy.max_pages * 20,
        )
        records: list[dict[str, Any]] = []
        rejected: list[RejectedRow] = []
        evidence_ids: list[uuid.UUID] = []
        seen_external: set[str] = set()
        pages_fetched = 0

        for index, fetched in enumerate(self._connector.iter_pages(request)):
            pages_fetched += 1
            evidence_ids.append(
                self._store_page_evidence(ctx, source_id=run.source_id, page=fetched, index=index)
            )
            for product in fetched.page.products:
                raw = self._connector.raw_record(product)
                try:
                    normalized = self._connector.normalize(raw, schema)
                except Exception as exc:  # a bad record is a REJECTED row, not a crash
                    rejected.append(
                        RejectedRow(row_index=len(records) + len(rejected), reason=str(exc))
                    )
                    continue
                if normalized.external_id in seen_external:
                    continue
                seen_external.add(normalized.external_id)
                records.append(_normalized_to_record(normalized))

        with self._tx():
            result = self._fixtures.import_records(
                ctx=ctx,
                category_slug=category.slug,
                source_id=run.source_id,
                records=records,
                observed_at=observed_at,  # type: ignore[arg-type]
                capture_method=_CAPTURE_METHOD,
            )
            rejected.extend(result.rejected)

            items = self._run_items(
                ctx, run_id=run.id, records=records, result=result, rejected=rejected
            )
            finished = self._clock.utcnow()
            self._runs.update(
                CollectionRun(
                    id=run.id,
                    organization_id=run.organization_id,
                    source_id=run.source_id,
                    run_type=run.run_type,
                    status="completed",
                    attempt=run.attempt,
                    records_seen=len(records) + len(rejected),
                    records_accepted=result.accepted,
                    records_rejected=len(rejected),
                    error_classification="row_validation" if rejected else None,
                    evidence_id=evidence_ids[0] if evidence_ids else None,
                    mapping_fingerprint=None,
                    started_at=run.started_at,
                    finished_at=finished,
                )
            )
            self._runs.add_items(items)
        return WebCollectionResult(
            run_id=run.id,
            pages_fetched=pages_fetched,
            records_seen=len(records) + len(rejected),
            records_accepted=result.accepted,
            records_rejected=len(rejected),
            evidence_ids=evidence_ids,
            product_ids=result.product_ids,
        )

    def _store_page_evidence(
        self, ctx: TenantContext, *, source_id: uuid.UUID, page: Any, index: int
    ) -> uuid.UUID:
        """One fetched page's HTML into evidence storage + its metadata row."""
        outcome = page.outcome
        filename = _evidence_filename(outcome.final_url, index)
        stored = self._storage.put(
            organization_id=ctx.organization_id,
            kind=_EVIDENCE_KIND,
            filename=filename,
            content=outcome.body,
        )
        item = EvidenceItem(
            id=new_id(),
            organization_id=ctx.organization_id,
            source_id=source_id,
            kind=_EVIDENCE_KIND,
            original_filename=filename,
            content_type=outcome.content_type or None,
            size_bytes=len(outcome.body),
            checksum_sha256=stored.checksum_sha256,
            storage_key=stored.storage_key,
            created_by=ctx.user_id,
            created_at=self._clock.utcnow(),
        )
        self._evidence.add(item)
        return item.id

    def _run_items(
        self,
        ctx: TenantContext,
        *,
        run_id: uuid.UUID,
        records: list[dict[str, Any]],
        result: Any,
        rejected: list[RejectedRow],
    ) -> list[CollectionRunItem]:
        """Per-record outcomes: rejected rows keep their reason; accepted point
        at their product (same shape as the CSV batch report)."""
        items: list[CollectionRunItem] = []
        for row in rejected:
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

    def _finish_failure(
        self,
        ctx: TenantContext,
        run: CollectionRun,
        *,
        classification: str,
        error_code: str,
        message: str,
    ) -> None:
        """Record the failed attempt + source health (with 9.4 backoff), then
        re-raise classification to the workflow runtime."""
        with self._tx():
            snapshot = self._web_sources.get_snapshot(run.source_id, ctx.organization_id)
            at = self._clock.utcnow()
            streak = (snapshot.sync_failure_streak if snapshot else 0) + 1
            cadence = snapshot.sync_cadence_seconds if snapshot else None
            if cadence is not None:
                next_sync = at + timedelta(seconds=failure_backoff_seconds(float(cadence), streak))
            else:
                next_sync = None  # manual-only source: no sweep will fire anyway
            self._runs.update(
                CollectionRun(
                    id=run.id,
                    organization_id=run.organization_id,
                    source_id=run.source_id,
                    run_type=run.run_type,
                    status="failed",
                    attempt=run.attempt,
                    records_seen=run.records_seen,
                    records_accepted=run.records_accepted,
                    records_rejected=run.records_rejected,
                    error_classification=classification,
                    evidence_id=run.evidence_id,
                    mapping_fingerprint=None,
                    started_at=run.started_at,
                    finished_at=at,
                )
            )
            self._web_sources.record_sync_outcome(
                run.source_id,
                ctx.organization_id,
                ok=False,
                at=at,
                error_code=error_code,
                error_message=message,
                failure_streak=streak,
                next_sync_at=next_sync,
            )
            self._audit.record(
                ctx=ctx,
                action=AuditAction.WEB_COLLECTION_FAILED,
                entity_type="collection_run",
                entity_id=run.id,
                metadata={"source_id": str(run.source_id), "error": error_code},
            )


def _normalized_to_record(normalized: Any) -> dict[str, Any]:
    """NormalizedRecord → the plain-dict record the central path consumes."""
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


def _evidence_filename(url: str, index: int) -> str:
    """A safe, traceable filename: host + sanitized path + page ordinal."""
    parts = urlsplit(url)
    host = (parts.hostname or "site").lower()
    path = _UNSAFE_FILENAME.sub("-", (parts.path or "").strip("/").lower())
    stem = f"{host}-{path}" if path else host
    stem = stem[:_MAX_EVIDENCE_FILENAME_CHARS].strip("-")
    return f"{stem or 'page'}-p{index + 1}.html"
