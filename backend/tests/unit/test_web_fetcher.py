"""The bounded HTTP fetcher against a REAL local HTTP server (Phase 6, 8.5).

No network, no mocks for the transport: a thread-hosted ``http.server`` plays
the public site (robots.txt, pages, redirects, denials, big bodies), while the
DNS/SSRF seams are injected per the documented contract — the resolver points
at the local server and the validator is permissive FOR THE LOCAL LOOPBACK
ONLY. The production validator itself is exercised directly: private and
metadata addresses must be refused by the shipped default, not by test seams.
"""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from marketpulse.domain.web_collection import (
    PAYLOAD_TOO_LARGE,
    SOURCE_ACCESS_DENIED,
    UNSUPPORTED_CONTENT,
    URL_DESTINATION_FORBIDDEN,
    URL_REDIRECT_POLICY_VIOLATION,
    URL_ROBOTS_DISALLOWED,
    UrlPolicyError,
    WebCollectPolicy,
    assert_safe_addresses,
)
from marketpulse.infrastructure.connectors.http_fetcher import (
    PublicHttpFetcher,
    TransientFetchError,
    default_ip_validator,
)

POLICY = WebCollectPolicy(
    max_pages=5, timeout_seconds=5.0, max_redirects=2, per_domain_interval_seconds=0.0
)


class _Site(BaseHTTPRequestHandler):
    """The fake public site: deterministic routes, request counting."""

    requests: list[str] = []

    def log_message(self, *args: object) -> None:  # silence the test console
        return None

    def do_GET(self) -> None:  # noqa: N802 - http.server contract
        _Site.requests.append(self.path)
        path = self.path.split("?")[0]
        if path == "/robots.txt":
            body = b"User-agent: *\nDisallow: /private/\n"
            self._send(200, "text/plain", body)
        elif path == "/page":
            self._send(200, "text/html", b"<html><body><h1>Catalogue</h1></body></html>")
        elif path == "/no-ctype":
            self._send(200, None, b"<!doctype html><html><body>ok</body></html>")
        elif path == "/hop1":
            self._redirect("/page")
        elif path == "/hop-loop":
            self._redirect("/hop-loop")  # redirects forever
        elif path == "/private/data":
            self._send(200, "text/html", b"<html>secret</html>")
        elif path == "/denied":
            self._send(403, "text/plain", b"no")
        elif path == "/error":
            self._send(500, "text/plain", b"boom")
        elif path == "/pdf":
            self._send(200, "application/pdf", b"%PDF-1.4 fake")
        elif path == "/declared-big":
            body = b"x" * 2048
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body) * 1000))
            self.end_headers()
            self.wfile.write(body)
        elif path == "/stream-big":
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"y" * 4096)
        else:
            self._send(404, "text/plain", b"missing")

    def _send(self, status: int, ctype: str | None, body: bytes) -> None:
        self.send_response(status)
        if ctype is not None:
            self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _redirect(self, location: str) -> None:
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()


@pytest.fixture()
def site() -> str:
    """One local server per test; the base URL is always loopback."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Site)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    _Site.requests = []
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture()
def fetcher() -> PublicHttpFetcher:
    """The production fetcher with loopback seams: resolver -> local server,
    validator -> permissive (the local server IS our destination)."""
    base = {"host": None}

    def resolve(host: str, port: int) -> list[str]:
        base["host"] = host
        return ["127.0.0.1"]

    return PublicHttpFetcher(
        POLICY,
        resolver=resolve,
        ip_validator=lambda resolved, host: None,  # loopback lab: allow
    )


class TestHappyPath:
    def test_fetches_and_reports(self, site: str, fetcher: PublicHttpFetcher) -> None:
        outcome = fetcher.fetch(f"{site}/page")
        assert outcome.status == 200
        assert b"Catalogue" in outcome.body
        assert outcome.final_url == f"{site}/page"
        assert outcome.redirects == 0
        assert "text/html" in outcome.content_type

    def test_server_omitting_content_type_sniffs_html(
        self, site: str, fetcher: PublicHttpFetcher
    ) -> None:
        outcome = fetcher.fetch(f"{site}/no-ctype")
        assert outcome.status == 200

    def test_robots_fetched_once_per_fetcher(self, site: str, fetcher: PublicHttpFetcher) -> None:
        fetcher.fetch(f"{site}/page")
        fetcher.fetch(f"{site}/page")
        robots_calls = [p for p in _Site.requests if p == "/robots.txt"]
        assert len(robots_calls) == 1  # cached per fetcher instance


class TestRobots:
    def test_disallowed_path_stops(self, site: str, fetcher: PublicHttpFetcher) -> None:
        with pytest.raises(Exception) as excinfo:
            fetcher.fetch(f"{site}/private/data")
        assert getattr(excinfo.value, "error_code", "") == URL_ROBOTS_DISALLOWED

    def test_disallowed_path_never_reaches_the_site(
        self, site: str, fetcher: PublicHttpFetcher
    ) -> None:
        with pytest.raises(UrlPolicyError):
            fetcher.fetch(f"{site}/private/data")
        assert "/private/data" not in _Site.requests


class TestRedirects:
    def test_follows_within_budget(self, site: str, fetcher: PublicHttpFetcher) -> None:
        outcome = fetcher.fetch(f"{site}/hop1")
        assert outcome.final_url == f"{site}/page"
        assert outcome.redirects == 1

    def test_redirect_loop_refused(self, site: str, fetcher: PublicHttpFetcher) -> None:
        with pytest.raises(Exception) as excinfo:
            fetcher.fetch(f"{site}/hop-loop")
        assert getattr(excinfo.value, "error_code", "") == URL_REDIRECT_POLICY_VIOLATION


class TestDenialsAndErrors:
    def test_403_is_a_permanent_stop(self, site: str, fetcher: PublicHttpFetcher) -> None:
        with pytest.raises(Exception) as excinfo:
            fetcher.fetch(f"{site}/denied")
        assert getattr(excinfo.value, "error_code", "") == SOURCE_ACCESS_DENIED

    def test_500_is_transient(self, site: str, fetcher: PublicHttpFetcher) -> None:
        with pytest.raises(TransientFetchError):
            fetcher.fetch(f"{site}/error")

    def test_404_is_transient(self, site: str, fetcher: PublicHttpFetcher) -> None:
        with pytest.raises(TransientFetchError):
            fetcher.fetch(f"{site}/missing")

    def test_connection_refused_is_transient(self) -> None:
        # Port 1 on loopback: nothing listens there; the resolver seam is real DNS.
        fetcher = PublicHttpFetcher(
            POLICY,
            resolver=lambda host, port: ["127.0.0.1"],
            ip_validator=lambda resolved, host: None,
        )
        with pytest.raises(TransientFetchError):
            fetcher.fetch("http://127.0.0.1:1/page")


class TestBudgets:
    def test_declared_payload_over_budget_refused(
        self, site: str, fetcher: PublicHttpFetcher
    ) -> None:
        with pytest.raises(Exception) as excinfo:
            fetcher.fetch(f"{site}/declared-big")
        assert getattr(excinfo.value, "error_code", "") == PAYLOAD_TOO_LARGE

    def test_streamed_payload_over_budget_refused(self, site: str) -> None:
        # No Content-Length header: the STREAM cap must catch it (1024 bytes).
        small = PublicHttpFetcher(
            WebCollectPolicy(max_pages=5, timeout_seconds=5.0, max_bytes_per_page=1024),
            resolver=lambda host, port: ["127.0.0.1"],
            ip_validator=lambda resolved, host: None,
        )
        with pytest.raises(Exception) as excinfo:
            small.fetch(f"{site}/stream-big")
        assert getattr(excinfo.value, "error_code", "") == PAYLOAD_TOO_LARGE

    def test_non_html_content_refused(self, site: str, fetcher: PublicHttpFetcher) -> None:
        with pytest.raises(Exception) as excinfo:
            fetcher.fetch(f"{site}/pdf")
        assert getattr(excinfo.value, "error_code", "") == UNSUPPORTED_CONTENT


class TestSsrfGateIsTheDefault:
    def test_default_validator_refuses_private_ranges(self) -> None:
        with pytest.raises(Exception) as excinfo:
            default_ip_validator(["10.0.0.5", "192.168.1.1"], "internal.example")
        assert getattr(excinfo.value, "error_code", "") == URL_DESTINATION_FORBIDDEN

    def test_default_validator_refuses_metadata_endpoint(self) -> None:
        with pytest.raises(Exception) as excinfo:
            default_ip_validator(["169.254.169.254"], "metadata")
        assert getattr(excinfo.value, "error_code", "") == URL_DESTINATION_FORBIDDEN

    def test_default_validator_accepts_public_addresses(self) -> None:
        default_ip_validator(["93.184.216.34"], "example.com")  # no raise

    def test_assert_safe_addresses_requires_resolution(self) -> None:
        with pytest.raises(Exception) as excinfo:
            assert_safe_addresses([], "dead.example")
        assert getattr(excinfo.value, "error_code", "") == URL_DESTINATION_FORBIDDEN

    def test_fetcher_uses_the_validator_per_hop(self, site: str) -> None:
        seen: list[list[str]] = []

        def resolve(host: str, port: int) -> list[str]:
            seen.append(["127.0.0.1"])
            return ["127.0.0.1"]

        refuser = PublicHttpFetcher(POLICY, resolver=resolve, ip_validator=default_ip_validator)
        with pytest.raises(Exception) as excinfo:
            refuser.fetch(f"{site}/page")
        assert getattr(excinfo.value, "error_code", "") == URL_DESTINATION_FORBIDDEN
        assert seen  # resolution happened, then the gate refused the loopback


def test_per_domain_pacing_reserves_sequential_request_slots(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import marketpulse.infrastructure.connectors.http_fetcher as fetcher_module

    current = [100.0]
    sleeps: list[float] = []

    def fake_monotonic() -> float:
        return current[0]

    def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        current[0] += seconds

    monkeypatch.setattr(fetcher_module.time, "monotonic", fake_monotonic)
    monkeypatch.setattr(fetcher_module.time, "sleep", fake_sleep)
    fetcher = PublicHttpFetcher(WebCollectPolicy(per_domain_interval_seconds=2.0))
    fetcher._pace("shop.example")
    fetcher._pace("shop.example")
    fetcher._pace("other.example")

    assert sleeps == [2.0]
