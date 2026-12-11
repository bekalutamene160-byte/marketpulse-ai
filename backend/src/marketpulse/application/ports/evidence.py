"""The ``EvidenceStorage`` port (blueprint 7.8): where raw artifacts live.

Large raw material — the uploaded CSV now, fetched pages and screenshots in
Phase 6 — must NOT sit in ordinary relational rows. Postgres keeps only metadata
(``evidence_items``); this port owns the bytes: a local-filesystem adapter for
development and an S3-compatible adapter for deployment. Storage keys are
generated INSIDE adapters, never taken from user input, so path traversal has no
entry point; adapters still validate keys on read (defense in depth).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@dataclass(frozen=True, slots=True)
class StoredEvidence:
    """What ``put`` returns: the server-generated storage reference."""

    storage_key: str
    size_bytes: int
    checksum_sha256: str


@runtime_checkable
class EvidenceStorage(Protocol):
    """Binary storage for raw evidence (blueprint 7.8). Append-only by contract."""

    def put(
        self, *, organization_id: uuid.UUID, kind: str, filename: str, content: bytes
    ) -> StoredEvidence: ...

    def read(self, storage_key: str) -> bytes: ...
