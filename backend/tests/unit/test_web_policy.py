"""Web collection POLICY tests (Phase 6): the SSRF/robots/scheme rules in
``domain/web_collection.py`` — pure, no I/O, every stable error code asserted.
"""

from __future__ import annotations

import pytest

from marketpulse.domain.web_collection import (
    URL_DESTINATION_FORBIDDEN,
    URL_REDIRECT_POLICY_VIOLATION,
    URL_SCHEME_FORBIDDEN,
    RobotsPolicy,
    UrlPolicyError,
    WebCollectPolicy,
    assert_safe_addresses,
    is_forbidden_ip,
    is_safe_redirect,
    parse_robots,
    validate_public_url,
)


class TestUrlValidation:
    def test_https_url_passes(self) -> None:
        parts = validate_public_url("https://example.com/catalogue?page=2")
        assert parts.hostname == "example.com"

    def test_http_url_passes(self) -> None:
        assert validate_public_url("http://example.com").scheme == "http"

    @pytest.mark.parametrize(
        "url",
        [
            "file:///etc/passwd",
            "ftp://example.com/pub",
            "gopher://example.com",
            "data:text/html;base64,PHNjcmlwdD4=",
            "javascript:alert(1)",
        ],
    )
    def test_other_schemes_are_rejected(self, url: str) -> None:
        with pytest.raises(UrlPolicyError) as excinfo:
            validate_public_url(url)
        assert excinfo.value.error_code == URL_SCHEME_FORBIDDEN

    def test_missing_hostname_rejected(self) -> None:
        with pytest.raises(UrlPolicyError) as excinfo:
            validate_public_url("https:///only-a-path")
        assert excinfo.value.error_code == URL_SCHEME_FORBIDDEN

    def test_embedded_credentials_rejected(self) -> None:
        with pytest.raises(UrlPolicyError) as excinfo:
            validate_public_url("https://user:secret@example.com/")
        assert excinfo.value.error_code == URL_SCHEME_FORBIDDEN


class TestSsrfBlocks:
    """Every address family the blueprint forbids (8.5) must be blocked."""

    @pytest.mark.parametrize(
        "ip",
        [
            "127.0.0.1",  # loopback
            "127.255.0.9",  # loopback range
            "10.1.2.3",  # private
            "172.16.0.9",  # private
            "192.168.1.9",  # private
            "169.254.169.254",  # link-local = cloud metadata endpoint
            "0.0.0.0",  # unspecified  # noqa: S104 - test data
            "224.0.0.1",  # multicast
            "240.0.0.1",  # reserved
            "::1",  # IPv6 loopback
            "fe80::1",  # IPv6 link-local
            "fc00::1",  # IPv6 unique-local
            "::ffff:10.0.0.1",  # IPv4-mapped private
            "::ffff:169.254.169.254",  # IPv4-mapped metadata
        ],
    )
    def test_forbidden_ips(self, ip: str) -> None:
        assert is_forbidden_ip(ip)

    @pytest.mark.parametrize("ip", ["93.184.216.34", "[2001:4860:4860::8844]"])
    def test_public_ips_allowed(self, ip: str) -> None:
        assert not is_forbidden_ip(ip)

    def test_unparseable_ip_is_forbidden(self) -> None:
        assert is_forbidden_ip("not-an-ip")

    def test_assert_safe_addresses_blocks_private(self) -> None:
        with pytest.raises(UrlPolicyError) as excinfo:
            assert_safe_addresses(["192.168.0.10"], "intranet.local")
        assert excinfo.value.error_code == URL_DESTINATION_FORBIDDEN

    def test_assert_safe_addresses_blocks_empty_resolution(self) -> None:
        with pytest.raises(UrlPolicyError) as excinfo:
            assert_safe_addresses([], "dead.example")
        assert excinfo.value.error_code == URL_DESTINATION_FORBIDDEN


class TestRedirectPolicy:
    def test_within_limit_allowed(self) -> None:
        is_safe_redirect("https://a.example/x", "https://a.example/y", max_redirects=3, hops=3)

    def test_over_limit_rejected(self) -> None:
        with pytest.raises(UrlPolicyError) as excinfo:
            is_safe_redirect("https://a.example/x", "https://a.example/y", max_redirects=3, hops=4)
        assert excinfo.value.error_code == URL_REDIRECT_POLICY_VIOLATION

    def test_bad_scheme_redirect_rejected(self) -> None:
        with pytest.raises(UrlPolicyError) as excinfo:
            is_safe_redirect("https://a.example/x", "file:///etc/passwd", max_redirects=3, hops=1)
        assert excinfo.value.error_code == URL_SCHEME_FORBIDDEN


class TestRobots:
    def test_star_disallow_blocks(self) -> None:
        policy = parse_robots("User-agent: *\nDisallow: /private/\n")
        assert policy.allowed("/public/page") is True
        assert policy.allowed("/private/secret") is False

    def test_named_group_applies_to_us(self) -> None:
        policy = parse_robots("User-agent: MarketPulseAI\nDisallow: /\n")
        assert policy.allowed("/anything") is False

    def test_other_agents_do_not_apply(self) -> None:
        policy = parse_robots("User-agent: Googlebot\nDisallow: /\n")
        assert policy.allowed("/anything") is True

    def test_allow_beats_disallow_on_longer_match(self) -> None:
        policy = parse_robots("User-agent: *\nDisallow: /catalogue\nAllow: /catalogue/public\n")
        assert policy.allowed("/catalogue/public/item") is True
        assert policy.allowed("/catalogue/secret") is False

    def test_empty_value_disallow_means_no_restriction(self) -> None:
        policy = parse_robots("User-agent: *\nDisallow:\n")
        assert policy.allowed("/anything") is True

    def test_comments_and_garbage_ignored(self) -> None:
        policy = parse_robots("# hello\nDisallow-broken-line\nUser-agent: *\nDisallow: /x\n")
        assert policy.allowed("/x/page") is False
        assert policy.allowed("/safe") is True

    def test_empty_policy_allows_everything_and_reports(self) -> None:
        policy = RobotsPolicy()
        assert policy.allowed("/") is True
        assert policy.fetched is False

    def test_robots_is_not_authorization(self) -> None:
        # An absent/empty robots file restricts nothing — and grants nothing;
        # the code that treats denials as permanent lives in the fetcher.
        policy = parse_robots("")
        assert policy.allowed("/anything") is True


class TestPolicyDefaults:
    def test_budgets_are_data(self) -> None:
        policy = WebCollectPolicy()
        assert policy.max_pages >= 1
        assert policy.max_bytes_per_page >= 1024
        assert policy.timeout_seconds > 0
        assert "robots" in policy.user_agent
