"""The bounded HTTP fetcher for public websites (Phase 6, blueprint 8.5).

The one place where MarketPulse touches the network for web sources. Every
safety rule is enforced HERE, in order, before anything else happens:

1. ``validate_public_url`` — scheme/structure (http/https only).
2. DNS resolution, then ``assert_safe_addresses`` on EVERY resolved IP —
   loopback/private/link-local/metadata destinations are unreachable, which is
   the SSRF defense (ADR-016). Repeated for every redirect hop.
3. robots.txt for the host, parsed once and cached per fetcher instance; a
   disallowed path stops with ``URL_ROBOTS_DISALLOWED`` (coordination honored;
   robots is not authorization — an explicit 403 stops us too, permanently).
4. Connect to a VALIDATED IP while keeping the original hostname for the TLS
   SNI and the ``Host`` header (a plain hostname connect would reintroduce the
   rebinding window the IP check just closed).
5. Budgets: socket timeout, response byte cap, redirect cap (policy data).
6. Content-Type gate: only HTML pages pass; anything else is
   ``UNSUPPORTED_CONTENT`` (permanent — a retry cannot change it).

Failure classification (18.2): ``UrlPolicyError`` codes are PERMANENT;
:class:`TransientFetchError` (DNS failure, refused, timeout, 5xx) is retried
with backoff by the workflow runtime. Explicit denials (401/403/429) are
PERMANENT stops: never hammer a site that said no.

No third-party client, no thread pools: one synchronous bounded request per
call, driven by the caller (the worker step executor), paced by the domain
rate limiter. Unit tests inject a permissive IP validator + resolver and point
at a local ``http.server`` — the DEFAULT validator is the strict one.
"""

from __future__ import annotations

import http.client
import socket
import ssl
import threading
import time
from collections.abc import Callable
from urllib.parse import urljoin

from marketpulse.domain.web_collection import (
    PAYLOAD_TOO_LARGE,
    SOURCE_ACCESS_DENIED,
    UNSUPPORTED_CONTENT,
    URL_ROBOTS_DISALLOWED,
    WEB_FETCH_FAILED,
    FetchOutcome,
    RobotsPolicy,
    TransientFetchError,
    UrlPolicyError,
    WebCollectPolicy,
    assert_safe_addresses,
    is_safe_redirect,
    parse_robots,
    validate_public_url,
)

#: The IP validator contract: raise UrlPolicyError when any address is forbidden.
IpValidator = Callable[[list[str], str], None]
#: The DNS resolver contract: hostname+port -> resolved address strings.
Resolver = Callable[[str, int], list[str]]

_HTML_TYPES = ("text/html", "application/xhtml+xml")
_REDIRECT_STATUSES = {301, 302, 303, 307, 308}
_DENIAL_STATUSES = {401, 403, 429}
_ROBOTS_MAX_BYTES = 262_144  # 256 KiB: a robots file is never bigger than this


def default_resolver(host: str, port: int) -> list[str]:
    """Resolve a hostname to its TCP addresses (fail -> TransientFetchError)."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise TransientFetchError(
            f"DNS resolution failed for {host}: {exc.__class__.__name__}",
            error_code=WEB_FETCH_FAILED,
        ) from exc
    return sorted({str(info[4][0]) for info in infos})


def default_ip_validator(resolved_ips: list[str], host: str) -> None:
    """The production SSRF validator (domain rules; tests swap this out)."""
    assert_safe_addresses(resolved_ips, host)


class _DialedConnection(http.client.HTTPConnection):
    """An HTTP(S) connection that DIALS a validated IP but SPEAKS for the host.

    ``http.client`` uses ``self.host`` both as the dial target and as the
    ``Host`` header; we decouple them. TLS (in the HTTPS subclass) keeps
    ``server_hostname=self.host`` so certificate verification still matches the
    site the user actually registered.
    """

    def __init__(
        self, host: str, *, connect_ip: str, port: int, timeout: float, scheme: str
    ) -> None:
        super().__init__(host, port, timeout=timeout)
        self._connect_ip = connect_ip
        self._scheme = scheme

    def connect(self) -> None:  # noqa: D102 - documented by the class docstring
        if self.sock:  # pragma: no cover - http.client contract
            return
        self.sock = socket.create_connection((self._connect_ip, self.port), timeout=self.timeout)
        if self._scheme == "https":
            context = ssl.create_default_context()
            self.sock = context.wrap_socket(self.sock, server_hostname=self.host)
            self.sock.settimeout(self.timeout)


class PublicHttpFetcher:
    """Bounded, policy-enforced GET for public pages (and robots.txt)."""

    def __init__(
        self,
        policy: WebCollectPolicy,
        *,
        resolver: Resolver = default_resolver,
        ip_validator: IpValidator = default_ip_validator,
    ) -> None:
        self._policy = policy
        self._resolver = resolver
        self._ip_validator = ip_validator
        self._robots_cache: dict[tuple[str, str, int], RobotsPolicy] = {}
        self._last_request_by_host: dict[str, float] = {}
        self._pace_lock = threading.Lock()

    # --- public surface ------------------------------------------------------
    def fetch(self, url: str) -> FetchOutcome:
        """One bounded GET of an HTML page (redirects/robots/budgets enforced)."""
        return self._get(url, gate_content_type=True, max_bytes=self._policy.max_bytes_per_page)

    def fetch_robots(self, scheme: str, host: str, port: int) -> RobotsPolicy:
        """The host's robots policy, fetched once per fetcher instance (cached).

        Missing/failed robots.txt is reported as ``unreachable`` — NO
        restrictions, and explicitly NOT a grant of permission (8.5).
        """
        key = (scheme, host, port)
        cached = self._robots_cache.get(key)
        if cached is not None:
            return cached
        robots_url = f"{scheme}://{_host_with_port(host, port, scheme)}/robots.txt"
        try:
            # check_robots=False: robots.txt fetching robots.txt would recurse forever.
            outcome = self._get(
                robots_url,
                gate_content_type=False,
                max_bytes=_ROBOTS_MAX_BYTES,
                check_robots=False,
            )
        except (UrlPolicyError, TransientFetchError):
            # An unreachable robots file restricts nothing — and authorizes nothing.
            policy = RobotsPolicy(rules=(), fetched=False, unreachable=True)
            self._robots_cache[key] = policy
            return policy
        policy = parse_robots(outcome.body)
        self._robots_cache[key] = policy
        return policy

    # --- the fetch loop ------------------------------------------------------
    def _get(
        self,
        url: str,
        *,
        gate_content_type: bool,
        max_bytes: int,
        check_robots: bool = True,
    ) -> FetchOutcome:
        started = time.time()
        current = url
        hops = 0
        while True:
            parts = validate_public_url(current)
            scheme = parts.scheme
            host = (parts.hostname or "").lower()
            port = parts.port or (443 if scheme == "https" else 80)
            resolved = self._resolver(host, port)
            self._ip_validator(resolved, host)  # SSRF gate, EVERY hop
            target_path = parts.path or "/"
            if parts.query:
                target_path = f"{target_path}?{parts.query}"
            if check_robots:
                robots = self.fetch_robots(scheme, host, port)
                if not robots.allowed(target_path):
                    raise UrlPolicyError(
                        f"The site's robots.txt disallows fetching {target_path} on {host}.",
                        error_code=URL_ROBOTS_DISALLOWED,
                    )

            self._pace(host)
            status, headers, body = self._dial(
                scheme=scheme,
                host=host,
                port=port,
                ip=resolved[0],
                path=target_path,
                max_bytes=max_bytes,
            )

            if status in _REDIRECT_STATUSES:
                location = headers.get("Location", "").strip()
                if not location:
                    raise TransientFetchError(
                        f"Redirect {status} without a Location header.",
                        error_code=WEB_FETCH_FAILED,
                    )
                hops += 1
                next_url = urljoin(current, location)
                # Structural redirect rules BEFORE any I/O on the new target.
                is_safe_redirect(
                    current,
                    next_url,
                    max_redirects=self._policy.max_redirects,
                    hops=hops,
                )
                current = next_url
                continue

            if status in _DENIAL_STATUSES:
                raise UrlPolicyError(
                    f"The site answered {status} for {current}: access denied. "
                    "Collection stopped — the site's decision is respected.",
                    error_code=SOURCE_ACCESS_DENIED,
                )
            if status >= 500:
                raise TransientFetchError(
                    f"The site returned {status} for {current}.",
                    error_code=WEB_FETCH_FAILED,
                )
            if status != 200:
                raise TransientFetchError(
                    f"The site returned {status} for {current}.",
                    error_code=WEB_FETCH_FAILED,
                )
            if gate_content_type:
                content_type = (headers.get("Content-Type") or "").split(";")[0].strip().lower()
                if content_type and content_type not in _HTML_TYPES:
                    raise UrlPolicyError(
                        f"The page is {content_type!r}, not an HTML document — "
                        "this URL cannot be parsed as a catalogue page.",
                        error_code=UNSUPPORTED_CONTENT,
                    )
                if not content_type:
                    # Some servers omit the header; sniff the body for a doctype/html tag.
                    head = body[:512].lstrip().lower()
                    if not (head.startswith(b"<!doctype html") or b"<html" in head):
                        raise UrlPolicyError(
                            "The response is not an HTML document.",
                            error_code=UNSUPPORTED_CONTENT,
                        )
            content_type = (headers.get("Content-Type") or "").strip()
            return FetchOutcome(
                url=url,
                final_url=current,
                status=status,
                content_type=content_type,
                body=body,
                fetched_at=started,
                redirects=hops,
            )

    def _pace(self, host: str) -> None:
        """Enforce the configured minimum interval between requests to a host.

        The timestamp reservation happens under a lock, but sleeping happens
        outside it so unrelated domains can be fetched concurrently. Robots
        requests and every redirect hop pass through this same limiter.
        """
        interval = self._policy.per_domain_interval_seconds
        if interval <= 0:
            return
        with self._pace_lock:
            now = time.monotonic()
            previous = self._last_request_by_host.get(host)
            target = now if previous is None else max(now, previous + interval)
            self._last_request_by_host[host] = target
        delay = target - now
        if delay > 0:
            time.sleep(delay)

    def _dial(
        self, *, scheme: str, host: str, port: int, ip: str, path: str, max_bytes: int
    ) -> tuple[int, http.client.HTTPMessage, bytes]:
        """One request/response exchange against the validated IP, capped."""
        conn = _DialedConnection(
            host, connect_ip=ip, port=port, timeout=self._policy.timeout_seconds, scheme=scheme
        )
        try:
            headers = {
                "Host": _host_with_port(host, port, scheme),
                "User-Agent": self._policy.user_agent,
                "Accept": "text/html,application/xhtml+xml",
                # Identity: no transfer encodings — the byte cap reads wire bytes.
                "Accept-Encoding": "identity",
                "Connection": "close",
            }
            conn.request("GET", path, headers=headers)
            response = conn.getresponse()
            body = self._read_capped(response, max_bytes)
            return response.status, response.headers, body
        except TimeoutError as exc:
            raise TransientFetchError(
                f"The site did not answer within {self._policy.timeout_seconds}s.",
                error_code=WEB_FETCH_FAILED,
            ) from exc
        except (ConnectionError, OSError) as exc:
            raise TransientFetchError(
                f"Connection to {host} failed: {exc.__class__.__name__}.",
                error_code=WEB_FETCH_FAILED,
            ) from exc
        finally:
            conn.close()

    def _read_capped(self, response: http.client.HTTPResponse, max_bytes: int) -> bytes:
        """Read the body, refusing anything beyond the budget (8.5)."""
        declared = response.getheader("Content-Length")
        if declared is not None:
            try:
                if int(declared) > max_bytes:
                    raise UrlPolicyError(
                        f"The response declares {declared} bytes, above the "
                        f"{max_bytes} byte budget.",
                        error_code=PAYLOAD_TOO_LARGE,
                    )
            except ValueError:
                pass  # a non-numeric Content-Length is checked by the stream cap
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = response.read(min(65_536, max_bytes - total + 1))
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise UrlPolicyError(
                    f"The response exceeded the {max_bytes} byte budget.",
                    error_code=PAYLOAD_TOO_LARGE,
                )
            chunks.append(chunk)
        return b"".join(chunks)


def _host_with_port(host: str, port: int, scheme: str) -> str:
    default = 443 if scheme == "https" else 80
    return host if port == default else f"{host}:{port}"
