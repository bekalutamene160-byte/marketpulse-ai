"""Authorized-API collection + reconciliation (Phase 14, §8.8/§9.2).

``api_reconcile`` — ONE webhook-named product, re-fetched through the
authorized API (the webhook payload is NEVER the canonical state, §15.6) and
landed through the CENTRAL import path, so products/listings/observations/
projection behave exactly like every other source and the previous price is
retained by the append-only design (FR-044).

``api_sync`` — the initial import / manual full-catalogue fetch: bounded
pages (10 × 100 products), evidence per page, central import, health.

Every attempt records a ``collection_runs`` row (Monitoring visibility),
source health (9.4), and an audit action; failures are classified permanent
vs transient exactly like the website connector (18.2).
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass
from typing import Any

from marketpulse.application.ports.web_collection import SourceSnapshot, WebSourceRepository
from marketpulse.application.ports.webhooks import ApiCredentialCrypto, WooCommerceClient
from marketpulse.application.services.audit import AuditService
from marketpulse.application.services.fixtures import FixtureImportService
from marketpulse.core.clock import Clock
from marketpulse.core.crypto import CredentialCryptoError
from marketpulse.core.ids import new_id
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.audit import AuditAction
from marketpulse.domain.entities import CollectionRun, CollectionRunItem, EvidenceItem
from marketpulse.domain.webhooks import (
    API_CATEGORY_MISSING,
    API_CREDENTIALS_DECRYPT_FAILED,
    API_PRODUCT_NOT_FOUND,
    API_SOURCE_MISSING,
    API_SOURCE_MISSING_URL,
    API_SOURCE_NOT_APPROVED,
    ApiFetchTransientError,
    ApiSourceError,
    product_to_record,
)
from marketpulse.domain.workflows import PermanentWorkflowError, TransientWorkflowError

_RUN_TYPE_RECONCILE = "api_reconciliation"
_RUN_TYPE_SYNC = "api_sync"
_CAPTURE_METHOD = "api"
_EVIDENCE_KIND = "api_response"
_ITEM_ACCEPTED = "accepted"
_ITEM_REJECTED = "rejected"
_ROW_VALIDATION_CODE = "API_ROW_VALIDATION"

#: bounded v1 catalogue walk: 10 pages × up to 100 products
_MAX_SYNC_PAGES = 10
_SYNC_PER_PAGE = 100
_MAX_RECORDS_PER_RUN = 1000


@dataclass(frozen=True, slots=True)
class ApiCollectionResult:
    run_id: uuid.UUID
    records_seen: int
    records_accepted: int
    records_rejected: int
    evidence_ids: list[uuid.UUID]
    product_ids: list[uuid.UUID]
    is_demo_data: bool
    #: the records' currency (store meta_data); the alert evaluation needs one
    #: bucket and refuses to guess when the store did not say
    currency: str | None = None


class ApiReconciliationService:
    """Fetch-verify-persist for authorized-API sources.

    ``encrypted_payload_for`` returns the connection's ciphertext (the
    composition root wires it to the credentials repository); decryption
    happens HERE so the worker step and the API share one path.
    """

    def __init__(
        self,
        *,
        web_sources: WebSourceRepository,
        categories: Any,  # noqa: ANN401 - CategoryRepository (Phase 3 port)
        runs: Any,  # noqa: ANN401 - CollectionRunRepository
        evidence: Any,  # noqa: ANN401 - EvidenceRepository
        storage: Any,  # noqa: ANN401 - EvidenceStorage
        fixtures: FixtureImportService,
        audit: AuditService,
        clock: Clock,
        client: WooCommerceClient,
        crypto: ApiCredentialCrypto,
        encrypted_payload_for: Callable[[TenantContext, uuid.UUID], str | None],
        transaction_factory: Callable[[], Any] | None = None,
    ) -> None:
        self._web_sources = web_sources
        self._categories = categories
        self._runs = runs
        self._evidence = evidence
        self._storage = storage
        self._fixtures = fixtures
        self._audit = audit
        self._clock = clock
        self._client = client
        self._crypto = crypto
        self._encrypted_payload_for = encrypted_payload_for
        self._tx = transaction_factory or nullcontext

    # --- the §8.8 chain: verified webhook → idempotent event → THIS ----------

    def reconcile(
        self, ctx: TenantContext, *, source_id: uuid.UUID, product_ref: str
    ) -> ApiCollectionResult:
        """One product: fetch through the authorized API, persist centrally."""
        snapshot = self._require_api_source(ctx, source_id)
        category_slug = self._require_category_binding(ctx, snapshot)
        consumer_key, consumer_secret = self._decrypted_credentials(ctx, source_id)

        with self._tx():
            run = self._open_run(ctx, source_id, run_type=_RUN_TYPE_RECONCILE)
        try:
            outcome, product = self._client.get_product(
                base_url=snapshot.source_url or "",
                consumer_key=consumer_key,
                consumer_secret=consumer_secret,
                product_id=product_ref,
            )
        except ApiSourceError as exc:
            self._finish_failure(
                ctx,
                run,
                snapshot,
                classification="api_source",
                error_code=exc.error_code,
                message=exc.message,
            )
            code = (
                API_PRODUCT_NOT_FOUND if exc.error_code == API_PRODUCT_NOT_FOUND else exc.error_code
            )
            raise PermanentWorkflowError(exc.message, error_code=code) from None
        except ApiFetchTransientError as exc:
            self._finish_failure(
                ctx,
                run,
                snapshot,
                classification="api_fetch",
                error_code=exc.error_code,
                message=exc.message,
            )
            raise TransientWorkflowError(exc.message, error_code=exc.error_code) from None

        record = product_to_record(product)
        filename = f"api_response_{_safe_ref(product_ref)}_{_stamp(self._clock.utcnow())}.json"
        return self._persist(
            ctx,
            run=run,
            category_slug=category_slug,
            records=[record],
            evidence_pairs=[(filename, outcome)],
            observed_at=self._clock.utcnow(),
        )

    # --- the initial import / manual full-catalogue sync ----------------------

    def sync_catalogue(
        self, ctx: TenantContext, *, source_id: uuid.UUID, category_slug: str | None = None
    ) -> ApiCollectionResult:
        """Bounded full-catalogue fetch through the authorized API."""
        snapshot = self._require_api_source(ctx, source_id)
        if category_slug is None:
            category_slug = self._require_category_binding(ctx, snapshot)
        consumer_key, consumer_secret = self._decrypted_credentials(ctx, source_id)

        with self._tx():
            run = self._open_run(ctx, source_id, run_type=_RUN_TYPE_SYNC)
        records: list[dict[str, Any]] = []
        evidence_pairs: list[tuple[str, Any]] = []
        try:
            for page in range(1, _MAX_SYNC_PAGES + 1):
                outcome, products = self._client.list_products(
                    base_url=snapshot.source_url or "",
                    consumer_key=consumer_key,
                    consumer_secret=consumer_secret,
                    page=page,
                    per_page=_SYNC_PER_PAGE,
                )
                evidence_pairs.append(
                    (f"api_catalogue_page_{page}_{_stamp(self._clock.utcnow())}.json", outcome)
                )
                if not products:
                    break
                for product in products:
                    records.append(product_to_record(product))
                    if len(records) >= _MAX_RECORDS_PER_RUN:
                        break
                if len(records) >= _MAX_RECORDS_PER_RUN:
                    break
        except ApiSourceError as exc:
            self._finish_failure(
                ctx,
                run,
                snapshot,
                classification="api_source",
                error_code=exc.error_code,
                message=exc.message,
            )
            raise PermanentWorkflowError(exc.message, error_code=exc.error_code) from None
        except ApiFetchTransientError as exc:
            self._finish_failure(
                ctx,
                run,
                snapshot,
                classification="api_fetch",
                error_code=exc.error_code,
                message=exc.message,
            )
            raise TransientWorkflowError(exc.message, error_code=exc.error_code) from None

        return self._persist(
            ctx,
            run=run,
            category_slug=category_slug,
            records=records,
            evidence_pairs=evidence_pairs,
            observed_at=self._clock.utcnow(),
        )

    # --- shared persistence (central path; mirror of the web collector) -------

    def _persist(
        self,
        ctx: TenantContext,
        *,
        run: CollectionRun,
        category_slug: str,
        records: list[dict[str, Any]],
        evidence_pairs: list[tuple[str, Any]],
        observed_at: Any,
    ) -> ApiCollectionResult:
        evidence_ids: list[uuid.UUID] = []
        for filename, outcome in evidence_pairs:
            evidence_ids.append(
                self._store_evidence(
                    ctx, source_id=run.source_id, filename=filename, outcome=outcome
                )
            )
        demo = any(bool(record.get("is_demo_data")) for record in records)
        currency = next(
            (str(record["currency"]) for record in records if record.get("currency")), None
        )
        with self._tx():
            result = self._fixtures.import_records(
                ctx=ctx,
                category_slug=category_slug,
                source_id=run.source_id,
                records=records,
                observed_at=observed_at,
                capture_method=_CAPTURE_METHOD,
            )
            items = self._run_items(ctx, run_id=run.id, records=records, result=result)
            finished = self._clock.utcnow()
            self._runs.update(
                CollectionRun(
                    id=run.id,
                    organization_id=run.organization_id,
                    source_id=run.source_id,
                    run_type=run.run_type,
                    status="completed",
                    attempt=run.attempt,
                    records_seen=len(records),
                    records_accepted=result.accepted,
                    records_rejected=len(result.rejected),
                    error_classification="row_validation" if result.rejected else None,
                    evidence_id=evidence_ids[0] if evidence_ids else None,
                    mapping_fingerprint=None,
                    started_at=run.started_at,
                    finished_at=finished,
                )
            )
            self._runs.add_items(items)

        with self._tx():
            at = self._clock.utcnow()
            self._web_sources.record_sync_outcome(
                run.source_id,
                ctx.organization_id,
                ok=True,
                at=at,
                error_code=None,
                error_message=None,
                failure_streak=0,
                next_sync_at=None,  # webhook-driven: the webhook sets the pace
            )
            self._audit.record(
                ctx=ctx,
                action=AuditAction.API_RECONCILIATION_COMPLETED,
                entity_type="collection_run",
                entity_id=run.id,
                metadata={
                    "source_id": str(run.source_id),
                    "run_type": run.run_type,
                    "accepted": result.accepted,
                    "rejected": len(result.rejected),
                    "is_demo_data": demo,
                },
            )
        return ApiCollectionResult(
            run_id=run.id,
            records_seen=len(records),
            records_accepted=result.accepted,
            records_rejected=len(result.rejected),
            evidence_ids=evidence_ids,
            product_ids=result.product_ids,
            is_demo_data=demo,
            currency=currency,
        )

    # --- helpers ---------------------------------------------------------------

    def _open_run(
        self, ctx: TenantContext, source_id: uuid.UUID, *, run_type: str
    ) -> CollectionRun:
        now = self._clock.utcnow()
        attempt = (
            self._runs.count_for_source(ctx.organization_id, source_id=source_id, run_type=run_type)
            + 1
        )
        run = CollectionRun(
            id=new_id(),
            organization_id=ctx.organization_id,
            source_id=source_id,
            run_type=run_type,
            status="running",
            attempt=attempt,
            records_seen=0,
            records_accepted=0,
            records_rejected=0,
            error_classification=None,
            evidence_id=None,
            mapping_fingerprint=None,
            started_at=now,
            finished_at=None,
        )
        self._runs.add(run)
        return run

    def _store_evidence(
        self, ctx: TenantContext, *, source_id: uuid.UUID, filename: str, outcome: Any
    ) -> uuid.UUID:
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
        self, ctx: TenantContext, *, run_id: uuid.UUID, records: list[dict[str, Any]], result: Any
    ) -> list[CollectionRunItem]:
        items: list[CollectionRunItem] = []
        for row in result.rejected:
            items.append(
                CollectionRunItem(
                    id=new_id(),
                    organization_id=ctx.organization_id,
                    run_id=run_id,
                    row_index=row.row_index,
                    status=_ITEM_REJECTED,
                    error_code=_ROW_VALIDATION_CODE,
                    error_reason=row.reason,
                    external_id=None,
                    product_id=None,
                )
            )
        for row_index, product_id in zip(result.accepted_rows, result.product_ids, strict=True):
            external = records[row_index].get("external_id") if row_index < len(records) else None
            items.append(
                CollectionRunItem(
                    id=new_id(),
                    organization_id=ctx.organization_id,
                    run_id=run_id,
                    row_index=row_index,
                    status=_ITEM_ACCEPTED,
                    error_code=None,
                    error_reason=None,
                    external_id=str(external) if external is not None else None,
                    product_id=product_id,
                )
            )
        return items

    def _finish_failure(
        self,
        ctx: TenantContext,
        run: CollectionRun,
        snapshot: SourceSnapshot,
        *,
        classification: str,
        error_code: str,
        message: str,
    ) -> None:
        """Failed attempt + source health; webhook-driven sources have no
        sweep, so next_sync_at stays None (backoff would be meaningless)."""
        with self._tx():
            at = self._clock.utcnow()
            streak = snapshot.sync_failure_streak + 1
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
                next_sync_at=None,
            )

    def _require_api_source(self, ctx: TenantContext, source_id: uuid.UUID) -> SourceSnapshot:
        snapshot = self._web_sources.get_snapshot(source_id, ctx.organization_id)
        if snapshot is None or snapshot.source_type != "api":
            raise PermanentWorkflowError(
                "The API source does not exist for this organization.",
                error_code=API_SOURCE_MISSING,
            )
        if snapshot.status != "approved":
            raise PermanentWorkflowError(
                f"The source is {snapshot.status}; only approved sources reconcile.",
                error_code=API_SOURCE_NOT_APPROVED,
            )
        if not snapshot.source_url:
            raise PermanentWorkflowError(
                "The source has no store URL.",
                error_code=API_SOURCE_MISSING_URL,
            )
        return snapshot

    def _require_category_binding(self, ctx: TenantContext, snapshot: SourceSnapshot) -> str:
        category_slug = snapshot.sync_category_slug
        if (
            not category_slug
            or self._categories.get_by_slug(category_slug, ctx.organization_id) is None
        ):
            raise PermanentWorkflowError(
                "The source has no usable category binding.",
                error_code=API_CATEGORY_MISSING,
            )
        return category_slug

    def _decrypted_credentials(self, ctx: TenantContext, source_id: uuid.UUID) -> tuple[str, str]:
        encrypted = self._encrypted_payload_for(ctx, source_id)
        if not encrypted:
            raise PermanentWorkflowError(
                "The connection has no stored credentials.",
                error_code=API_CREDENTIALS_DECRYPT_FAILED,
            )
        try:
            payload = json.loads(self._crypto.decrypt(encrypted))
        except CredentialCryptoError as exc:
            raise PermanentWorkflowError(
                exc.message, error_code=API_CREDENTIALS_DECRYPT_FAILED
            ) from None
        consumer_key = payload.get("consumer_key")
        consumer_secret = payload.get("consumer_secret")
        if not consumer_key or not consumer_secret:
            raise PermanentWorkflowError(
                "The stored credentials are incomplete; reconnect the source.",
                error_code=API_CREDENTIALS_DECRYPT_FAILED,
            )
        return str(consumer_key), str(consumer_secret)


def _safe_ref(product_ref: str) -> str:
    return "".join(ch for ch in product_ref if ch.isalnum())[:40] or "product"


def _stamp(moment: Any) -> str:
    return moment.strftime("%Y%m%dT%H%M%SZ") if hasattr(moment, "strftime") else "unknown"
