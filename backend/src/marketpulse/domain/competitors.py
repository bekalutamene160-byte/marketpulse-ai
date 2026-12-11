"""Competitor intelligence domain (Phase 7, blueprint 4.2 + 8.6/8.7 + FR-030..036).

This is the DOMAIN layer: pure rules and closed vocabularies, no I/O, no
framework imports. The services (application) and repositories (infrastructure)
speak this language, which keeps the blueprint's business rules testable in
isolation and stated EXACTLY once:

- A business is not a competitor merely because it appeared in search results
  (4.2): discovery creates CANDIDATES, never monitored sources.
- Monitoring begins only after explicit approval (FR-035, ADR-010): approval is
  an owner action, and it is the only path that ever creates a monitored source.
- Competitor records are separate from product categories (FR-033): one
  competitor may cover laptops AND smartphones without duplicate business
  records; coverage facts live in their own rows (FR-034, §8.7).
- Competitor data is separate from customer data (§8.7): competitors are never
  ``is_customer_owned``; the linked web source carries the flag from Phase 1.

Every rule violation is a PERMANENT input failure with a stable error code
(blueprint 18.1): the same denial fails with the same code everywhere and never
spends a retry.
"""

from __future__ import annotations

from enum import StrEnum

from marketpulse.domain.web_collection import validate_public_url

# --- closed vocabularies (service-validated, blueprint 4.1 principle) -------


class CompetitorLifecycle(StrEnum):
    """The §4.2 ladder, in order. ``rejected``/``removed`` are exits.

    ``candidate``: discovered but not yet verified. ``verified``: identity and
    website are reasonably supported by evidence. ``approved``: the owner
    approved this competitor (record kept). ``monitored``: a source schedule
    exists and collection is configured. ``paused``: record kept, no collection.
    ``rejected``: owner said no — never collected, never re-created from the
    same URL by discovery.
    """

    CANDIDATE = "candidate"
    VERIFIED = "verified"
    APPROVED = "approved"
    MONITORED = "monitored"
    PAUSED = "paused"
    REJECTED = "rejected"


class CompetitorClassification(StrEnum):
    """The owner's evidence-based label (4.2). NOT a discovery output."""

    DIRECT = "direct"
    ADJACENT = "adjacent"
    POTENTIAL = "potential"
    IRRELEVANT = "irrelevant"


class CompetitorOrigin(StrEnum):
    """Where the record came from: the owner, or the discovery workflow."""

    MANUAL = "manual"
    DISCOVERY = "discovery"


class CoverageStatus(StrEnum):
    """The honest answers of a per-category coverage row (FR-034, 8.2 style)."""

    VERIFIED = "verified"
    NOT_VERIFIED = "not_verified"
    UNKNOWN = "unknown"


class CoverageConfidence(StrEnum):
    """How strongly the evidence supports the coverage status."""

    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class DiscoveryEntryPath(StrEnum):
    """§8.6 paths. ``scheduled`` arrives with the recurring scheduler later."""

    GUIDED = "guided"
    QUESTION = "question"


class DiscoveryRequestStatus(StrEnum):
    """The §8.6 workflow states (terminal: owner_review stays until decided)."""

    REQUESTED = "requested"
    SEARCHING = "searching"
    CANDIDATES_FOUND = "candidates_found"
    VERIFYING = "verifying"
    OWNER_REVIEW = "owner_review"
    COMPLETED = "completed"


# --- stable error codes (blueprint 18.1): one producer, one code -----------

#: Name/URL/market failed validation (permanent input failure).
COMPETITOR_INVALID_INPUT = "COMPETITOR_INVALID_INPUT"
#: Another competitor in this organization already uses that canonical URL.
COMPETITOR_DUPLICATE_URL = "COMPETITOR_DUPLICATE_URL"
#: The competitor id is unknown to this organization (or a CSV/web-only view).
COMPETITOR_NOT_FOUND = "COMPETITOR_NOT_FOUND"
#: The lifecycle transition requested is not allowed from the current state.
COMPETITOR_INVALID_TRANSITION = "COMPETITOR_INVALID_TRANSITION"
#: A category slug that is not configured for this organization was referenced.
COMPETITOR_CATEGORY_UNKNOWN = "COMPETITOR_CATEGORY_UNKNOWN"
#: The competitor has no monitored source (yet) for an action that needs one.
COMPETITOR_NOT_MONITORED = "COMPETITOR_NOT_MONITORED"
#: A candidate must be verified before the owner can approve it.
COMPETITOR_UNVERIFIED = "COMPETITOR_UNVERIFIED"
#: No search provider is configured — discovery answers honestly (§8.6).
DISCOVERY_PROVIDER_UNCONFIGURED = "DISCOVERY_PROVIDER_UNCONFIGURED"
#: The discovery request id is unknown to this organization.
DISCOVERY_NOT_FOUND = "DISCOVERY_NOT_FOUND"


class CompetitorError(Exception):
    """A competitor/discovery rule violation — PERMANENT, never retried (18.2)."""

    def __init__(self, message: str, *, error_code: str) -> None:
        super().__init__(message)
        self.message = message
        self.error_code = error_code


# --- pure validators --------------------------------------------------------

_MAX_NAME_CHARS = 160
_MAX_MARKET_CHARS = 120
_MAX_NOTES_CHARS = 4_000


def validate_competitor_name(name: str) -> str:
    """A usable business name: 1..160 characters after trimming."""
    clean = (name or "").strip()
    if not clean or len(clean) > _MAX_NAME_CHARS:
        raise CompetitorError(
            "A competitor name of 1..160 characters is required.",
            error_code=COMPETITOR_INVALID_INPUT,
        )
    return clean


def validate_market(market: str | None) -> str | None:
    """Optional market text (city/country), bounded like the UI allows."""
    if market is None:
        return None
    clean = market.strip()
    if not clean:
        return None
    if len(clean) > _MAX_MARKET_CHARS:
        raise CompetitorError(
            "The market text must be at most 120 characters.",
            error_code=COMPETITOR_INVALID_INPUT,
        )
    return clean


def validate_notes(notes: str | None) -> str | None:
    """Optional free-text notes, bounded (never silently truncated)."""
    if notes is None:
        return None
    clean = notes.strip()
    if not clean:
        return None
    if len(clean) > _MAX_NOTES_CHARS:
        raise CompetitorError(
            "Notes must be at most 4000 characters.",
            error_code=COMPETITOR_INVALID_INPUT,
        )
    return clean


def normalize_competitor_url(url: str | None) -> str | None:
    """The canonical-website shape used for dedupe and monitoring.

    http/https only (the same rule the fetcher enforces later), whitespace
    trimmed, scheme+host+path+query preserved, no fragment/credentials — the
    EXACT normalization of Phase 6's ``validate_public_url`` so the dedupe
    index and the monitored source see the same string. ``None``/empty is
    allowed: a name-only competitor is a valid (if weaker) record.
    """
    if url is None:
        return None
    clean = (url or "").strip()
    if not clean:
        return None
    try:
        parts = validate_public_url(clean)
    except Exception as exc:  # UrlPolicyError — one stable code for callers
        raise CompetitorError(
            str(getattr(exc, "message", exc)),
            error_code=COMPETITOR_INVALID_INPUT,
        ) from None
    # Canonical form: no trailing slash (a site serves the same page either
    # way, and "one business, one record" must not hinge on a slash).
    path = (parts.path or "").rstrip("/")
    normalized = f"{parts.scheme}://{parts.netloc}{path}"
    if parts.query:
        normalized += f"?{parts.query}"
    return normalized
