"""Website collection policy and vocabulary (Phase 6, blueprint 8.5 + 8.2).

This is the DOMAIN layer: pure rules and closed vocabularies, no I/O, no
framework imports. The fetcher (infrastructure) and the services (application)
both speak this language, which is what makes the safety rules testable in
isolation — every rule here is a pure function with a stable error code
(blueprint 18.1), so a denied or dangerous URL fails with the same code
everywhere and never spends a retry (18.2: permanent input failures).

The rules implement blueprint 8.5 verbatim where it is checkable in code:

- Only ``http``/``https``; every other scheme is refused before any I/O.
- DNS resolves to addresses that are validated BEFORE connecting: loopback,
  private, link-local (including the cloud metadata endpoint), multicast,
  reserved and unspecified addresses are forbidden destinations. This is the
  SSRF defense: the fetcher must call :func:`assert_safe_addresses` on every
  resolved address set, and again after every redirect hop.
- Redirects are limited in count and constrained in destination host changes
  (the policy decides; the fetcher enforces).
- Page/time/size budgets are data (:class:`WebCollectPolicy`), not scattered
  constants, so the operator's configuration flows into one place.

Robots (RFC 9309 subset): a per-host parse of the robots body with the classic
longest-match rule. Robots is crawl COORDINATION, not authorization (8.5) —
we respect it by default and REPORT it, and an explicit denial still stops us
regardless of what robots said.
"""

from __future__ import annotations

import ipaddress
import time
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from typing import Any
from urllib.parse import SplitResult, urlsplit

# --- closed vocabularies (service-validated, blueprint 4.1 principle) ------


class SourceStatus(StrEnum):
    """Lifecycle of a source row (Phase 6; migration 0006 default 'approved').

    CSV/manual sources are usable the moment they are created, so their status
    starts at ``approved``. Web sources start ``pending``: they must be
    inspected and then EXPLICITLY approved by the owner before any recurring
    synchronization runs (8.2 step 8 — the approval gate).
    """

    PENDING = "pending"
    INSPECTED = "inspected"
    APPROVED = "approved"
    PAUSED = "paused"
    BLOCKED = "blocked"  # a policy violation (SSRF/forbidden destination) was found


class CapabilityStatus(StrEnum):
    """The four honest answers of a capability report (8.2 step 6)."""

    VERIFIED = "verified"
    NOT_VERIFIED = "not_verified"
    UNSUPPORTED = "unsupported"
    UNKNOWN = "unknown"


class WebCapability(StrEnum):
    """The capabilities a web source can have, one row in source_capabilities."""

    LIST_PRODUCTS = "list_products"
    READ_PRICES = "read_prices"
    READ_AVAILABILITY = "read_availability"
    PAGINATION = "pagination"


# --- stable error codes (blueprint 18.1): one producer, one code -----------


class UrlPolicyError(Exception):
    """A URL/destination/policy violation — PERMANENT, never retried (18.2)."""

    def __init__(self, message: str, *, error_code: str) -> None:
        super().__init__(message)
        self.message = message
        self.error_code = error_code


#: Scheme outside http/https (8.5: reject file, ftp, gopher, data, ...).
URL_SCHEME_FORBIDDEN = "URL_SCHEME_FORBIDDEN"
#: Resolved address is loopback/private/link-local/metadata/... (SSRF block).
URL_DESTINATION_FORBIDDEN = "URL_DESTINATION_FORBIDDEN"
#: More redirects than allowed, or a redirect changed the host against policy.
URL_REDIRECT_POLICY_VIOLATION = "URL_REDIRECT_POLICY_VIOLATION"
#: The target URL is disallowed by the site's robots instructions.
URL_ROBOTS_DISALLOWED = "URL_ROBOTS_DISALLOWED"
#: The site answered with an explicit denial (403/401/429-hard).
SOURCE_ACCESS_DENIED = "SOURCE_ACCESS_DENIED"
#: Payload exceeded the per-page byte cap (8.5 budget) — permanent until policy changes.
PAYLOAD_TOO_LARGE = "PAYLOAD_TOO_LARGE"
#: Content-Type is not an HTML page — permanent: no retry will change it.
UNSUPPORTED_CONTENT = "UNSUPPORTED_CONTENT"

#: DNS failure / refused connection / timeout / 5xx — worth a bounded retry.
WEB_FETCH_FAILED = "WEB_FETCH_FAILED"


class TransientFetchError(Exception):
    """A fetch failure worth retrying (network/timeout/5xx); carries a code.

    Lives in the DOMAIN (next to :class:`UrlPolicyError`) because the
    permanent-vs-transient classification is policy, not plumbing: services
    map it to :class:`TransientWorkflowError` without importing the adapter.
    """

    def __init__(self, message: str, *, error_code: str = WEB_FETCH_FAILED) -> None:
        super().__init__(message)
        self.message = message
        self.error_code = error_code


_ALLOWED_SCHEMES = ("http", "https")


def validate_public_url(url: str) -> SplitResult:
    """Parse and validate a public http(s) URL; raise UrlPolicyError otherwise.

    This is the FIRST gate (8.2 step 1), before any DNS or network I/O. It does
    not resolve DNS (the fetcher does that per-connection); it enforces scheme,
    hostname presence and sane structure so nothing downstream has to guess.
    """
    parts = urlsplit(url.strip())
    if parts.scheme not in _ALLOWED_SCHEMES:
        raise UrlPolicyError(
            "Only http and https URLs are supported.",
            error_code=URL_SCHEME_FORBIDDEN,
        )
    if not parts.hostname:
        raise UrlPolicyError(
            "The URL has no hostname.",
            error_code=URL_SCHEME_FORBIDDEN,
        )
    if parts.username is not None or parts.password is not None:
        # Credentials in the URL are a phishing/leak hazard, not a feature.
        raise UrlPolicyError(
            "URLs with embedded credentials are not allowed.",
            error_code=URL_SCHEME_FORBIDDEN,
        )
    if "@" in (parts.netloc or ""):
        # A userinfo-less '@' is still a malformed authority; refuse it.
        raise UrlPolicyError(
            "The URL authority is malformed.",
            error_code=URL_SCHEME_FORBIDDEN,
        )
    return parts


def is_forbidden_ip(ip: str) -> bool:
    """True when the resolved address may never be connected to (SSRF block).

    Covers IPv4 and IPv6: loopback (127.0.0.1, ::1), private ranges
    (10/8, 172.16/12, 192.168/16, fc00::/7), link-local (169.254/16 — which
    includes the cloud metadata endpoint 169.254.169.254 — and fe80::/10),
    multicast, reserved and the unspecified address. ``is_private`` covers the
    RFC1918 ranges for IPv4; for IPv6 it covers ULA and more, and the explicit
    flags above make the intent unambiguous.
    """
    try:
        addr = ipaddress.ip_address(ip.strip("[]"))
    except ValueError:
        return True  # unparseable addresses are never connectable
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        # ::ffff:10.0.0.1 is a private IPv4 wearing an IPv6 costume.
        addr = addr.ipv4_mapped
    # Both IPv4Address and IPv6Address carry these flags; the address above is
    # one or the other, so one uniform check covers every family.
    return any(
        (
            addr.is_loopback,
            addr.is_private,
            addr.is_link_local,
            addr.is_multicast,
            addr.is_reserved,
            addr.is_unspecified,
        )
    )


def assert_safe_addresses(resolved_ips: list[str], host: str) -> None:
    """Every resolved address must be a allowed public destination (8.5)."""
    forbidden = [ip for ip in resolved_ips if is_forbidden_ip(ip)]
    if forbidden or not resolved_ips:
        raise UrlPolicyError(
            f"The host {host} resolves to a forbidden or unusable address; "
            "internal and metadata destinations are blocked.",
            error_code=URL_DESTINATION_FORBIDDEN,
        )


def is_safe_redirect(previous_url: str, next_url: str, *, max_redirects: int, hops: int) -> None:
    """Redirect-hop policy: count cap and scheme/host sanity on the new target.

    The fetcher calls this BEFORE following a redirect, so a malicious hop can
    never turn the fetch toward a scheme or a shape we did not agree to. Host
    changes ARE allowed by default (sites redirect between www/apex) — the
    destination IP is re-validated by the fetcher per hop, which is the real
    SSRF control; this function enforces the structural rules.
    """
    if hops > max_redirects:
        raise UrlPolicyError(
            f"Too many redirects (limit {max_redirects}).",
            error_code=URL_REDIRECT_POLICY_VIOLATION,
        )
    validate_public_url(next_url)
    if urlsplit(next_url).hostname == "" or urlsplit(next_url).hostname is None:
        raise UrlPolicyError(
            "A redirect lost its hostname.",
            error_code=URL_REDIRECT_POLICY_VIOLATION,
        )
    _ = previous_url  # kept for call-site symmetry; structural check is on next_url


# --- budgets (data, not scattered constants) --------------------------------


@dataclass(frozen=True, slots=True)
class WebCollectPolicy:
    """The operator-configured budgets for one collection context (8.5).

    ``inspect`` runs use a stricter instance (fewer pages); scheduled
    collections use the full one. All values are bounded at the config layer.
    """

    max_pages: int = 25
    max_bytes_per_page: int = 1_048_576  # 1 MiB
    timeout_seconds: float = 10.0
    max_redirects: int = 3
    per_domain_interval_seconds: float = 2.0
    user_agent: str = "MarketPulseAI/0.6 (+collection-monitoring; respects robots.txt)"


@dataclass(frozen=True, slots=True)
class FetchOutcome:
    """One successful bounded fetch, with everything provenance needs (7.3)."""

    url: str
    final_url: str
    status: int
    content_type: str
    body: bytes
    fetched_at: float
    redirects: int


# --- robots (RFC 9309 subset: * and named agent groups, Allow/Disallow) -----


@dataclass(frozen=True, slots=True)
class _RobotsRule:
    path: str  # the raw path pattern, matched by prefix (longest match wins)
    allow: bool


@dataclass(frozen=True, slots=True)
class RobotsPolicy:
    """Parsed robots.txt for ONE host, evaluated for our token + ``*``."""

    rules: tuple[_RobotsRule, ...] = ()
    fetched: bool = False
    unreachable: bool = False  # no/failed robots.txt means no restrictions

    def allowed(self, url_path: str) -> bool:
        """Longest-match rule decides (RFC 9309); no rules means allowed."""
        path = url_path or "/"
        best: _RobotsRule | None = None
        for rule in self.rules:
            if path.startswith(rule.path) and (best is None or len(rule.path) > len(best.path)):
                best = rule
        if best is None:
            return True
        return best.allow


def parse_robots(body: bytes | str) -> RobotsPolicy:
    """Parse the relevant groups of a robots.txt body.

    Only the ``*`` group and a group containing our token (case-insensitive
    substring match, so "marketpulseai" matches "MarketPulseAI") apply; other
    agents' rules are ignored, exactly as RFC 9309 prescribes. Malformed lines
    are skipped — a robots file that mostly parses still governs its valid
    rules. ``Allow:`` with an empty value means "allow everything".
    """
    text = body.decode("utf-8", errors="replace") if isinstance(body, bytes) else body
    agent_marker = "marketpulseai"
    rules: list[_RobotsRule] = []
    applies = False  # does the current group apply to us?
    for raw_line in text.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        field_name, _, value = line.partition(":")
        field_name = field_name.strip().lower()
        value = value.strip()
        if field_name == "user-agent":
            # A user-agent line starts a new record; it applies to us when it
            # names the * group or carries our token (case-insensitive).
            applies = value == "*" or agent_marker in value.lower()
            continue
        if field_name == "disallow" and applies:
            if not value:
                continue  # an empty Disallow restricts nothing (RFC 9309)
            rules.append(_RobotsRule(path=value, allow=False))
        elif field_name == "allow" and applies:
            rules.append(_RobotsRule(path=value, allow=True))
        # Sitemap/Crawl-delay/others: noted, not enforced here.
    return RobotsPolicy(rules=tuple(rules), fetched=True, unreachable=False)


# --- a tiny injectable clock for the rate limiter ---------------------------


class MonotonicClock:
    """The production clock for pacing; tests inject a fake."""

    def monotonic(self) -> float:
        return time.monotonic()


@dataclass(frozen=True, slots=True)
class LinkCandidate:
    """One same-site link found on a page, with its URL (discovery input)."""

    href: str
    text: str = ""


CATALOGUE_PATH_HINTS = (
    "/product",
    "/products",
    "/collections",
    "/collection",
    "/catalog",
    "/shop",
    "/store",
    "/category",
    "/categories",
    "/listing",
    "/item",
)


# --- failure backoff (9.4: pure schedule math, no I/O) ----------------------


def failure_backoff_seconds(
    cadence_seconds: float, streak: int, *, cap_seconds: float = 604_800.0
) -> float:
    """Next-sync delay after failures: cadence * 2^streak, capped (9.4).

    streak 0 -> one cadence, streak 1 -> two cadences, ... capped at a week so
    a long-broken source is retried weekly, never forgotten. Non-negative and
    finite by construction.
    """
    if cadence_seconds <= 0:
        raise ValueError("cadence_seconds must be > 0")
    if streak < 0:
        streak = 0
    delay = cadence_seconds * (2 ** min(streak, 6))
    return float(min(delay, cap_seconds))


# --- extracted page vocabulary (pure shapes; the parser fills them) --------


@dataclass(frozen=True, slots=True)
class ExtractedProduct:
    """One product-ish record extracted from ONE page (pre-normalization)."""

    title: str | None = None
    brand: str | None = None
    model: str | None = None
    price: Decimal | None = None
    price_text: str | None = None
    currency: str | None = None
    availability: str | None = None
    external_id: str | None = None  # sku / gtin / mpn / URL when nothing else
    url: str | None = None
    attributes: dict[str, Any] = field(default_factory=dict)  # additionalProperty
    source: str = "jsonld"  # "jsonld" | "meta" | "price_element" — HOW provenance


@dataclass(frozen=True, slots=True)
class ExtractedPage:
    """Everything extraction saw on one page (the connector decides what counts)."""

    url: str
    title: str | None
    links: tuple[str, ...]  # absolute hrefs, order of appearance, duplicates kept
    products: tuple[ExtractedProduct, ...]
    price_hints: tuple[str, ...]  # raw price-classed element texts (diagnostics)
