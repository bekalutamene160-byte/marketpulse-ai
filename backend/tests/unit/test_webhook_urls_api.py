"""v7 regression tests: the webhook delivery URL is ALWAYS absolute http(s).

Production failure being pinned: the service only knows the path
('/api/v1/webhooks/woocommerce/<id>'), the router must build the full URL, and
the NexaTech store admin (like WooCommerce) REJECTS bare paths ('The URL must
be http(s)'). These tests make it impossible to ship a non-absolute URL again.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from urllib.parse import urlparse

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from marketpulse.api.deps import get_membership_repository
from marketpulse.api.v1.routers.api_sources import (
    absolute_webhook_url,
    get_api_source_connection_service,
)
from marketpulse.application.services.api_sources import ApiSourceConnectionService
from marketpulse.config import Settings
from marketpulse.core.crypto import CredentialCrypto
from marketpulse.core.errors import AppError
from marketpulse.core.tenancy import TenantContext
from tests.fakes import (
    FakeClock,
    FakeMembershipRepositoryWithUsers,
    FakeSourceCredentialRepository,
    FakeWebSourceRepository,
    RecordingAuditWriter,
    make_membership,
)

ORG = uuid.uuid4()
OWNER = uuid.uuid4()
NOW = datetime(2026, 11, 28, 9, 0, 0, tzinfo=UTC)


class _Audit:
    def __init__(self) -> None:
        self.writer = RecordingAuditWriter()

    def record(self, **kwargs: object) -> None:  # noqa: ANN003 - passthrough
        from marketpulse.application.services.audit import AuditService

        AuditService(self.writer).record(**kwargs)  # type: ignore[arg-type]


class _FakeClient:
    def list_products(self, **kwargs: object):  # noqa: ANN202, ANN003
        outcome = type(
            "O", (), {"url": "x", "status": 200, "body": b"[]", "content_type": "application/json"}
        )()
        return outcome, []

    def get_product(self, **kwargs: object):  # noqa: ANN202, ANN003
        raise AssertionError("not used")


def _make_service() -> ApiSourceConnectionService:
    return ApiSourceConnectionService(
        web_sources=FakeWebSourceRepository(),
        credentials=FakeSourceCredentialRepository(),
        crypto=CredentialCrypto(Fernet.generate_key().decode()),
        audit=_Audit(),
        clock=FakeClock(NOW),
        client=_FakeClient(),
    )


def _request(base: str) -> object:
    """A minimal ASGI scope so Request.base_url resolves to ``base``."""

    class _FakeRequest:
        def __init__(self, url: str) -> None:
            self._url = url

        @property
        def base_url(self) -> str:
            return self._url

    return _FakeRequest(base)


def _settings(public_base_url: str | None) -> Settings:
    return Settings(
        _env_file=None, environment="test", log_level="WARNING", public_base_url=public_base_url
    )


def test_url_comes_from_the_request_when_no_public_base_is_set() -> None:
    url = absolute_webhook_url(
        _request("http://localhost:8000/"), _settings(None), "/api/v1/webhooks/woocommerce/x"
    )
    assert url == "http://localhost:8000/api/v1/webhooks/woocommerce/x"
    parsed = urlparse(url)
    assert parsed.scheme in ("http", "https") and parsed.netloc


def test_public_base_url_wins_over_the_request_when_configured() -> None:
    url = absolute_webhook_url(
        _request("http://localhost:8000/"),
        _settings("https://api.marketpulse.example"),
        "/api/v1/webhooks/woocommerce/x",
    )
    assert url == "https://api.marketpulse.example/api/v1/webhooks/woocommerce/x"


def test_a_non_absolute_url_is_refused_loudly_never_returned() -> None:
    import pytest

    with pytest.raises(AppError) as err:
        absolute_webhook_url(
            _request("http://localhost:8000/"),
            _settings("/just/a/path"),
            "/api/v1/webhooks/woocommerce/x",
        )
    assert err.value.status_code == 500
    assert "not absolute" in err.value.diagnostic


class TestWebhookUrlOverHttp:
    """The full router over HTTP with fakes: every URL the UI shows is absolute."""

    def _client(self) -> TestClient:
        from marketpulse.main import create_app

        memberships = FakeMembershipRepositoryWithUsers()
        memberships.add(make_membership(organization_id=ORG, user_id=OWNER, role="owner"))
        settings = Settings(_env_file=None, environment="test", log_level="WARNING")
        app = create_app(
            settings, tenant_resolver=_Fixed(TenantContext(organization_id=ORG, user_id=OWNER))
        )
        app.dependency_overrides[get_membership_repository] = lambda: memberships
        # ONE shared service instance across requests: connect and rotate must
        # hit the same in-memory store (mirrors the real per-request DB session
        # persistence behind a single logical session).
        service = _make_service()
        app.dependency_overrides[get_api_source_connection_service] = lambda: service
        return TestClient(app)

    def test_connect_returns_an_absolute_webhook_url(self) -> None:
        response = self._client().post(
            "/api/v1/sources/api",
            json={
                "name": "NexaTech demo store",
                "base_url": "http://localhost:8901",
                "consumer_key": "ck_demo",
                "consumer_secret": "cs_demo_secret",
            },
        )
        assert response.status_code == 201, response.text
        url = response.json()["webhook_url"]
        assert url.startswith("http://testserver/api/v1/webhooks/woocommerce/"), url
        assert urlparse(url).netloc == "testserver"

    def test_rotate_returns_an_absolute_webhook_url(self) -> None:
        client = self._client()
        created = client.post(
            "/api/v1/sources/api",
            json={
                "name": "NexaTech demo store",
                "base_url": "http://localhost:8901",
                "consumer_key": "ck_demo",
                "consumer_secret": "cs_demo_secret",
            },
        ).json()
        response = client.post(
            f"/api/v1/sources/api/{created['source']['id']}/rotate-webhook-secret"
        )
        assert response.status_code == 200, response.text
        url = response.json()["webhook_url"]
        assert url.startswith("http://testserver/api/v1/webhooks/woocommerce/"), url


class _Fixed:
    def __init__(self, ctx: TenantContext) -> None:
        self._ctx = ctx

    def resolve(self, headers: object) -> TenantContext | None:
        return self._ctx
