"""v9.5 discovery flow tests: async 202 contract, progress polling, list endpoint.

The owner's live complaint: POST /discovery/requests blocked 10-80 s (the
whole search+scrape+verify window) with no progress signal. The v9.5 contract:

- POST returns 202 immediately with the ``searching`` snapshot and schedules
  the run as a background task (sync behavior available via
  MP_DISCOVERY_ASYNC_REQUESTS=false);
- GET /discovery/requests/{id} is the progress poll (statuses
  searching -> candidates_found -> verifying -> owner_review);
- GET /discovery/requests lists recent runs (reopen a review queue).

The API tests use a scheduled-run capture instead of a real threadpool: the
TestClient executes BackgroundTasks after the response, so asserting the
snapshot DURING the response body pins the 202-immediately contract.
"""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient

from marketpulse.core.tenancy import TenantContext
from tests.unit.test_competitors_api import _app


class TestAsyncDiscoveryContract:
    def _async_app(self, provider: Any | None = None) -> TestClient:
        """The default-settings app: async discovery (202 + background run)."""
        return _app(provider=provider, async_discovery=True)

    def test_post_without_db_falls_back_to_sync_under_the_same_202(self) -> None:
        """No db_manager (unit apps): the run executes in-request and the
        response still uses the stable 202 contract with a complete outcome."""
        client = self._async_app()
        response = client.post(
            "/api/v1/discovery/requests",
            json={"entry_path": "question", "query": "find retailers"},
        )
        assert response.status_code == 202
        body = response.json()
        # Unconfigured provider: honest completion, no candidates.
        assert body["request"]["status"] == "completed"
        assert body["request"]["error_code"] == "DISCOVERY_PROVIDER_UNCONFIGURED"
        assert body["candidates"] == []

    def test_completed_run_is_readable_through_the_poll_endpoint(self) -> None:
        """The poll endpoint returns the finished state the frontend stepper
        renders (owner_review + candidates with verification)."""
        from tests.unit.test_competitors_api import CandidateProposal, FakeSearchProvider

        client = self._async_app(
            provider=FakeSearchProvider(
                proposals=[
                    CandidateProposal(name="Discovered Store", url="https://disc.example.com")
                ]
            )
        )
        created = client.post(
            "/api/v1/discovery/requests",
            json={"entry_path": "question", "query": "find retailers"},
        )
        assert created.status_code == 202
        request_id = created.json()["request"]["id"]
        polled = client.get(f"/api/v1/discovery/requests/{request_id}")
        assert polled.status_code == 200
        body = polled.json()
        assert body["request"]["status"] == "owner_review"
        assert len(body["candidates"]) == 1
        assert body["candidates"][0]["lifecycle"] == "verified"

    def test_recent_requests_list_newest_first(self) -> None:
        client = self._async_app()
        first = client.post(
            "/api/v1/discovery/requests",
            json={"entry_path": "question", "query": "first query"},
        )
        second = client.post(
            "/api/v1/discovery/requests",
            json={"entry_path": "question", "query": "second query"},
        )
        listed = client.get("/api/v1/discovery/requests", params={"limit": 10})
        assert listed.status_code == 200
        rows = listed.json()
        assert len(rows) == 2
        assert rows[0]["id"] == second.json()["request"]["id"]
        assert rows[1]["id"] == first.json()["request"]["id"]

    def test_cross_org_request_read_is_404(self) -> None:
        import uuid as _uuid

        from tests.unit.test_competitors_api import OWNER_ID
        from tests.unit.test_competitors_api import _app as _build

        client = self._async_app()
        created = client.post(
            "/api/v1/discovery/requests",
            json={"entry_path": "question", "query": "find retailers"},
        )
        request_id = created.json()["request"]["id"]
        other = _build(ctx=TenantContext(organization_id=_uuid.uuid4(), user_id=OWNER_ID))
        response = other.get(f"/api/v1/discovery/requests/{request_id}")
        assert response.status_code == 404


class TestDiscoveryServiceCreateRunSplit:
    """The service-level contract behind the async route."""

    def test_create_returns_searching_and_run_completes(self) -> None:
        from tests.unit.test_competitors_api import (
            CandidateProposal,
            FakeSearchProvider,
        )
        from tests.unit.test_discovery_service import CTX, make_service

        service, _, _, _, _ = make_service(
            provider=FakeSearchProvider(
                proposals=[CandidateProposal(name="Store A", url="https://a.example.com")]
            )
        )
        outcome = service.create(CTX, entry_path="question", query="find stores")
        assert outcome["request"].status == "searching"
        assert outcome["candidates"] == []
        finished = service.run(CTX, outcome["request"].id)
        assert finished["request"].status == "owner_review"
        assert len(finished["candidates"]) == 1

    def test_double_run_dedupes_by_url(self) -> None:
        """A defensive double-fire must not duplicate the business: the
        second run re-searches, finds the same URL already recorded, and
        skips it (one business, one record — the pinned dedupe rule)."""
        from tests.unit.test_competitors_api import (
            CandidateProposal,
            FakeSearchProvider,
        )
        from tests.unit.test_discovery_service import CTX, make_service

        service, _, competitors, _, _ = make_service(
            provider=FakeSearchProvider(
                proposals=[CandidateProposal(name="Store A", url="https://a.example.com")]
            )
        )
        outcome = service.create(CTX, entry_path="question", query="find stores")
        first = service.run(CTX, outcome["request"].id)
        second = service.run(CTX, outcome["request"].id)
        assert len(first["candidates"]) == 1
        # The dedupe rule held: the same URL never re-enters as a new row.
        assert second["candidates"] == []
        assert second["request"].candidates_found == 0
