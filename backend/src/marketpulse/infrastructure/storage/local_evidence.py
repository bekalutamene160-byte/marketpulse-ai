"""Local filesystem ``EvidenceStorage`` adapter (blueprint 7.8, development).

Deployment swaps this for an S3-compatible adapter; the port is the contract.
Storage keys are GENERATED here — tenant/kind/date/checksum-prefix/uuid — and
never accepted from users. ``read`` still validates the key shape and resolves
it under the base directory, so even a corrupted metadata row cannot escape the
evidence root. Files are written once and never modified or deleted by the
application; retention is an explicit deployment concern (7.8).
"""

from __future__ import annotations

import hashlib
import re
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from marketpulse.application.ports.evidence import StoredEvidence

# <org-uuid>/<kind>/<yyyy>/<mm>/<checksum16>-<uuid32> — the shape ``put`` produces.
_KEY_SHAPE = re.compile(r"^[0-9a-f-]{36}/[a-z_]+/\d{4}/\d{2}/[0-9a-f]{16}-[0-9a-f]{32}$")


class LocalEvidenceStorage:
    """Append-only byte store rooted at one directory (dev/test; not multi-host)."""

    def __init__(self, base_dir: Path) -> None:
        self._base = base_dir

    def put(
        self, *, organization_id: uuid.UUID, kind: str, filename: str, content: bytes
    ) -> StoredEvidence:
        del filename  # the original name lives in evidence_items metadata, not the path
        checksum = hashlib.sha256(content).hexdigest()
        now = datetime.now(UTC)
        key = f"{organization_id}/{kind}/{now:%Y/%m}/{checksum[:16]}-{uuid.uuid4().hex}"
        path = self._path_for(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return StoredEvidence(storage_key=key, size_bytes=len(content), checksum_sha256=checksum)

    def read(self, storage_key: str) -> bytes:
        return self._path_for(storage_key).read_bytes()

    def _path_for(self, key: str) -> Path:
        if not _KEY_SHAPE.match(key):
            raise ValueError(f"invalid evidence storage key: {key!r}")
        path = (self._base / key).resolve()
        if not path.is_relative_to(self._base.resolve()):
            raise ValueError("evidence storage key escapes the evidence root")
        return path

    def prune_older_than(self, days: int, *, now: datetime | None = None) -> int:
        """Delete payload blobs strictly older than ``days`` (v8.2, §7.8).

        Retention was always a documented deployment concern; this makes it a
        one-setting operation. Only the raw payload files under the evidence
        root are removed — the database rows and the hash-chained audit journal
        (which reference these keys) are NEVER touched, so the audit trail
        remains complete; a pruned blob simply no longer has bytes on disk.
        Returns the number of files removed.
        """
        if days <= 0:
            return 0
        cutoff = (now or datetime.now(tz=UTC)) - timedelta(days=days)
        removed = 0
        if not self._base.exists():
            return 0
        for path in sorted(self._base.rglob("*")):
            if not path.is_file():
                continue
            try:
                mtime = datetime.fromtimestamp(path.stat().st_mtime, tz=UTC)
            except OSError:
                continue  # unreadable entry: leave it for the next pass
            if mtime < cutoff:
                try:
                    path.unlink()
                    removed += 1
                except OSError:
                    continue  # locked on Windows: retried on the next daily pass
        return removed
