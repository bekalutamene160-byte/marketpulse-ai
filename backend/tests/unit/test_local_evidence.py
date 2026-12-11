"""Unit tests for the local ``EvidenceStorage`` adapter (blueprint 7.8)."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from marketpulse.infrastructure.storage.local_evidence import LocalEvidenceStorage


def test_put_and_read_roundtrip_with_checksum(tmp_path: Path) -> None:
    storage = LocalEvidenceStorage(tmp_path)
    org = "0123abcd-0000-4000-8000-000000000001"
    content = b"name,price\nA,1.00\n"
    stored = storage.put(
        organization_id=org, kind="csv_upload", filename="feed.csv", content=content
    )
    assert stored.size_bytes == len(content)
    assert stored.checksum_sha256 == hashlib.sha256(content).hexdigest()
    # The key matches the adapter's own namespace: org/kind/yyyy/mm/hash-uuid.
    parts = stored.storage_key.split("/")
    assert parts[0] == org and parts[1] == "csv_upload"
    assert storage.read(stored.storage_key) == content  # bytes survive exactly


def test_put_generates_unique_keys_for_identical_content(tmp_path: Path) -> None:
    storage = LocalEvidenceStorage(tmp_path)
    org = "0123abcd-0000-4000-8000-000000000001"
    first = storage.put(organization_id=org, kind="csv_upload", filename="a.csv", content=b"x")
    second = storage.put(organization_id=org, kind="csv_upload", filename="a.csv", content=b"x")
    assert first.storage_key != second.storage_key  # both uploads are kept (provenance)


@pytest.mark.parametrize(
    "bad_key",
    [
        "not-a-key",
        "../../etc/passwd",
        "0123abcd-0000-4000-8000-000000000001/../../secrets",
        "0123abcd-0000-4000-8000-000000000001/csv_upload/2026/11/short-key",
    ],
)
def test_read_rejects_keys_that_do_not_match_the_namespace(tmp_path: Path, bad_key: str) -> None:
    storage = LocalEvidenceStorage(tmp_path)
    with pytest.raises(ValueError):
        storage.read(bad_key)
