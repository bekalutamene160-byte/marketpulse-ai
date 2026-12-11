"""v8.2 gates: the connection circuit, the discovery registry, evidence retention.

Each test pins a behavior the owner's real outage demanded:

- the circuit answers fast when the database is unreachable and recovers by
  itself (no more 12-77 s hangs);
- the discovery chains degrade honestly and cache (free APIs flake, the UI
  must not);
- evidence retention prunes payload blobs only (the audit journal survives).
"""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from marketpulse.config import Settings
from marketpulse.infrastructure.db.circuit import ConnectionCircuit
from marketpulse.infrastructure.discovery.base import (
    DiscoveryItem,
    DiscoveryRun,
    ProviderUnavailable,
)
from marketpulse.infrastructure.discovery.registry import run_discovery
from marketpulse.infrastructure.storage.local_evidence import LocalEvidenceStorage


class FakeClock:
    """Deterministic monotonic clock for circuit timing tests."""

    def __init__(self) -> None:
        self._now = 0.0
        self._lock = threading.Lock()

    def __call__(self) -> float:
        with self._lock:
            return self._now

    def advance(self, seconds: float) -> None:
        with self._lock:
            self._now += seconds


class TestConnectionCircuit:
    def test_open_circuit_blocks_attempts_until_cooldown(self) -> None:
        clock = FakeClock()
        circuit = ConnectionCircuit(cooldown_seconds=15.0, clock=clock)
        assert circuit.allow_attempt() is True  # starts closed
        circuit.record_failure("ConnectionTimeout")

        # Immediately after a failure: no attempts at all.
        assert circuit.allow_attempt() is False
        assert circuit.is_open() is True
        retry = circuit.seconds_until_probe()
        assert 0.0 < retry <= 15.0

        # After the cooldown exactly ONE probe passes.
        clock.advance(16.0)
        assert circuit.allow_attempt() is True
        # The probe slot is taken: concurrent callers still fail fast.
        assert circuit.allow_attempt() is False

    def test_successful_probe_closes_the_circuit(self) -> None:
        clock = FakeClock()
        circuit = ConnectionCircuit(cooldown_seconds=15.0, clock=clock)
        circuit.record_failure("OperationalError")
        clock.advance(16.0)
        assert circuit.allow_attempt() is True
        circuit.record_success()
        assert circuit.is_open() is False
        assert circuit.allow_attempt() is True  # fully closed again
        assert circuit.snapshot()["consecutive_failures"] == 0

    def test_failed_probe_reopens_for_another_cooldown(self) -> None:
        clock = FakeClock()
        circuit = ConnectionCircuit(cooldown_seconds=15.0, clock=clock)
        circuit.record_failure("ConnectionTimeout")
        clock.advance(16.0)
        assert circuit.allow_attempt() is True  # the probe
        circuit.record_failure("ConnectionTimeout")
        assert circuit.allow_attempt() is False  # re-opened immediately
        assert circuit.seconds_until_probe() > 0.0

    def test_snapshot_is_plain_language(self) -> None:
        circuit = ConnectionCircuit()
        circuit.record_failure("ConnectionTimeout")
        snap: dict[str, Any] = circuit.snapshot()
        assert snap["state"] == "open"
        assert snap["consecutive_failures"] == 1
        assert snap["retry_in_seconds"] >= 0.0
        assert snap["last_error"] == "ConnectionTimeout"


class _FakeProvider:
    def __init__(
        self, name: str, items: list[DiscoveryItem] | None, error: str | None = None
    ) -> None:
        self.name = name
        self._items = items
        self._error = error
        self.calls = 0

    def fetch(self, query: str, *, limit: int, geography: str) -> list[DiscoveryItem]:
        self.calls += 1
        if self._error is not None:
            raise ProviderUnavailable(self._error)
        return self._items or []


@pytest.fixture()
def registry_settings(monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.setenv("MP_DISCOVERY_ENABLED", "true")
    monkeypatch.setenv("MP_DISCOVERY_WEB_PROVIDERS", "primary,secondary")
    monkeypatch.setenv("MP_DISCOVERY_CACHE_SECONDS", "600")
    return Settings(_env_file=None, environment="test", log_level="WARNING")


class TestDiscoveryRegistry:
    def _run(self, settings: Settings, kind: str, query: str) -> DiscoveryRun:
        return run_discovery(
            settings, kind, query, limit=5, clock=time.monotonic, sleep=lambda _: None
        )

    def test_all_configured_providers_are_queried_even_when_first_answers(
        self, registry_settings: Settings, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import marketpulse.infrastructure.discovery.registry as reg

        primary = _FakeProvider(
            "primary",
            [
                DiscoveryItem(
                    title="A", url="https://primary.example/a", snippet="", source_name="P"
                )
            ],
        )
        secondary = _FakeProvider("secondary", [])
        monkeypatch.setattr(
            reg,
            "_PROVIDER_CLASSES",
            {"primary": lambda **kw: primary, "secondary": lambda **kw: secondary},
        )
        run = self._run(registry_settings, "web", "query one")
        assert run.served_by == "primary"
        assert len(run.items) == 1
        assert secondary.calls == 1  # healthy empty providers do not suppress later sources
        assert run.attempted == ("primary", "secondary")
        assert any("secondary: returned no results" in note for note in run.notes)

    def test_results_without_public_http_citations_are_excluded(
        self, registry_settings: Settings, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import marketpulse.infrastructure.discovery.registry as reg

        provider = _FakeProvider(
            "primary",
            [
                DiscoveryItem(
                    title="Citable story",
                    url="https://source.example/story",
                    snippet="query",
                    source_name="P",
                ),
                DiscoveryItem(
                    title="Uncitable story",
                    url="javascript:alert(1)",
                    snippet="query",
                    source_name="P",
                ),
            ],
        )
        monkeypatch.setattr(
            reg,
            "_PROVIDER_CLASSES",
            {
                "primary": lambda **kw: provider,
                "secondary": lambda **kw: _FakeProvider("secondary", []),
            },
        )
        run = self._run(registry_settings, "web", "query citable")
        assert [item.url for item in run.items] == ["https://source.example/story"]
        assert any(
            "excluded 1 result(s) without a usable public HTTP(S) citation URL" in note
            for note in run.notes
        )

    def test_successful_provider_results_are_merged_and_deduplicated(
        self, registry_settings: Settings, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import marketpulse.infrastructure.discovery.registry as reg

        primary = _FakeProvider(
            "primary",
            [
                DiscoveryItem(
                    title="Same story",
                    url="https://example.test/a",
                    snippet="query",
                    source_name="P",
                ),
            ],
        )
        secondary = _FakeProvider(
            "secondary",
            [
                DiscoveryItem(
                    title="Same story duplicate",
                    url="https://example.test/a",
                    snippet="query",
                    source_name="S",
                ),
                DiscoveryItem(
                    title="Another story",
                    url="https://example.test/b",
                    snippet="query",
                    source_name="S",
                ),
            ],
        )
        monkeypatch.setattr(
            reg,
            "_PROVIDER_CLASSES",
            {"primary": lambda **kw: primary, "secondary": lambda **kw: secondary},
        )
        run = self._run(registry_settings, "web", "query topic")
        assert run.served_by == "primary, secondary"
        assert [item.url for item in run.items] == [
            "https://example.test/a",
            "https://example.test/b",
        ]
        assert primary.calls == secondary.calls == 1

    def test_fallback_after_provider_failure(
        self, registry_settings: Settings, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import marketpulse.infrastructure.discovery.registry as reg

        primary = _FakeProvider("primary", None, error="HTTP 429")
        secondary = _FakeProvider(
            "secondary",
            [
                DiscoveryItem(
                    title="B", url="https://secondary.example/b", snippet="", source_name="S"
                )
            ],
        )
        monkeypatch.setattr(
            reg,
            "_PROVIDER_CLASSES",
            {"primary": lambda **kw: primary, "secondary": lambda **kw: secondary},
        )
        run = self._run(registry_settings, "web", "query two")
        assert run.served_by == "secondary"
        assert (
            "primary (query 'query two'): HTTP 429" in run.notes
        )  # v8.3: notes carry the exact query

    def test_full_degradation_is_honest_and_cached_briefly(
        self, registry_settings: Settings, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import marketpulse.infrastructure.discovery.registry as reg

        primary = _FakeProvider("primary", None, error="timeout")
        secondary = _FakeProvider("secondary", None, error="blocked")
        monkeypatch.setattr(
            reg,
            "_PROVIDER_CLASSES",
            {"primary": lambda **kw: primary, "secondary": lambda **kw: secondary},
        )
        run = self._run(registry_settings, "web", "query three")
        assert run.degraded is True
        assert run.served_by is None
        assert len(run.notes) == 2
        # The degraded result is cached briefly: an immediate repeat makes NO calls.
        calls_before = primary.calls + secondary.calls
        run2 = self._run(registry_settings, "web", "query three")
        assert run2.degraded is True
        assert primary.calls + secondary.calls == calls_before

    def test_disabled_discovery_answers_without_calls(
        self, registry_settings: Settings, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import marketpulse.infrastructure.discovery.registry as reg

        primary = _FakeProvider("primary", [])
        monkeypatch.setattr(reg, "_PROVIDER_CLASSES", {"primary": lambda **kw: primary})
        registry_settings.discovery_enabled = False
        run = self._run(registry_settings, "web", "query four")
        assert run.degraded is True
        assert primary.calls == 0
        assert "disabled" in run.notes[0]


class TestEvidenceRetention:
    def _make_files(self, tmp_path: Path, ages_days: list[int]) -> list[Path]:
        files: list[Path] = []
        for age in ages_days:
            target = tmp_path / "2026" / "11" / f"blob-{age}.bin"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"x")
            stamp = (datetime.now(tz=UTC) - timedelta(days=age)).timestamp()
            import os

            os.utime(target, (stamp, stamp))
            files.append(target)
        return files

    def test_prune_removes_only_old_blobs(self, tmp_path: Path) -> None:
        old_file, fresh_file = self._make_files(tmp_path, [30, 1])
        storage = LocalEvidenceStorage(tmp_path)
        removed = storage.prune_older_than(7)
        assert removed == 1
        assert old_file.exists() is False
        assert fresh_file.exists() is True

    def test_zero_days_keeps_everything(self, tmp_path: Path) -> None:
        (blob,) = self._make_files(tmp_path, [3650])
        removed = LocalEvidenceStorage(tmp_path).prune_older_than(0)
        assert removed == 0
        assert blob.exists() is True

    def test_missing_dir_is_a_noop(self, tmp_path: Path) -> None:
        removed = LocalEvidenceStorage(tmp_path / "never-created").prune_older_than(7)
        assert removed == 0
