"""S3-compatible evidence storage adapter tests (final directive §6.5).

Contract tests against a real local HTTP server standing in for the S3
endpoint (the same real-socket discipline as the Phase 6 SSRF tests): SigV4
signing, generated-key shape, checksums, failure honesty, and config gating.

No network egress and no real S3 credentials are involved.
"""

from __future__ import annotations

import hashlib
import http.server
import re
import threading
import uuid
from pathlib import Path

import pytest

from marketpulse.config import Settings
from marketpulse.infrastructure.storage.s3_evidence import (
    _KEY_SHAPE,
    S3EvidenceStorage,
    S3StorageError,
)

ORG = uuid.uuid4()

# --- generated key grammar ------------------------------------------------------


def test_generated_keys_match_the_locked_shape() -> None:
    store = S3EvidenceStorage(
        bucket="test-bucket",
        access_key_id="AKIAEXAMPLE",
        secret_access_key="secret",
        endpoint_url="http://localhost:1",
    )
    # generate_key is pure: key grammar is testable without a live endpoint.
    key = store.generate_key(ORG, "csv_upload", hashlib.sha256(b"data").hexdigest())
    assert _KEY_SHAPE.match(key)
    assert key.startswith("evidence/")
    assert f"/{ORG}/csv_upload/" in key


def test_read_rejects_malformed_keys() -> None:
    store = S3EvidenceStorage(
        bucket="test-bucket",
        access_key_id="AKIAEXAMPLE",
        secret_access_key="secret",
        endpoint_url="http://localhost:1",
    )
    for bad in ("../etc/passwd", "evidence/x", "", "a" * 300):
        with pytest.raises(ValueError, match="invalid evidence storage key"):
            store.read(bad)


def test_constructor_rejects_bad_configuration() -> None:
    with pytest.raises(ValueError, match="bucket"):
        S3EvidenceStorage(bucket="!!!", access_key_id="a", secret_access_key="s")
    with pytest.raises(ValueError, match="credentials"):
        S3EvidenceStorage(bucket="ok-bucket", access_key_id="", secret_access_key="")
    with pytest.raises(ValueError, match="http"):
        S3EvidenceStorage(
            bucket="ok-bucket",
            access_key_id="a",
            secret_access_key="s",
            endpoint_url="ftp://example.com",
        )


# --- real-socket contract tests --------------------------------------------------


class _FakeS3Handler(http.server.BaseHTTPRequestHandler):
    """Records requests; serves a fixed object body for GET."""

    server_version = "FakeS3/1.0"
    last_request: dict[str, object] = {}

    def _record(self, body: bytes | None = None) -> None:
        _FakeS3Handler.last_request = {
            "method": self.command,
            "path": self.path,
            "authorization": self.headers.get("authorization", ""),
            "amz_date": self.headers.get("x-amz-date", ""),
            "checksum": self.headers.get("x-amz-checksum-sha256", ""),
            "content_sha256": self.headers.get("x-amz-content-sha256", ""),
            "host": self.headers.get("host", ""),
            "body": body or b"",
        }

    def do_PUT(self) -> None:  # noqa: N802 - http.server API
        length = int(self.headers.get("content-length", "0"))
        body = self.rfile.read(length) if length else b""
        self._record(body)
        self.send_response(200)
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802 - http.server API
        self._record()
        self.send_response(200)
        self.send_header("content-type", "application/octet-stream")
        self.end_headers()
        self.wfile.write(b"object-bytes")

    def do_HEAD(self) -> None:  # noqa: N802 - http.server API
        self._record()
        self.send_response(200)
        self.end_headers()

    def log_message(self, *args: object) -> None:
        pass  # silence test-server request logging


@pytest.fixture
def fake_s3() -> str:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _FakeS3Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


def _make_store(endpoint: str) -> S3EvidenceStorage:
    return S3EvidenceStorage(
        bucket="evidence-bucket",
        access_key_id="AKIAEXAMPLEKEY",
        secret_access_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        region="us-east-1",
        endpoint_url=endpoint,
        prefix="evidence",
    )


def test_put_sends_signed_request_with_checksum(fake_s3: str) -> None:
    store = _make_store(fake_s3)
    content = b"raw csv bytes"
    stored = store.put(
        organization_id=ORG, kind="csv_upload", filename="catalogue.csv", content=content
    )
    request = _FakeS3Handler.last_request
    assert request["method"] == "PUT"
    assert str(request["path"]).startswith("/evidence-bucket/evidence/")
    assert f"/{ORG}/csv_upload/" in str(request["path"])  # date dirs follow
    auth = str(request["authorization"])
    assert auth.startswith("AWS4-HMAC-SHA256 Credential=AKIAEXAMPLEKEY/")
    # SignedHeaders lists ALL signed headers, alphabetically.
    assert (
        "SignedHeaders=content-type;host;x-amz-checksum-sha256;"
        "x-amz-content-sha256;x-amz-date" in auth
    )
    assert request["checksum"] == hashlib.sha256(content).hexdigest()
    assert request["content_sha256"] == hashlib.sha256(content).hexdigest()
    assert stored.size_bytes == len(content)
    assert stored.checksum_sha256 == hashlib.sha256(content).hexdigest()


def test_put_then_read_round_trips(fake_s3: str) -> None:
    store = _make_store(fake_s3)
    stored = store.put(
        organization_id=ORG, kind="web_page", filename="page.html", content=b"<html/>"
    )
    # The fake server returns a fixed body; what matters is the GET went to the
    # SAME generated key with a valid signature and returned bytes.
    data = store.read(stored.storage_key)
    assert data == b"object-bytes"
    assert _FakeS3Handler.last_request["method"] == "GET"
    assert _FakeS3Handler.last_request["path"] == f"/evidence-bucket/{stored.storage_key}"


def test_health_check_reports_reachable(fake_s3: str) -> None:
    store = _make_store(fake_s3)
    health = store.health_check()
    assert health["configured"] is True
    assert health["reachable"] is True


def test_unreachable_endpoint_raises_honest_error() -> None:
    # Port 1 on localhost: nothing listens there; connection must fail with a
    # stable, secret-free error (never a hang, never a traceback leak).
    store = _make_store("http://127.0.0.1:1")
    with pytest.raises(S3StorageError, match="evidence storage request failed"):
        store.put(organization_id=ORG, kind="csv_upload", filename="x.csv", content=b"x")
    health = store.health_check()
    assert health["reachable"] is False


# --- configuration gating --------------------------------------------------------

#: The MP_ variables that change Settings() validation outcomes. Every
#: gating test clears them first: the v9.4.3 incident had this suite run on
#: the owner's machine with a stray real ``MP_EXPOSE_SESSION_TOKEN=true`` in
#: the session environment (set during an earlier terminal experiment), which
#: made the production validator fail on THAT rule before the S3 rule the
#: test was pinning — a confusing failure that vanished on re-run. Hermetic
#: tests must not depend on (or inherit) the operator's environment.
_MP_VALIDATION_VARS = (
    "MP_ENVIRONMENT",
    "MP_EXPOSE_SESSION_TOKEN",
    "MP_ENABLE_DEV_TENANT_HEADER",
    "MP_DATABASE_URL",
    "MP_DATABASE_DIRECT_URL",
    "MP_DATABASE_PROVISION_URL",
    "MP_DATABASE_WEBHOOK_URL",
    "MP_REDIS_URL",
    "MP_EVIDENCE_S3_BUCKET",
    "MP_EVIDENCE_S3_ACCESS_KEY_ID",
    "MP_EVIDENCE_S3_SECRET_ACCESS_KEY",
    "MP_EVIDENCE_S3_ENDPOINT_URL",
    "MP_EVIDENCE_LOCAL_OK_IN_PRODUCTION",
    "MP_CORS_ORIGINS",
)


@pytest.fixture(autouse=True)
def _hermetic_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Run every test in an empty cwd: a REAL ``backend/.env`` must not leak.

    v9.6.1 incident: setup wrote ``backend/.env`` with
    ``MP_EXPOSE_SESSION_TOKEN=true`` (correct, local); the gating tests below
    call bare ``Settings()`` which reads that file, and the production test
    then failed on a rule the test never set. ``_clear_validation_env``
    clears the process environment, but pydantic-settings ALSO reads the
    ``.env`` file from the working directory — chdir to an empty tmp dir
    closes both holes at once (the pattern ``test_worker.py`` already uses).
    """
    monkeypatch.chdir(tmp_path)


def _clear_validation_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _MP_VALIDATION_VARS:
        monkeypatch.delenv(name, raising=False)


def test_production_requires_s3_bucket(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_validation_env(monkeypatch)
    monkeypatch.setenv("MP_ENVIRONMENT", "production")
    monkeypatch.setenv(
        "MP_DATABASE_URL",
        "postgresql+psycopg://marketpulse_app:pw@host/db?sslmode=require",
    )
    monkeypatch.setenv(
        "MP_DATABASE_PROVISION_URL",
        "postgresql+psycopg://marketpulse_provisioner:pw@host/db?sslmode=require",
    )
    monkeypatch.setenv(
        "MP_DATABASE_WEBHOOK_URL",
        "postgresql+psycopg://marketpulse_webhook:pw@host/db?sslmode=require",
    )
    monkeypatch.setenv("MP_REDIS_URL", "rediss://user:pw@host:6379/0")
    with pytest.raises(ValueError, match="evidence_s3_bucket is required in production"):
        Settings()


def test_production_validator_reports_all_violations_at_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """v9.5 regression: a misconfigured deploy lists EVERY problem, not just
    the first. The v9.4.3 whack-a-mole boot loop (fix one, restart, meet the
    next) is pinned away here, including the exact leak that broke the owner's
    run: a stray MP_EXPOSE_SESSION_TOKEN=true must not mask the S3 finding."""
    _clear_validation_env(monkeypatch)
    monkeypatch.setenv("MP_ENVIRONMENT", "production")
    monkeypatch.setenv(
        "MP_DATABASE_URL",
        "postgresql+psycopg://marketpulse_app:pw@host/db?sslmode=require",
    )
    monkeypatch.setenv(
        "MP_DATABASE_PROVISION_URL",
        "postgresql+psycopg://marketpulse_provisioner:pw@host/db?sslmode=require",
    )
    monkeypatch.setenv(
        "MP_DATABASE_WEBHOOK_URL",
        "postgresql+psycopg://marketpulse_webhook:pw@host/db?sslmode=require",
    )
    monkeypatch.setenv("MP_REDIS_URL", "rediss://user:pw@host:6379/0")
    monkeypatch.setenv("MP_EXPOSE_SESSION_TOKEN", "true")  # the leaked variable
    with pytest.raises(ValueError) as excinfo:
        Settings()
    message = str(excinfo.value)
    assert "expose_session_token_in_body is forbidden" in message
    assert "evidence_s3_bucket is required in production" in message


def test_production_allows_local_evidence_with_explicit_optout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """v9.5: render.yaml's documented single-instance deployment path."""
    _clear_validation_env(monkeypatch)
    monkeypatch.setenv("MP_ENVIRONMENT", "production")
    monkeypatch.setenv(
        "MP_DATABASE_URL",
        "postgresql+psycopg://marketpulse_app:pw@host/db?sslmode=require",
    )
    monkeypatch.setenv(
        "MP_DATABASE_PROVISION_URL",
        "postgresql+psycopg://marketpulse_provisioner:pw@host/db?sslmode=require",
    )
    monkeypatch.setenv(
        "MP_DATABASE_WEBHOOK_URL",
        "postgresql+psycopg://marketpulse_webhook:pw@host/db?sslmode=require",
    )
    monkeypatch.setenv("MP_REDIS_URL", "rediss://user:pw@host:6379/0")
    monkeypatch.setenv("MP_EVIDENCE_LOCAL_OK_IN_PRODUCTION", "true")
    settings = Settings()
    assert settings.evidence_s3_bucket is None
    assert settings.evidence_local_ok_in_production is True


def test_half_configured_s3_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MP_EVIDENCE_S3_BUCKET", "evidence-bucket")
    # credentials deliberately missing
    with pytest.raises(ValueError, match="evidence_s3_access_key_id"):
        Settings()


def test_s3_settings_round_trip(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MP_EVIDENCE_S3_BUCKET", "evidence-bucket")
    monkeypatch.setenv("MP_EVIDENCE_S3_ACCESS_KEY_ID", "AKIAEXAMPLE")
    monkeypatch.setenv("MP_EVIDENCE_S3_SECRET_ACCESS_KEY", "shh")
    monkeypatch.setenv("MP_EVIDENCE_S3_ENDPOINT_URL", "https://objects.example.com")
    monkeypatch.setenv("MP_EVIDENCE_S3_PREFIX", "mp")
    settings = Settings()
    assert settings.evidence_s3_bucket == "evidence-bucket"
    assert settings.evidence_s3_endpoint_url == "https://objects.example.com"
    assert settings.evidence_s3_prefix == "mp"


def test_plain_http_endpoint_rejected_outside_localhost(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MP_EVIDENCE_S3_BUCKET", "b")
    monkeypatch.setenv("MP_EVIDENCE_S3_ACCESS_KEY_ID", "a")
    monkeypatch.setenv("MP_EVIDENCE_S3_SECRET_ACCESS_KEY", "s")
    monkeypatch.setenv("MP_EVIDENCE_S3_ENDPOINT_URL", "http://objects.example.com")
    with pytest.raises(ValueError, match="https://"):
        Settings()


# --- equivalence with the local adapter (port contract) --------------------------


def test_port_contract_matches_local_adapter(tmp_path: Path) -> None:
    from marketpulse.infrastructure.storage.local_evidence import LocalEvidenceStorage

    local = LocalEvidenceStorage(tmp_path)
    store = _make_store("http://127.0.0.1:1")
    content = b"same bytes"
    a = local.put(organization_id=ORG, kind="csv_upload", filename="f", content=content)
    # The S3 side is checked through the pure key generator + checksum so the
    # contract comparison needs no live endpoint.
    checksum = hashlib.sha256(content).hexdigest()
    key = store.generate_key(ORG, "csv_upload", checksum)
    assert a.checksum_sha256 == checksum
    assert a.size_bytes == len(content)
    assert re.match(r"^[0-9a-f-]{36}/csv_upload/\d{4}/\d{2}/", a.storage_key)
    assert key.startswith("evidence/")
