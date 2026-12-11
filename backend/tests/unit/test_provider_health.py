"""Provider health ledger + endpoint tests (final directive §8.3)."""

from __future__ import annotations

from dataclasses import FrozenInstanceError

import pytest

import marketpulse.infrastructure.discovery.providers as providers_mod
from marketpulse.infrastructure.discovery import registry
from marketpulse.infrastructure.discovery.base import DiscoveryItem, DiscoveryRun
from marketpulse.infrastructure.discovery.registry import (
    _record_health,
    provider_health_snapshot,
)

#: Captured at import time, BEFORE any test mutates the module attribute.
_REAL_HTTP_GET = providers_mod.http_get


@pytest.fixture(autouse=True)
def _clean_ledger() -> None:
    registry._HEALTH.clear()


class TestLedger:
    def test_success_then_failure_marks_degraded(self) -> None:
        _record_health("reddit", "complaints", "ok", items=10, kept=8)
        _record_health("reddit", "complaints", "failed", "Reddit 403 blocked")
        rows = {row["provider"]: row for row in provider_health_snapshot()}
        reddit = rows["reddit"]
        assert reddit["state"] == "degraded"
        assert reddit["attempts"] == 2
        assert reddit["successes"] == 1
        assert reddit["failures"] == 1
        assert reddit["last_error_category"] == "blocked"
        assert reddit["last_items_kept"] == 8

    def test_never_succeeded_is_failing(self) -> None:
        _record_health("gdelt", "trends", "failed", "GDELT timed out")
        rows = {row["provider"]: row for row in provider_health_snapshot()}
        assert rows["gdelt"]["state"] == "failing"
        assert rows["gdelt"]["last_error_category"] == "timeout"

    def test_skip_is_not_a_failure(self) -> None:
        _record_health("wikipedia", "web", "skipped", "discovery disabled by configuration")
        rows = {row["provider"]: row for row in provider_health_snapshot()}
        wiki = rows["wikipedia"]
        assert wiki["state"] == "unknown"  # no real attempt was made
        assert wiki["skips"] == 1
        assert wiki["failures"] == 0
        assert wiki["success_rate"] is None

    def test_parse_errors_categorized(self) -> None:
        _record_health("gdelt", "trends", "failed", "GDELT returned unparseable JSON: boom")
        rows = {row["provider"]: row for row in provider_health_snapshot()}
        assert rows["gdelt"]["last_error_category"] == "parse_error"

    def test_run_discovery_records_real_outcomes(self) -> None:
        """run_discovery with failing providers writes the ledger honestly.

        The chain is pinned to a single provider (reddit) with a stubbed HTTP
        layer so the test never touches the network. v9.7.5: when the direct
        Reddit JSON call fails, the provider falls back to a site:reddit.com
        engine search — the ddgs stub keeps THAT path deterministic too, and
        the recorded detail keeps the original cause ("connection refused").
        """
        import sys
        from types import ModuleType

        import marketpulse.infrastructure.discovery.providers as providers_mod
        from marketpulse.config import Settings

        settings = Settings(_env_file=None, discovery_complaints_providers="reddit")

        def flaky(url: str, **kwargs: object) -> bytes:
            raise registry.ProviderUnavailable("connection refused")

        class _StubDDGS:
            def text(self, query: str, **kwargs: object):  # noqa: ANN001, ARG002
                return []

        stub_module = ModuleType("ddgs")
        stub_module.DDGS = _StubDDGS  # type: ignore[attr-defined]
        monkeypatcher = pytest.MonkeyPatch()
        monkeypatcher.setitem(sys.modules, "ddgs", stub_module)
        providers_mod.http_get = flaky  # type: ignore[assignment]
        try:
            run = registry.run_discovery(settings, "complaints", "laptop battery", limit=5)
        finally:
            providers_mod.http_get = _REAL_HTTP_GET  # type: ignore[assignment]
            monkeypatcher.undo()

        assert run.degraded
        rows = {row["provider"]: row for row in provider_health_snapshot()}
        reddit = rows.get("reddit")
        assert reddit is not None
        assert reddit["failures"] >= 1
        assert reddit["state"] == "failing"
        assert reddit["last_error_category"] == "unreachable"
        detail = str(reddit["last_error_detail"])
        assert "connection refused" in detail  # the direct cause stays visible

    def test_run_discovery_records_success_paths(self) -> None:
        import marketpulse.infrastructure.discovery.providers as providers_mod
        from marketpulse.config import Settings

        settings = Settings(_env_file=None, discovery_complaints_providers="reddit")
        good = (
            b'{"data": {"children": [{"data": {"title": "laptop battery drains", '
            b'"selftext": "my laptop battery drains fast", "permalink": "/r/x/1", '
            b'"subreddit": "laptops", "id": "abc", "created_utc": 1760000000.0, '
            b'"score": 5, "num_comments": 2}}]}}'
        )

        providers_mod.http_get = lambda url, **kw: good  # type: ignore[assignment]
        try:
            run = registry.run_discovery(settings, "complaints", "battery drains fast", limit=5)
        finally:
            providers_mod.http_get = _REAL_HTTP_GET  # type: ignore[assignment]

        assert not run.degraded, f"notes: {run.notes}"
        rows = {row["provider"]: row for row in provider_health_snapshot()}
        reddit = rows.get("reddit")
        assert reddit is not None and reddit["successes"] >= 1
        assert reddit["state"] == "ok"


class TestEndpoint:
    def test_endpoint_is_registered_on_the_api(self, make_app) -> None:
        """The route exists, is versioned under /api/v1, and requires a role."""
        from fastapi.testclient import TestClient

        app = make_app()
        client = TestClient(app)
        response = client.get("/api/v1/ops/provider-health")
        assert response.status_code in (401, 403)  # anonymous access refused

    def test_snapshot_shape_is_jsonable(self) -> None:
        _record_health("reddit", "complaints", "ok", items=4, kept=4)
        import json

        rows = provider_health_snapshot()
        payload = json.loads(json.dumps(rows))  # must round-trip through JSON
        assert payload[0]["provider"] == "reddit"
        assert payload[0]["state"] == "ok"
        assert payload[0]["success_rate"] == 1.0


class TestDiscoveryRunShape:
    def test_degraded_run_reports_notes_not_silence(self) -> None:
        run = DiscoveryRun(
            query="x",
            kind="web",
            items=(),
            served_by=None,
            attempted=("duckduckgo",),
            notes=("duckduckgo: returned no results for this query",),
        )
        assert run.degraded
        assert run.summary_note() and "duckduckgo" in (run.summary_note() or "")
        assert isinstance(run.items, tuple)
        assert isinstance(run.items, tuple) and len(run.items) == 0


def test_discovery_item_remains_frozen() -> None:
    item = DiscoveryItem(title="t", url="https://example.com", snippet="s", source_name="x")
    with pytest.raises(FrozenInstanceError):  # frozen dataclass: no mutation
        item.title = "changed"  # type: ignore[misc]
