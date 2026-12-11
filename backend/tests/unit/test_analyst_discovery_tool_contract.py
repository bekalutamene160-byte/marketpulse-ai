"""The analyst's public discovery tools must satisfy the gateway contract and cite exact URLs."""

from __future__ import annotations

from datetime import UTC, date
from types import SimpleNamespace

from marketpulse.infrastructure.db.analyst_tool_catalog import SqlAlchemyAnalystToolCatalog
from marketpulse.infrastructure.discovery.base import DiscoveryItem, DiscoveryRun


def test_public_discovery_tools_return_gateway_contract_and_exact_source_links(monkeypatch) -> None:
    import marketpulse.infrastructure.db.analyst_tool_catalog as catalog_module

    item = DiscoveryItem(
        title="Laptop battery discussion",
        url="https://forum.example/thread/42",
        snippet="Users discuss battery life.",
        source_name="Example Forum",
        published_at=date(2026, 11, 25),
        external_ref="thread-42",
    )
    run = DiscoveryRun(
        query="laptop battery",
        kind="web",
        items=(item,),
        served_by="test-provider",
        attempted=("test-provider",),
        notes=(),
    )
    monkeypatch.setattr(catalog_module, "run_discovery", lambda *args, **kwargs: run)
    catalog = SqlAlchemyAnalystToolCatalog.__new__(SqlAlchemyAnalystToolCatalog)
    catalog._settings = SimpleNamespace()
    catalog._session = None
    catalog._reports = None

    for tool_name in ("search_web", "search_complaints", "search_trend_news"):
        output = catalog.execute(__import__("uuid").uuid4(), tool_name, {"query": "laptop battery"})
        assert isinstance(output.get("results"), list)
        assert isinstance(output.get("citations"), list)
        assert isinstance(output.get("limitations"), str) and output["limitations"]
        assert output["citations"][0]["url"] == "https://forum.example/thread/42"


def test_feedback_theme_citations_resolve_to_underlying_feedback_urls() -> None:
    from datetime import datetime
    from types import SimpleNamespace
    from uuid import uuid4

    theme_id = uuid4()
    feedback_id = uuid4()
    theme = SimpleNamespace(
        id=theme_id,
        theme="battery life",
        category_slug="laptops",
        stance="negative",
        sample_size=4,
        evidence_item_ids=[str(feedback_id)],
        created_at=datetime(2026, 11, 25, tzinfo=UTC),
    )
    feedback = SimpleNamespace(
        id=feedback_id,
        source_name="Example forum",
        source_url="https://forum.example/thread/88",
        published_at=date(2026, 11, 24),
    )

    class _Rows:
        def __init__(self, rows):
            self._rows = rows

        def scalars(self):
            return self

        def all(self):
            return self._rows

    class _Session:
        def __init__(self):
            self._calls = 0

        def execute(self, _statement):
            self._calls += 1
            return _Rows([theme] if self._calls == 1 else [feedback])

    catalog = SqlAlchemyAnalystToolCatalog.__new__(SqlAlchemyAnalystToolCatalog)
    catalog._session = _Session()
    output = catalog._tool_analyze_customer_feedback(uuid4(), {"category_slug": "laptops"})
    feedback_citation = next(
        citation for citation in output["citations"] if citation["entity_type"] == "feedback_item"
    )
    assert feedback_citation["entity_id"] == str(feedback_id)
    assert feedback_citation["url"] == "https://forum.example/thread/88"
    assert catalog._session._calls == 2  # one theme query + one batched evidence query


def test_list_competitors_returns_lifecycle_and_category_coverage() -> None:
    from datetime import datetime
    from uuid import uuid4

    competitor_id = uuid4()
    competitor = SimpleNamespace(
        id=competitor_id,
        name="Lenovo Store",
        canonical_url="https://lenovo.example/",
        market="Addis Ababa",
        lifecycle="monitored",
        classification="direct",
        origin="manual",
        verified_at=datetime(2026, 11, 25, tzinfo=UTC),
        updated_at=datetime(2026, 11, 26, tzinfo=UTC),
    )
    coverage = SimpleNamespace(
        competitor_id=competitor_id,
        category_slug="laptops",
        status="verified",
        confidence="0.9",
        verified_at=datetime(2026, 11, 25, tzinfo=UTC),
    )

    class _Rows:
        def __init__(self, rows):
            self._rows = rows

        def scalars(self):
            return self

        def all(self):
            return self._rows

    class _Session:
        def __init__(self):
            self._calls = 0

        def execute(self, _statement):
            self._calls += 1
            return _Rows([competitor] if self._calls == 1 else [coverage])

    catalog = SqlAlchemyAnalystToolCatalog.__new__(SqlAlchemyAnalystToolCatalog)
    catalog._session = _Session()
    output = catalog._tool_list_competitors(uuid4(), {})

    assert output["results"][0]["label"] == "Lenovo Store"
    assert output["results"][0]["lifecycle"] == "monitored"
    assert output["results"][0]["category_coverage"][0]["category_slug"] == "laptops"
    assert output["citations"][0]["entity_id"] == str(competitor_id)
    assert "does not prove product-level" in output["limitations"]
