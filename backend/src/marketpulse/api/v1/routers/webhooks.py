"""Webhook receiver (Phase 14, §14.1 route + §15.6 security + FR-046).

``POST /webhooks/woocommerce/{source_id}`` — deliberately OUTSIDE the browser
session auth: §14.2 permits that ONLY where provider signature/secret
verification is enforced, which is exactly what happens here, in order:

1. constant-time signature verification BEFORE the body is parsed;
2. optional replay window (provider timestamp header);
3. closed-set topic + payload validation;
4. dedupe on the database's UNIQUE (source_id, provider_event_id) — a
   redelivery gets ``200 duplicate:true`` and NO work (FR-046);
5. ONE ``api.reconcile`` run enqueued (202) under the resolved tenant.

The pre-tenant connection lookup runs on the dedicated column-limited webhook
role; every write happens inside the tenant-scoped application-role transaction.
"""

from __future__ import annotations

import time
import uuid

from fastapi import APIRouter, Request, Response, status

from marketpulse.api.deps import ClockDep, SettingsDep, WebhookSessionDep
from marketpulse.application.services.audit import AuditService
from marketpulse.application.services.webhooks import WebhookIntakeService
from marketpulse.application.services.workflows import WorkflowService
from marketpulse.core.crypto import CredentialCrypto
from marketpulse.core.errors import AppError, ErrorCode
from marketpulse.domain.webhooks import envelope_from_headers
from marketpulse.infrastructure.db.audit import SqlAlchemyAuditWriter
from marketpulse.infrastructure.db.session import set_tenant_context
from marketpulse.infrastructure.db.webhook_repositories import (
    SqlAlchemyWebhookConnectionReader,
    SqlAlchemyWebhookEventRepository,
)
from marketpulse.infrastructure.db.workflow_repositories import (
    SqlAlchemyOutboxRepository,
    SqlAlchemyWorkflowRunRepository,
)

router = APIRouter(prefix="/webhooks", tags=["webhooks"])


@router.post("/woocommerce/{source_id}")
async def receive_woocommerce_webhook(
    source_id: uuid.UUID,
    request: Request,
    lookup_session: WebhookSessionDep,
    settings: SettingsDep,
    clock: ClockDep,
    response: Response,
) -> dict[str, object]:
    """One signed provider delivery: verify → dedupe → enqueue reconcile."""
    body = await request.body()
    envelope = envelope_from_headers(request.headers)
    key = settings.credentials_key.get_secret_value() if settings.credentials_key else None
    crypto = CredentialCrypto(key)
    replay_window = settings.webhook_replay_window_seconds

    # 1-3: pre-tenant verification (signature first; the body is parsed only
    # after the constant-time compare passes).
    verify_only = WebhookIntakeService(
        connections=SqlAlchemyWebhookConnectionReader(lookup_session),
        crypto=crypto,
        clock=clock,
        replay_window_seconds=replay_window,
    )
    prepared = verify_only.prepare(
        source_id=source_id, envelope=envelope, body=body, time_now=time.time()
    )

    # 4-5: the tenant-scoped writes in ONE transaction (RLS active).
    manager = getattr(request.app.state, "db_manager", None)
    if manager is None:
        raise AppError(
            ErrorCode.SERVICE_UNAVAILABLE,
            "The database is not configured; the service is not ready.",
            status_code=503,
            diagnostic="db_manager is None",
        )
    session = manager.session_factory()
    try:
        with session.begin():
            set_tenant_context(session, prepared.ctx)
            accepting = WebhookIntakeService(
                connections=SqlAlchemyWebhookConnectionReader(lookup_session),
                crypto=crypto,
                clock=clock,
                replay_window_seconds=replay_window,
                events=SqlAlchemyWebhookEventRepository(session),
                workflows=WorkflowService(
                    runs=SqlAlchemyWorkflowRunRepository(session),
                    outbox=SqlAlchemyOutboxRepository(session),
                    audit=AuditService(SqlAlchemyAuditWriter(session)),
                    clock=clock,
                    max_attempts=settings.job_max_attempts,
                ),
            )
            receipt = accepting.accept(prepared)
    finally:
        session.close()

    if receipt.duplicate:
        response.status_code = status.HTTP_200_OK
    else:
        response.status_code = status.HTTP_202_ACCEPTED
    return {
        "status": receipt.status,
        "duplicate": receipt.duplicate,
        "workflow_run_id": (str(receipt.workflow_run_id) if receipt.workflow_run_id else None),
        "event_id": str(receipt.event_id) if receipt.event_id else None,
        "product_ref": receipt.product_ref,
    }
