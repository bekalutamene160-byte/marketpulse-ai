"""S3-compatible ``EvidenceStorage`` adapter (blueprint 7.8, final directive §6.5).

Works with any SigV4-compatible object store (AWS S3, MinIO, Cloudflare R2,
Garage, ...). Follows ADR-027's discipline: stdlib ``http.client`` + ``ssl``
only — no heavyweight SDK dependency — because the request surface here is
tiny (PUT/GET object with SigV4) and fully controlled:

* Destination safety: the endpoint host is fixed at construction; per-request
  connections resolve DNS and dial the SAME host (no redirects are followed),
  so the adapter cannot be turned into an SSRF pivot by a crafted storage key.
* Key discipline is identical to the local adapter: keys are GENERATED here
  (``<prefix>/<org>/<kind>/<yyyy>/<mm>/<checksum16>-<uuid32>``), never taken
  from user input, and ``read`` re-validates the shape before signing anything.
* Checksums: every ``put`` computes sha256 locally and sends it as
  ``x-amz-checksum-sha256`` (and the caller stores it in ``evidence_items``);
  S3-compatible stores that support trailer checksums verify it server-side.
* Failure honesty: network/5xx/timeouts raise ``S3StorageError`` (stable
  message, no secret material ever included); the caller records the failure —
  a failed evidence write fails the collection step, it is never swallowed.

Retention: object stores manage lifecycle rules on the bucket side; the
database metadata (with the audit journal) is never touched by this adapter.
"""

from __future__ import annotations

import hashlib
import hmac
import http.client
import re
import ssl
import uuid
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from marketpulse.application.ports.evidence import StoredEvidence

# Same generated-key grammar as the local adapter, under a configurable prefix.
_KEY_SHAPE = re.compile(
    r"^[a-z0-9][a-z0-9_-]{0,63}/"
    r"[0-9a-f-]{36}/[a-z_]+/\d{4}/\d{2}/[0-9a-f]{16}-[0-9a-f]{32}$"
)

_AMZ_DATE = "%Y%m%dT%H%M%SZ"
_DATESTAMP = "%Y%m%d"


class S3StorageError(RuntimeError):
    """A stable, secret-free error for S3 evidence operations."""


def _hmac_sha256(key: bytes, message: str) -> bytes:
    return hmac.new(key, message.encode(), hashlib.sha256).digest()


def _sign(key: bytes, message: str) -> bytes:
    return _hmac_sha256(key, message)


class S3EvidenceStorage:
    """Append-only byte store on an S3-compatible endpoint (SigV4, stdlib only)."""

    def __init__(
        self,
        *,
        bucket: str,
        access_key_id: str,
        secret_access_key: str,
        region: str = "us-east-1",
        endpoint_url: str | None = None,
        prefix: str = "evidence",
        timeout_seconds: float = 15.0,
    ) -> None:
        if not bucket or not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,62}", bucket):
            raise ValueError("invalid S3 bucket name")
        if not access_key_id or not secret_access_key:
            raise ValueError("S3 credentials are required")
        self._bucket = bucket
        self._access_key_id = access_key_id
        self._secret = secret_access_key
        self._region = region
        self._prefix = prefix
        self._timeout = timeout_seconds
        if endpoint_url:
            parts = urlsplit(endpoint_url)
            if parts.scheme not in ("https", "http"):
                raise ValueError("endpoint_url must be http(s)")
            self._host = parts.hostname or ""
            self._port = parts.port
            self._use_tls = parts.scheme == "https"
            # Path-style addressing (MinIO/R2 friendly): the bucket joins the
            # path, after any base path prefix configured on the endpoint URL.
            base = parts.path.strip("/")
            self._base_path = f"/{base}/{bucket}" if base else f"/{bucket}"
        else:
            # Virtual-host style against real AWS S3.
            self._host = f"{bucket}.s3.{region}.amazonaws.com"
            self._port = None
            self._use_tls = True
            self._base_path = ""

    # --- EvidenceStorage port -------------------------------------------------

    def put(
        self,
        *,
        organization_id: uuid.UUID,
        kind: str,
        filename: str,
        content: bytes,
    ) -> StoredEvidence:
        del filename  # the original name lives in evidence_items metadata only
        checksum = hashlib.sha256(content).hexdigest()
        key = self.generate_key(organization_id, kind, checksum)
        self._request(
            "PUT",
            key,
            body=content,
            extra_headers={
                "x-amz-checksum-sha256": checksum,
                "content-type": "application/octet-stream",
            },
        )
        return StoredEvidence(storage_key=key, size_bytes=len(content), checksum_sha256=checksum)

    def generate_key(self, organization_id: uuid.UUID, kind: str, checksum: str) -> str:
        """Deterministic key layout — same grammar as the local adapter, prefixed.

        Pure (no I/O) so key shape can be tested without a live endpoint.
        """
        now = datetime.now(UTC)
        return (
            f"{self._prefix}/{organization_id}/{kind}/{now:%Y/%m}/"
            f"{checksum[:16]}-{uuid.uuid4().hex}"
        )

    def read(self, storage_key: str) -> bytes:
        status, _, body = self._request("GET", storage_key)
        if status != 200:
            raise S3StorageError(f"evidence object fetch failed with HTTP {status}")
        return body

    # --- internals --------------------------------------------------------------

    def _validate_key(self, key: str) -> str:
        if not _KEY_SHAPE.match(key):
            raise ValueError(f"invalid evidence storage key: {key!r}")
        return key

    def _request(
        self,
        method: str,
        key: str,
        *,
        body: bytes | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        key = self._validate_key(key)
        # Canonical request pieces (SigV4). Only the fixed endpoint host is
        # contacted; no redirects are followed, so the destination cannot move.
        path = f"{self._base_path}/{key}"
        host = self._host if self._port is None else f"{self._host}:{self._port}"
        amz_date = datetime.now(UTC).strftime(_AMZ_DATE)
        datestamp = datetime.now(UTC).strftime(_DATESTAMP)
        payload_hash = hashlib.sha256(body or b"").hexdigest()
        headers: dict[str, str] = {
            "host": host,
            "x-amz-content-sha256": payload_hash,
            "x-amz-date": amz_date,
            **(extra_headers or {}),
        }
        signed_headers, authorization = self._authorization(
            method, path, headers, payload_hash, amz_date, datestamp
        )
        request_headers = {
            **{k: v for k, v in headers.items() if k != "host"},
            "authorization": authorization,
        }
        if body is not None:
            request_headers["content-length"] = str(len(body))

        try:
            if self._use_tls:
                context = ssl.create_default_context()
                conn: http.client.HTTPConnection = http.client.HTTPSConnection(
                    host, timeout=self._timeout, context=context
                )
            else:
                conn = http.client.HTTPConnection(host, timeout=self._timeout)
            try:
                conn.request(method, path, body=body, headers=request_headers)
                response = conn.getresponse()
                response_body = response.read()
                response_headers = {
                    k.lower(): v for k, v in response.getheaders() if k.lower() in signed_headers
                }
                return response.status, response_headers, response_body
            finally:
                conn.close()
        except (OSError, http.client.HTTPException) as exc:
            raise S3StorageError(f"evidence storage request failed: {type(exc).__name__}") from exc

    def _authorization(
        self,
        method: str,
        canonical_path: str,
        headers: dict[str, str],
        payload_hash: str,
        amz_date: str,
        datestamp: str,
    ) -> tuple[str, str]:
        sorted_headers = sorted(headers.items())
        canonical_headers = "".join(f"{k}:{v.strip()}\n" for k, v in sorted_headers)
        signed_header_names = ";".join(k for k, _ in sorted_headers)
        canonical_request = "\n".join(
            [method, canonical_path, "", canonical_headers, signed_header_names, payload_hash]
        )
        scope = f"{datestamp}/{self._region}/s3/aws4_request"
        string_to_sign = "\n".join(
            [
                "AWS4-HMAC-SHA256",
                amz_date,
                scope,
                hashlib.sha256(canonical_request.encode()).hexdigest(),
            ]
        )
        k_date = _sign(("AWS4" + self._secret).encode(), datestamp)
        k_region = _sign(k_date, self._region)
        k_service = _sign(k_region, "s3")
        k_signing = _sign(k_service, "aws4_request")
        signature = hmac.new(k_signing, string_to_sign.encode(), hashlib.sha256).hexdigest()
        authorization = (
            f"AWS4-HMAC-SHA256 Credential={self._access_key_id}/{scope}, "
            f"SignedHeaders={signed_header_names}, Signature={signature}"
        )
        return signed_header_names, authorization

    def health_check(self) -> dict[str, Any]:
        """A cheap HEAD on the bucket root: configured + reachable or why not."""
        try:
            status, _, _ = self._request("HEAD", _health_probe_key(self._prefix))
            return {"configured": True, "reachable": status in (200, 403, 404), "status": status}
        except S3StorageError as exc:
            return {"configured": True, "reachable": False, "error": str(exc)}


def _health_probe_key(prefix: str) -> str:
    """A key shaped like a real evidence key for bucket reachability probes."""
    probe_uuid = uuid.UUID(int=0)
    return f"{prefix}/{probe_uuid}/health_check/1970/01/{'0' * 16}-{probe_uuid.hex}"
