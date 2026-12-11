"""Phase 15 / v9.2: owner-requested fixes proven at the unit layer.

1. Provider LINKS — GDELT weekly buckets carry a real, working source link
   (the DOC artlist page for that week; the owner's report: "the link that is
   generated in global trend is not working"), and Google News redirect links
   are resolved to the publisher URL with a bounded budget (unresolvable ones
   keep the original — discovery never fails because Google's redirector did).
2. Chains + engines — the complaints chain includes ddgs (Reddit 403s left
   Hacker News alone serving customer voice), and the ddgs engine default
   lists only engines ddgs 9.16.1 ships ENABLED (google/bing/yandex are
   disabled upstream — observed live as "backends do not exist or are
   disabled").
3. Deletes — trend/feedback/analyst-conversation deletes are org-scoped,
   audited, and 404 honestly for foreign rows (owner request).
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from marketpulse.application.services.analyst import AnalystService
from marketpulse.application.services.trends import FeedbackService, TrendsService
from marketpulse.config import Settings
from marketpulse.core.errors import AppError
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.audit import AuditAction
from marketpulse.infrastructure.discovery import providers
from marketpulse.infrastructure.discovery.base import DiscoveryItem
from marketpulse.infrastructure.discovery.registry import DEFAULT_CHAINS
from tests.fakes import (
    FakeAuditForTrends,
    FakeClock,
    FakeConversationRepository,
    FakeFeedbackItemRepository,
    FakeTrendRepository,
)

T0 = datetime(2026, 11, 25, 12, 0, 0, tzinfo=UTC)
TODAY = date(2026, 11, 25)
ORG = uuid.uuid4()
USER = uuid.uuid4()
CTX = TenantContext(organization_id=ORG, user_id=USER)


# --- 1. links -----------------------------------------------------------------
class TestGoogleNewsRedirectResolution:
    def _items(self, links: list[str]) -> list[DiscoveryItem]:
        return [
            DiscoveryItem(
                title=f"story {index}",
                url=link,
                snippet="s",
                source_name="Google News",
                published_at=None,
                external_ref=link,
            )
            for index, link in enumerate(links)
        ]

    def test_resolved_links_upgrade_url_and_ref(self, monkeypatch: pytest.MonkeyPatch) -> None:
        redirect = "https://news.google.com/rss/articles/CBMiabc?oc=5"
        publisher = "https://example.com/news/laptop-prices"
        monkeypatch.setattr(
            providers, "_resolve_redirect", lambda link: publisher if link == redirect else None
        )
        items = providers._resolve_google_news_redirects(self._items([redirect]))
        assert items[0].url == publisher
        assert items[0].external_ref == publisher

    def test_redirect_resolution_is_bounded_to_one_parallel_batch(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls: list[str] = []
        monkeypatch.setattr(providers, "_REDIRECT_MAX_PARALLEL", 3)
        monkeypatch.setattr(
            providers,
            "_resolve_redirect",
            lambda link: calls.append(link) or "https://publisher.example/story",
        )
        links = [f"https://news.google.com/rss/articles/story-{index}" for index in range(8)]
        items = providers._resolve_google_news_redirects(self._items(links))
        assert len(calls) == 3
        assert sum(item.url.startswith("https://publisher.example/") for item in items) == 3
        assert sum(item.url.startswith("https://news.google.com/") for item in items) == 5

    def test_unresolvable_link_keeps_original(self, monkeypatch: pytest.MonkeyPatch) -> None:
        redirect = "https://news.google.com/rss/articles/CBMiabc?oc=5"
        monkeypatch.setattr(providers, "_resolve_redirect", lambda link: None)
        items = providers._resolve_google_news_redirects(self._items([redirect]))
        assert items[0].url == redirect
        assert items[0].external_ref == redirect

    def test_non_google_links_are_untouched(self, monkeypatch: pytest.MonkeyPatch) -> None:
        called = {"count": 0}

        def _boom(link: str) -> str | None:
            called["count"] += 1
            return "https://should-not-happen.example"

        monkeypatch.setattr(providers, "_resolve_redirect", _boom)
        direct = "https://jiji.et/phones"
        items = providers._resolve_google_news_redirects(self._items([direct]))
        assert called["count"] == 0
        assert items[0].url == direct

    def test_resolver_failure_never_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def _explode(link: str) -> str | None:
            raise RuntimeError("boom")

        monkeypatch.setattr(providers, "_resolve_redirect", _explode)
        items = providers._resolve_google_news_redirects(
            self._items(["https://news.google.com/rss/articles/x"])
        )
        assert len(items) == 1 and items[0].external_ref == "https://news.google.com/rss/articles/x"


class TestGoogleNewsWeeklyCitations:
    def test_weekly_bucket_carries_publisher_links(self, monkeypatch: pytest.MonkeyPatch) -> None:
        today = date.today()
        week_start = today - timedelta(days=today.weekday())
        article_a = DiscoveryItem(
            title="Laptop launch coverage",
            url="https://publisher.example/laptop-launch",
            snippet="new laptop launch",
            source_name="Google News",
            published_at=week_start + timedelta(days=1),
        )
        article_b = DiscoveryItem(
            title="Laptop review",
            url="https://review.example/laptop-review",
            snippet="laptop review",
            source_name="Google News",
            published_at=week_start + timedelta(days=2),
        )
        provider = providers.GoogleNewsProvider(kind="trends")
        monkeypatch.setattr(provider, "_fetch_articles", lambda *a, **k: [article_a, article_b])
        rows = provider.weekly_coverage("laptops", geography="US", weeks=1)
        assert len(rows) == 1
        assert rows[0].url == article_a.url
        assert rows[0].extra["sample_size"] == 2
        assert rows[0].extra["sample_unit"] == "matching indexed articles"
        assert [entry["url"] for entry in rows[0].extra["article_links"]] == [
            article_a.url,
            article_b.url,
        ]
        assert [entry["snippet"] for entry in rows[0].extra["article_links"]] == [
            "new laptop launch",
            "laptop review",
        ]


class TestGdeltBucketLinks:
    def test_every_bucket_carries_a_working_artlist_link(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        canned = json.dumps(
            {
                "timeline": [
                    {
                        "data": [
                            {"date": "2026-11-02T00:00:00Z", "value": 10.0},
                            {"date": "2026-11-03T00:00:00Z", "value": 14.0},
                            {"date": "2026-11-09T00:00:00Z", "value": 22.0},
                        ]
                    }
                ]
            }
        ).encode()
        monkeypatch.setattr(providers, "http_get", lambda *a, **k: canned, raising=True)
        gdelt = providers.GDELTProvider()
        items = gdelt.fetch("laptop", limit=8, geography="US")
        assert items, "the canned timeline must yield weekly buckets"
        for item in items:
            assert item.url is not None
            assert item.url.startswith("https://api.gdeltproject.org/api/v2/doc/doc?")
            assert "mode=artlist" in item.url and "format=html" in item.url
            # the link points at THAT bucket's week window
            assert f"startdatetime={item.published_at:%Y%m%d}000000" in item.url


# --- 2. chains + engines ------------------------------------------------------
class TestChainsAndEngines:
    def test_complaints_chain_leads_with_google_news(self) -> None:
        # v9.7.2: google_news first — the live 01:09 session collapsed the old
        # reddit,duckduckgo,hackernews chain to Hacker News alone (reddit 403 +
        # ddgs failure), which served customer voice with global tech chatter.
        assert DEFAULT_CHAINS["complaints"] == ("google_news", "reddit", "duckduckgo", "hackernews")

    def test_ddgs_engine_default_lists_only_enabled_engines(self) -> None:
        from ddgs.engines import ENGINES  # the live engine registry

        settings = Settings(_env_file=None, environment="test", database_url=None, redis_url=None)
        engines = [name.strip() for name in settings.discovery_ddgs_engines.split(",")]
        assert engines, "the engine list must not be empty"
        for name in engines:
            assert name in ENGINES.get("text", {}), f"{name} is not an enabled ddgs text engine"

    def test_keepalive_default_is_on_and_bounded(self) -> None:
        settings = Settings(_env_file=None, environment="test", database_url=None, redis_url=None)
        assert settings.db_keepalive_seconds == 60


# --- 3. deletes ---------------------------------------------------------------
def _trend_snapshot(**overrides):  # noqa: ANN003 - test helper
    from marketpulse.domain.trends import TrendSnapshot

    values = {
        "id": uuid.uuid4(),
        "organization_id": ORG,
        "topic": "ultrabook laptops",
        "geography": "US",
        "period_start": TODAY - timedelta(days=7),
        "period_end": TODAY,
        "source_name": "GDELT",
        "source_url": None,
        "measure": "news_coverage",
        "unit": "articles/week",
        "value": Decimal("12.5"),
        "methodology": "Weekly aggregation.",
        "limitations": "Coverage volume is not demand.",
        "sample_metadata": None,
        "is_small_sample": False,
        "collected_at": T0,
        "created_at": T0,
    }
    values.update(overrides)
    return TrendSnapshot(**values)


class TestTrendAndFeedbackDeletes:
    def test_trend_delete_is_audited_and_gone(self) -> None:
        trends = FakeTrendRepository()
        audit = FakeAuditForTrends()
        svc = TrendsService(trends=trends, audit=audit, clock=FakeClock(T0))
        snapshot = trends.create(_trend_snapshot())
        assert snapshot is True
        svc.delete(CTX, list(trends._rows.values())[0].id)
        assert trends.list(ORG) == []
        assert audit.recorded[0]["action"] == AuditAction.TREND_DELETED

    def test_trend_delete_404_for_foreign_or_missing_row(self) -> None:
        trends = FakeTrendRepository()
        audit = FakeAuditForTrends()
        svc = TrendsService(trends=trends, audit=audit, clock=FakeClock(T0))
        with pytest.raises(AppError) as exc:
            svc.delete(CTX, uuid.uuid4())
        assert exc.value.status_code == 404

    def test_feedback_delete_is_audited_and_gone(self) -> None:
        from marketpulse.domain.feedback import FeedbackItemSnapshot

        items_repo = FakeFeedbackItemRepository()
        themes = object()  # not touched by delete_item
        audit = FakeAuditForTrends()
        svc = FeedbackService(
            items=items_repo,
            themes=themes,
            audit=audit,
            clock=FakeClock(T0),  # type: ignore[arg-type]
        )
        snapshot = FeedbackItemSnapshot(
            id=uuid.uuid4(),
            organization_id=ORG,
            source_name="PublicReviews",
            source_url="https://example.com/p/1",
            external_ref="r-1",
            published_at=TODAY,
            text="battery drains fast",
            permission_basis="Public reviews; terms permit aggregation.",
            reuse_permitted=True,
            product_id=None,
            category_slug="laptops",
            collected_at=T0,
            created_at=T0,
        )
        assert items_repo.create(snapshot) is True
        svc.delete_item(CTX, snapshot.id)
        assert items_repo.list(ORG) == []
        assert audit.recorded[0]["action"] == AuditAction.FEEDBACK_DELETED

    def test_feedback_delete_404_for_missing_row(self) -> None:
        items_repo = FakeFeedbackItemRepository()
        audit = FakeAuditForTrends()
        svc = FeedbackService(
            items=items_repo,
            themes=object(),  # type: ignore[arg-type]
            audit=audit,
            clock=FakeClock(T0),
        )
        with pytest.raises(AppError) as exc:
            svc.delete_item(CTX, uuid.uuid4())
        assert exc.value.status_code == 404


class TestConversationDelete:
    async def test_delete_is_audited_and_removes_the_thread(self) -> None:
        service, conversations, _ = _analyst_service()
        conversation = service.create_conversation(CTX, title="chat to delete")
        service.delete_conversation(CTX, conversation.id)
        assert conversations.get(conversation.id, ORG) is None
        assert service.list_conversations(CTX) == []

    async def test_delete_is_org_scoped(self) -> None:
        service, conversations, _ = _analyst_service()
        conversation = service.create_conversation(CTX, title="mine")
        other_ctx = TenantContext(organization_id=uuid.uuid4(), user_id=USER)
        with pytest.raises(AppError) as exc:
            service.delete_conversation(other_ctx, conversation.id)
        assert exc.value.status_code == 404
        assert conversations.get(conversation.id, ORG) is not None


def _analyst_service() -> tuple[AnalystService, FakeConversationRepository, object]:
    from marketpulse.application.services.analyst import AnalystService as _S  # noqa: F401

    return _build_analyst_service()


def _build_analyst_service() -> tuple[AnalystService, FakeConversationRepository, object]:
    from marketpulse.application.services.deterministic_analyst import DeterministicAnalyst
    from marketpulse.application.services.tool_gateway import ToolGateway
    from tests.fakes import (
        FakeAgentRunRepository,
        FakeAnalystToolCatalog,
        FakeWorkspaceMemoryRepository,
    )

    audit = FakeAuditForTrends()
    catalog = FakeAnalystToolCatalog()
    gateway = ToolGateway(catalog=catalog, audit=audit)
    service = AnalystService(
        agent=DeterministicAnalyst(gateway),  # type: ignore[arg-type]
        conversations=FakeConversationRepository(),
        runs=FakeAgentRunRepository(),
        memories=FakeWorkspaceMemoryRepository(),
        audit=audit,
        clock=FakeClock(T0),
    )
    return service, service._conversations, service._runs  # noqa: SLF001 - test seam


class TestRedisWorkerConnectionOptions:
    def test_adds_keepalive_and_timeout_without_replacing_existing_query(self) -> None:
        from marketpulse.infrastructure.queue.redis_options import with_worker_connection_options

        url = with_worker_connection_options(
            "rediss://user:secret@redis.example:6379/0?socket_timeout=12&ssl_cert_reqs=required"
        )
        from urllib.parse import parse_qs, urlsplit

        parsed = urlsplit(url)
        query = parse_qs(parsed.query)
        assert parsed.scheme == "rediss"
        assert query["socket_timeout"] == ["12"]
        assert query["socket_connect_timeout"] == ["10"]
        assert query["health_check_interval"] == ["30"]
        assert query["socket_keepalive"] == ["true"]
        assert query["ssl_cert_reqs"] == ["required"]
