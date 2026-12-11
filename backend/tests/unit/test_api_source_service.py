"""The authorized-API connection lifecycle over fakes (Phase 14, FR-010/011/014):
encrypted storage, the ONE-TIME webhook secret, masked reads, rotation, and
disconnect — nothing ever returns a usable secret."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime

import pytest
from cryptography.fernet import Fernet

from marketpulse.application.services.api_sources import ApiSourceConnectionService
from marketpulse.core.crypto import CredentialCrypto
from marketpulse.core.errors import AppError, ErrorCode
from marketpulse.core.tenancy import TenantContext
from tests.fakes import (
    FakeCategoryRepository,
    FakeClock,
    FakeSourceCredentialRepository,
    FakeWebSourceRepository,
    RecordingAuditWriter,
    make_category,
)

NOW = datetime(2026, 11, 26, 12, 0, 0, tzinfo=UTC)
ORG = uuid.uuid4()
KEY = Fernet.generate_key().decode()


class _Audit:
    def __init__(self) -> None:
        self.writer = RecordingAuditWriter()

    def record(self, **kwargs: object) -> None:  # noqa: ANN003 - passthrough
        from marketpulse.application.services.audit import AuditService

        AuditService(self.writer).record(**kwargs)  # type: ignore[arg-type]


class _FakeClient:
    """list_products only: the bounded inspect probe."""

    def __init__(self, products: list[dict[str, object]] | None = None) -> None:
        self._products = (
            products
            if products is not None
            else [
                {
                    "id": 1,
                    "name": "A",
                    "price": "10.00",
                    "meta_data": [{"key": "is_demo_data", "value": "true"}],
                }
            ]
        )
        self.calls = 0

    def get_product(self, **kwargs: object) -> tuple[object, dict[str, object]]:  # pragma: no cover
        raise AssertionError("inspect must not fetch single products")

    def list_products(
        self,
        *,
        base_url: str,
        consumer_key: str,
        consumer_secret: str,
        page: int = 1,
        per_page: int = 50,
    ) -> tuple[object, list[dict[str, object]]]:
        self.calls += 1
        outcome = type(
            "O",
            (),
            {"url": base_url, "status": 200, "body": b"[]", "content_type": "application/json"},
        )()
        return outcome, self._products


def make_service(
    client: _FakeClient | None = None,
) -> tuple[
    ApiSourceConnectionService,
    FakeWebSourceRepository,
    FakeSourceCredentialRepository,
    _Audit,
]:
    crypto = CredentialCrypto(KEY)
    audit = _Audit()
    categories = FakeCategoryRepository()
    categories.add(make_category(slug="laptops", organization_id=ORG))
    service = ApiSourceConnectionService(
        web_sources=FakeWebSourceRepository(),
        credentials=FakeSourceCredentialRepository(),
        crypto=crypto,
        audit=audit,
        clock=FakeClock(NOW),
        client=client or _FakeClient(),
    )
    # categories ride the service through the approve flow's repo? (approve reads
    # only the capability report; the category check lives in the reconcile step.)
    del categories
    return service, service._web_sources, service._credentials, audit  # noqa: SLF001 - test wiring


def test_connect_stores_ciphertext_and_shows_the_secret_once() -> None:
    service, web_sources, creds, audit = make_service()
    ctx = TenantContext(organization_id=ORG)
    created = service.connect(
        ctx,
        name="NexaTech store",
        base_url="http://localhost:8001/",
        consumer_key="ck_demo_abcdef",
        consumer_secret="cs_demo_secret",
    )
    # the source row exists, pending, api-typed, customer-owned
    snapshot = web_sources.get_snapshot(created.source.id, ORG)
    assert snapshot is not None
    assert snapshot.source_type == "api"
    assert snapshot.status == "pending"
    assert snapshot.is_customer_owned is True
    # the credential row is ciphertext: neither secret appears in it
    stored = creds.get_by_source(created.source.id, ORG)
    assert stored is not None
    assert "cs_demo_secret" not in stored.encrypted_payload
    assert "ck_demo_abcdef" not in stored.encrypted_payload
    # the secret is shown EXACTLY ONCE in this response
    assert created.webhook_secret
    assert created.webhook_url.endswith(f"/webhooks/woocommerce/{created.source.id}")
    assert created.consumer_key_hint.startswith("ck_")
    assert "abcdef" not in created.consumer_key_hint  # masked
    # audited with a masked hint only
    assert audit.writer.events[-1]["action"] == "source.connected"
    assert "cs_demo_secret" not in json.dumps(audit.writer.events[-1].get("metadata") or {})


def test_unconfigured_crypto_refuses_without_storing_plaintext() -> None:
    service, web_sources, creds, _ = make_service()
    service._crypto = CredentialCrypto(None)  # noqa: SLF001 - test wiring
    ctx = TenantContext(organization_id=ORG)
    with pytest.raises(AppError) as exc:
        service.connect(
            ctx,
            name="X",
            base_url="http://localhost:8001",
            consumer_key="ck",
            consumer_secret="cs",
        )
    assert exc.value.status_code == 503
    assert len(creds._rows) == 0  # noqa: SLF001 - nothing stored
    assert len(web_sources._rows) == 0  # noqa: SLF001


def test_inspect_reports_capabilities_and_demo_flag() -> None:
    service, web_sources, _, _ = make_service()
    ctx = TenantContext(organization_id=ORG)
    created = service.connect(
        ctx,
        name="NexaTech",
        base_url="http://localhost:8001",
        consumer_key="ck",
        consumer_secret="cs",
    )
    report = service.inspect(ctx, created.source.id)
    assert report["reachable"] is True
    assert report["capabilities"]["catalogue"][0] == "verified"
    assert report["is_demo_data"] is True
    snapshot = web_sources.get_snapshot(created.source.id, ORG)
    assert snapshot is not None and snapshot.status == "inspected"


def test_approve_requires_inspection_and_binds_the_category() -> None:
    service, web_sources, _, _ = make_service()
    ctx = TenantContext(organization_id=ORG)
    created = service.connect(
        ctx,
        name="NexaTech",
        base_url="http://localhost:8001",
        consumer_key="ck",
        consumer_secret="cs",
    )
    with pytest.raises(AppError) as exc:
        service.approve(ctx, created.source.id, category_slug="laptops")
    assert exc.value.status_code == 409  # not inspected yet
    service.inspect(ctx, created.source.id)
    approved = service.approve(ctx, created.source.id, category_slug="laptops")
    assert approved.status == "approved"
    assert approved.sync_category_slug == "laptops"
    snapshot = web_sources.get_snapshot(created.source.id, ORG)
    assert snapshot is not None and snapshot.next_sync_at is None  # webhook-driven


def test_rotate_replaces_the_webhook_secret_only() -> None:
    service, _, creds, audit = make_service()
    ctx = TenantContext(organization_id=ORG)
    created = service.connect(
        ctx,
        name="NexaTech",
        base_url="http://localhost:8001",
        consumer_key="ck",
        consumer_secret="cs",
    )
    old_secret = created.webhook_secret
    new_secret = service.rotate_webhook_secret(ctx, created.source.id)
    assert new_secret != old_secret
    stored = creds.get_by_source(created.source.id, ORG)
    payload = json.loads(CredentialCrypto(KEY).decrypt(stored.encrypted_payload))
    assert payload["webhook_secret"] == new_secret
    assert payload["consumer_secret"] == "cs_demo_secret" or payload["consumer_secret"] == "cs"
    assert audit.writer.events[-1]["action"] == "source.credentials_rotated"


def test_detail_never_returns_secrets() -> None:
    service, _, _, _ = make_service()
    ctx = TenantContext(organization_id=ORG)
    created = service.connect(
        ctx,
        name="NexaTech",
        base_url="http://localhost:8001",
        consumer_key="ck_demo_12345678",
        consumer_secret="cs_demo_secret",
    )
    detail = service.detail(ctx, created.source.id)
    flat = json.dumps(detail, default=str)
    assert "cs_demo_secret" not in flat
    assert detail["credentials_stored"] is True
    assert detail["is_demo_data"] is False  # not inspected yet


def test_disconnect_removes_source_and_credentials() -> None:
    service, web_sources, creds, audit = make_service()
    ctx = TenantContext(organization_id=ORG)
    created = service.connect(
        ctx,
        name="NexaTech",
        base_url="http://localhost:8001",
        consumer_key="ck",
        consumer_secret="cs",
    )
    service.disconnect(ctx, created.source.id)
    assert web_sources.get_snapshot(created.source.id, ORG) is None
    assert creds.get_by_source(created.source.id, ORG) is None
    assert audit.writer.events[-1]["action"] == "source.disconnected"


def test_invalid_store_url_is_rejected() -> None:
    service, _, _, _ = make_service()
    ctx = TenantContext(organization_id=ORG)
    with pytest.raises(AppError):
        service.connect(ctx, name="X", base_url="ftp://x", consumer_key="ck", consumer_secret="cs")
    with pytest.raises(AppError):
        service.connect(
            ctx, name="X", base_url="http://user:pw@host", consumer_key="ck", consumer_secret="cs"
        )


def test_connect_duplicate_store_url_is_a_friendly_409_never_a_500() -> None:
    """v7: the exact production failure (retried connect on the same store URL).

    The unique index uq_sources_org_url is the hard guarantee; the pre-check
    turns it into a CONFLICT the owner can act on ("already connected as 'X'").
    The trailing-slash variant proves the URL normalization matches the index.
    """
    service, _web_sources, _creds, _audit = make_service()
    ctx = TenantContext(organization_id=ORG)
    created = service.connect(
        ctx,
        name="NexaTech demo store",
        base_url="http://localhost:8901",
        consumer_key="ck_demo",
        consumer_secret="cs_demo_secret",
    )
    with pytest.raises(AppError) as err:
        service.connect(
            ctx,
            name="Again",
            base_url="http://localhost:8901/",  # same store, trailing slash
            consumer_key="ck_demo",
            consumer_secret="cs_demo_secret",
        )
    assert err.value.status_code == 409
    assert err.value.code == ErrorCode.CONFLICT
    assert "already connected" in err.value.message
    assert str(created.source.id) in err.value.diagnostic
