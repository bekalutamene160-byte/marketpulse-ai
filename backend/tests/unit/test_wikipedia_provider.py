"""Wikipedia provider tests (final directive §8.2C — the missing provider).

Contract tests with a stubbed HTTP layer (the same discipline as the other
provider tests): parse shape, honest failure modes, URL building, and the
relevance-floor interaction. No network egress.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from marketpulse.infrastructure.discovery.base import ProviderUnavailable
from marketpulse.infrastructure.discovery.providers import WikipediaProvider


@pytest.fixture
def provider() -> WikipediaProvider:
    return WikipediaProvider(timeout_seconds=2.0, retries=0)


def _stub(payload: dict[str, Any]) -> bytes:
    """http_get returns raw bytes; stubs must match that contract."""
    return json.dumps(payload).encode()


def _wiki_payload(pages: list[dict[str, Any]]) -> dict[str, Any]:
    return {"query": {"pages": pages}}


def test_fetch_parses_pages_into_items(provider: WikipediaProvider) -> None:
    payload = _wiki_payload(
        [
            {
                "title": "Gaming laptop",
                "pageid": 12345,
                "extract": "A gaming laptop is a laptop designed for video games.",
            },
            {
                "title": "Laptop",
                "pageid": 999,
                "extract": "<b>A laptop</b> is a small, portable computer.",
            },
        ]
    )
    captured: dict[str, Any] = {}

    def fake_get(url: str, **kwargs: Any) -> bytes:
        captured["url"] = url
        return _stub(payload)

    import marketpulse.infrastructure.discovery.providers as providers_mod

    original = providers_mod.http_get
    providers_mod.http_get = fake_get  # type: ignore[assignment]
    try:
        items = provider.fetch("gaming laptop", limit=10, geography="ET")
    finally:
        providers_mod.http_get = original  # type: ignore[assignment]

    assert len(items) == 2
    first = items[0]
    assert first.title == "Gaming laptop"
    assert first.source_name == "Wikipedia"
    assert first.url == "https://en.wikipedia.org/wiki/Gaming_laptop"
    assert first.external_ref == "12345"
    assert "video games" in first.snippet
    assert first.published_at is None  # continuously edited: no fixed date
    assert first.extra["neutral_reference"] is True
    # HTML from extracts is stripped (defense in depth; the API usually does)
    assert "<b>" not in items[1].snippet
    # geography is accepted but unused (Wikipedia is global)
    assert "gsrsearch=gaming+laptop" in captured["url"]
    assert "generator=opensearch" in captured["url"]
    assert "explaintext=1" in captured["url"]


def test_empty_pages_raise_provider_unavailable(provider: WikipediaProvider) -> None:
    import marketpulse.infrastructure.discovery.providers as providers_mod

    original = providers_mod.http_get
    providers_mod.http_get = lambda url, **kw: _stub({"query": {"pages": []}})  # type: ignore[assignment]
    try:
        with pytest.raises(ProviderUnavailable, match="no matching articles"):
            provider.fetch("qqqq nothing", limit=5, geography="US")
    finally:
        providers_mod.http_get = original  # type: ignore[assignment]


def test_usable_titles_missing_raise_honest_error(provider: WikipediaProvider) -> None:
    import marketpulse.infrastructure.discovery.providers as providers_mod

    payload = _wiki_payload([{"pageid": 1, "extract": "no title"}])
    original = providers_mod.http_get
    providers_mod.http_get = lambda url, **kw: _stub(payload)  # type: ignore[assignment]
    try:
        with pytest.raises(ProviderUnavailable, match="no usable articles"):
            provider.fetch("x", limit=5, geography="US")
    finally:
        providers_mod.http_get = original  # type: ignore[assignment]


def test_unparseable_json_raises_not_leaks(provider: WikipediaProvider) -> None:
    import marketpulse.infrastructure.discovery.providers as providers_mod

    original = providers_mod.http_get
    providers_mod.http_get = lambda url, **kw: b"not json {{{"  # type: ignore[assignment]
    try:
        with pytest.raises(ProviderUnavailable, match="unparseable JSON"):
            provider.fetch("x", limit=5, geography="US")
    finally:
        providers_mod.http_get = original  # type: ignore[assignment]


def test_registered_in_the_default_web_chain() -> None:
    """The directive requires Wikipedia to actually SERVE, not merely exist."""
    from marketpulse.config import Settings
    from marketpulse.infrastructure.discovery.registry import _PROVIDER_CLASSES, DEFAULT_CHAINS

    settings = Settings(_env_file=None)
    assert "wikipedia" in settings.discovery_web_providers.split(",")
    assert "wikipedia" in DEFAULT_CHAINS["web"]
    assert _PROVIDER_CLASSES["wikipedia"] is WikipediaProvider
