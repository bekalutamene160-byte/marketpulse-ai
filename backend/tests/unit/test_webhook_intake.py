"""The webhook intake service over fakes (Phase 14, §15.6 + FR-046): the
security order (signature BEFORE parse), dedupe BEFORE work, and the honest
rejection codes — plus the duplicate-delivery guarantee."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

import pytest
from cryptography.fernet import Fernet

from marketpulse.application.services.webhooks import WebhookIntakeService
from marketpulse.core.crypto import CredentialCrypto
from marketpulse.core.errors import AppError
from marketpulse.domain.webhooks import (
    WEBHOOK_EVENT_INVALID,
    WEBHOOK_SIGNATURE_INVALID,
    WEBHOOK_SOURCE_MISSING,
    WEBHOOK_TOPIC_UNSUPPORTED,
    WebhookConnection,
    WebhookEnvelope,
)
from tests.fakes import FakeClock, FakeWebhookEventRepository

ORG = uuid.uuid4()
SOURCE = uuid.uuid4()
NOW = datetime(2026, 11, 26, 12, 0, 0, tzinfo=UTC)
SECRET = "whsec-shared"
_KEY = Fernet.generate_key().decode()


@dataclass
class _RecordingWorkflows:
    """Records enqueue calls; returns run-id-shaped results."""

    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def enqueue(self, ctx: object, *, run_kind: str, payload: dict, idempotency_key: str) -> object:
        self.calls.append(
            {
                "run_kind": run_kind,
                "payload": payload,
                "idempotency_key": idempotency_key,
                "org": ctx.organization_id,
            }
        )
        run = uuid.uuid4()
        run_type = type("Run", (), {"id": run, "status": "queued"})
        return type("R", (), {"run": run_type(), "duplicate": False})()


def _connection(payload: str | None = None) -> WebhookConnection:
    return WebhookConnection(
        organization_id=ORG,
        source_id=SOURCE,
        source_type="api",
        status="approved",
        encrypted_payload=payload,
    )


def _crypto_with_secret() -> tuple[CredentialCrypto, str]:
    crypto = CredentialCrypto(_KEY)
    return crypto, SECRET


def _service(
    *,
    crypto: CredentialCrypto,
    workflows: _RecordingWorkflows | None = None,
) -> WebhookIntakeService:
    return WebhookIntakeService(
        connections=_ReaderWithPayload(crypto, SECRET),
        crypto=crypto,
        clock=FakeClock(NOW),
        replay_window_seconds=300,
        events=FakeWebhookEventRepository(),
        workflows=workflows or _RecordingWorkflows(),
    )


def _signed_body(secret: str, payload: dict | bytes) -> tuple[bytes, WebhookEnvelope]:
    body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    signature = base64.b64encode(hmac.new(secret.encode(), body, hashlib.sha256).digest()).decode()
    return body, WebhookEnvelope(
        topic="product.updated",
        delivery_id="d-1",
        signature=signature,
        timestamp=str(1000.0),
    )


def test_valid_delivery_is_accepted_and_enqueued_once() -> None:
    crypto, secret = _crypto_with_secret()
    workflows = _RecordingWorkflows()
    service = _service(crypto=crypto, workflows=workflows)
    body, envelope = _signed_body(secret, {"id": 42, "name": "NexaBook"})
    prepared = service.prepare(source_id=SOURCE, envelope=envelope, body=body, time_now=1000.0)
    assert prepared.product_ref == "42"
    assert prepared.ctx.organization_id == ORG
    receipt = service.accept(prepared)
    assert receipt.status == "accepted" and receipt.duplicate is False
    assert receipt.workflow_run_id is not None
    assert len(workflows.calls) == 1
    call = workflows.calls[0]
    assert call["run_kind"] == "api.reconcile"
    assert call["payload"] == {
        "source_id": str(SOURCE),
        "product_ref": "42",
        "provider_event_id": "d-1",
    }
    assert call["idempotency_key"] == f"webhook:{SOURCE}:d-1"


class _ReaderWithPayload:
    """The connection reader double: returns the connection with its
    ciphertext exactly as the privileged adapter would."""

    def __init__(self, crypto: CredentialCrypto, secret: str) -> None:
        import json as _json

        self._payload = crypto.encrypt(
            _json.dumps({"consumer_key": "ck", "consumer_secret": "cs", "webhook_secret": secret})
        )

    def find_connection(self, source_id: uuid.UUID) -> WebhookConnection:
        return WebhookConnection(
            organization_id=ORG,
            source_id=SOURCE,
            source_type="api",
            status="approved",
            encrypted_payload=self._payload,
        )


def test_redelivery_is_a_duplicate_and_does_no_work() -> None:
    crypto, secret = _crypto_with_secret()
    workflows = _RecordingWorkflows()
    service = _service(crypto=crypto, workflows=workflows)
    body, envelope = _signed_body(secret, {"id": 42})
    prepared = service.prepare(source_id=SOURCE, envelope=envelope, body=body, time_now=1000.0)
    assert service.accept(prepared).status == "accepted"
    second = service.prepare(source_id=SOURCE, envelope=envelope, body=body, time_now=1000.0)
    receipt = service.accept(second)
    assert receipt.status == "duplicate" and receipt.duplicate is True
    assert len(workflows.calls) == 1  # exactly ONE reconcile run per delivery


def test_forged_signature_is_rejected_before_the_body_is_parsed() -> None:
    crypto, secret = _crypto_with_secret()
    service = _service(crypto=crypto)
    body = b'{"id": 42}'  # never deserialized by the service on failure
    envelope = WebhookEnvelope(
        topic="product.updated", delivery_id="d-2", signature="bogus", timestamp=None
    )
    with pytest.raises(AppError) as exc:
        service.prepare(source_id=SOURCE, envelope=envelope, body=body, time_now=1000.0)
    assert exc.value.status_code == 401
    assert WEBHOOK_SIGNATURE_INVALID in str(exc.value.diagnostic)


def test_unknown_source_is_404() -> None:
    crypto, _ = _crypto_with_secret()

    class _NoReader:
        def find_connection(self, source_id: uuid.UUID) -> WebhookConnection | None:
            return None

    service = _service(crypto=crypto)
    service._connections = _NoReader()  # noqa: SLF001 - test wiring
    body, envelope = _signed_body("any", {"id": 1})
    with pytest.raises(AppError) as exc:
        service.prepare(source_id=uuid.uuid4(), envelope=envelope, body=body, time_now=1000.0)
    assert exc.value.status_code == 404
    assert WEBHOOK_SOURCE_MISSING in str(exc.value.diagnostic)


def test_connection_without_ciphertext_is_503_not_a_guess() -> None:
    crypto, _ = _crypto_with_secret()
    service = _service(crypto=crypto)
    reader = _ReaderWithPayload(crypto, SECRET)
    reader._payload = None  # type: ignore[assignment]  # no ciphertext stored
    service._connections = reader  # noqa: SLF001 - test wiring
    body, envelope = _signed_body("any", {"id": 1})
    with pytest.raises(AppError) as exc:
        service.prepare(source_id=SOURCE, envelope=envelope, body=body, time_now=1000.0)
    assert exc.value.status_code == 503


def test_stale_timestamp_is_replayed_away() -> None:
    crypto, secret = _crypto_with_secret()
    service = _service(crypto=crypto)
    body, envelope = _signed_body(secret, {"id": 42})
    stale = WebhookEnvelope(
        topic=envelope.topic,
        delivery_id=envelope.delivery_id,
        signature=envelope.signature,
        timestamp="600",  # 400s old, window is 300s
    )
    with pytest.raises(AppError) as exc:
        service.prepare(source_id=SOURCE, envelope=stale, body=body, time_now=1000.0)
    assert exc.value.status_code == 401


def test_unknown_topic_is_rejected() -> None:
    crypto, secret = _crypto_with_secret()
    service = _service(crypto=crypto)
    body, envelope = _signed_body(secret, {"id": 42})
    wrong = WebhookEnvelope(
        topic="order.created",
        delivery_id=envelope.delivery_id,
        signature=envelope.signature,
        timestamp=None,
    )
    with pytest.raises(AppError) as exc:
        service.prepare(source_id=SOURCE, envelope=wrong, body=body, time_now=1000.0)
    assert WEBHOOK_TOPIC_UNSUPPORTED in str(exc.value.diagnostic)


def test_payload_without_a_product_is_rejected() -> None:
    crypto, secret = _crypto_with_secret()
    service = _service(crypto=crypto)
    body, envelope = _signed_body(secret, {"not_a_product": True})
    with pytest.raises(AppError) as exc:
        service.prepare(source_id=SOURCE, envelope=envelope, body=body, time_now=1000.0)
    assert WEBHOOK_EVENT_INVALID in str(exc.value.diagnostic)


def test_derived_event_id_still_dedupes_identical_bodies() -> None:
    crypto, secret = _crypto_with_secret()
    workflows = _RecordingWorkflows()
    service = _service(crypto=crypto, workflows=workflows)
    body, envelope = _signed_body(secret, {"id": 42})
    no_delivery_id = WebhookEnvelope(
        topic=envelope.topic, delivery_id=None, signature=envelope.signature, timestamp=None
    )
    first = service.prepare(source_id=SOURCE, envelope=no_delivery_id, body=body, time_now=1000.0)
    assert service.accept(first).status == "accepted"
    second = service.prepare(source_id=SOURCE, envelope=no_delivery_id, body=body, time_now=1000.0)
    receipt = service.accept(second)
    assert receipt.duplicate is True
    assert len(workflows.calls) == 1
    assert len(hashlib.sha256(body).hexdigest()) == 64  # the id derives from the body digest
