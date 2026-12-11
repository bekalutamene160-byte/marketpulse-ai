"""Customer voice domain (Phase 10, blueprint §10.3 + FR-051/052/053 + §7.4).

The rules of the house, stated once:

- **Only permitted sources** (FR-051): every item carries a non-empty
  ``permission_basis`` (what the source's terms allow), its URL, its published
  date, and the sample it belongs to — provenance travels with the text.
- **Privacy filtering happens at INGESTION, before storage** (§10.3): emails,
  phone numbers, and URLs are stripped from the text; what is stored is the
  sanitized evidence. Nothing raw ever reaches the database.
- **Themes are DERIVED interpretation** (FR-052): the deterministic,
  versioned lexicon extractor links every theme to the underlying item ids —
  an insight without its evidence links is invalid by construction. Stance is
  computed from a lexicon, never asserted. The method string and limitations
  travel with every theme.
- **Observed vs inferred is a data-level distinction** (FR-053): items are the
  observed evidence; themes are the inference. The API and UI keep them in
  separate sections, and the read layer returns item TEXT only where the
  source permits reuse — otherwise metadata only.
- **Reviews are public signals, not representative surveys** (§10.3): small
  samples (< 5 items) are labelled; the limitations text says so everywhere.

This module is PURE: no I/O, no frameworks.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum

from marketpulse.domain.web_collection import UrlPolicyError, validate_public_url

# --- closed vocabularies ------------------------------------------------------


class Stance(StrEnum):
    """The theme's stance (§10.3's sentiment/stance)."""

    POSITIVE = "positive"
    NEGATIVE = "negative"
    MIXED = "mixed"
    NEUTRAL = "neutral"


#: Below this, samples are labelled small (§10.3: "small non-random sample").
SMALL_SAMPLE_THRESHOLD = 5

#: The limitations text that travels with every derived theme (§10.3).
THEME_LIMITATIONS = (
    "Themes are derived by deterministic keyword matching (lexicon v1), not "
    "human judgement. Reviews are public signals, not representative surveys; "
    "do not infer a whole market's preference from this sample."
)


# --- stable error codes (18.1) -------------------------------------------------

FEEDBACK_INVALID_PAYLOAD = "FEEDBACK_INVALID_PAYLOAD"
FEEDBACK_NOT_FOUND = "FEEDBACK_NOT_FOUND"
FEEDBACK_THEME_NOT_FOUND = "FEEDBACK_THEME_NOT_FOUND"


class FeedbackError(Exception):
    """A feedback rule violation — PERMANENT, never retried (18.2)."""

    def __init__(self, message: str, *, error_code: str) -> None:
        super().__init__(message)
        self.message = message
        self.error_code = error_code


# --- privacy/content filtering (§10.3, BEFORE storage) --------------------------

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_PHONE = re.compile(r"(?:\+?\d[\d\s().-]{7,}\d)")
_URL = re.compile(r"https?://\S+|www\.\S+")


def sanitize_text(raw: str) -> str:
    """Strip PII (emails, phone-like digit runs, URLs) and collapse whitespace.

    This runs at INGESTION — the database never sees raw text (§10.3's
    "privacy/content filtering" stage).
    """
    text = _URL.sub(" ", raw)
    text = _EMAIL.sub(" ", text)
    text = _PHONE.sub(" ", text)
    return " ".join(text.split()).strip()


# --- the normalized contract (ADR-011) ------------------------------------------


@dataclass(frozen=True, slots=True)
class FeedbackItemPayload:
    """One permitted feedback item (a review, a discussion post)."""

    source_name: str
    source_url: str | None
    external_ref: str  # the source's own id — the dedupe identity
    published_at: date
    text: str  # RAW here; sanitized before storage
    permission_basis: str  # FR-051: why collecting this is permitted
    reuse_permitted: bool  # whether short excerpts may be displayed
    product_id: uuid.UUID | None  # association (§10.3's association stage)
    category_slug: str | None


def validate_payload(payload: FeedbackItemPayload) -> list[str]:
    """The FR-051 contract as validation errors (empty list = valid)."""
    problems: list[str] = []
    if not payload.source_name.strip():
        problems.append("source_name is required")
    manual_source = payload.source_name.strip().casefold() in {"manual", "manual entry"}
    if manual_source and not payload.source_url:
        problems.append("source_url is required for manual feedback entries")
    if not payload.external_ref.strip():
        problems.append("external_ref is required (the source's own id)")
    if not payload.text.strip():
        problems.append("text is required")
    if not payload.permission_basis.strip():
        problems.append("permission_basis is required (FR-051)")
    if payload.source_url is not None:
        try:
            validate_public_url(payload.source_url)
        except UrlPolicyError:
            problems.append("source_url must be a public http(s) URL without embedded credentials")
    if payload.product_id is None and payload.category_slug is None:
        problems.append("associate the item with a product or a category")
    return problems


def dedupe_key(source_name: str, external_ref: str) -> str:
    return f"feedback:{source_name.strip().lower()}:{external_ref.strip()}"


def scope_key(*, product_id: uuid.UUID | None, category_slug: str | None) -> str:
    """The theme scope as a stable string (NULLs break SQL UNIQUEs)."""
    if product_id is not None:
        return f"product:{product_id}"
    if category_slug is not None:
        return f"category:{category_slug}"
    return "global"


# --- deterministic theme extraction (ADR-009: Python, not a model) --------------

#: Theme label -> keywords that indicate it (v1 lexicon; small and honest).
_THEME_LEXICON: dict[str, tuple[str, ...]] = {
    "battery life": ("battery", "charge", "charging", "drain"),
    "performance": ("slow", "lag", "fast", "performance", "speed"),
    "build quality": ("build", "hinge", "sturdy", "flimsy", "quality"),
    "keyboard": ("keyboard", "keys", "keypad", "typing"),
    "display": ("screen", "display", "resolution", "brightness"),
    "price and value": ("price", "expensive", "worth", "value", "overpriced"),
    "noise": ("noise", "fan", "loud", "quiet"),
    "support": ("support", "warranty", "service", "rma"),
}

_POSITIVE_WORDS: frozenset[str] = frozenset(
    {"great", "good", "love", "excellent", "solid", "happy", "impressed", "reliable", "worth"}
)
_NEGATIVE_WORDS: frozenset[str] = frozenset(
    {
        "bad",
        "terrible",
        "hate",
        "awful",
        "broke",
        "broken",
        "disappointed",
        "slow",
        "flimsy",
        "poor",
    }
)

#: The extractor version recorded on every theme (FR-052's method/model version).
EXTRACTOR_VERSION = 1
EXTRACTOR_METHOD = "keyword-lexicon"


@dataclass(frozen=True, slots=True)
class ExtractedTheme:
    """One theme the extractor derived from a set of items (FR-052)."""

    theme: str
    stance: str  # Stance value
    sample_size: int
    evidence_item_ids: tuple[uuid.UUID, ...]
    confidence: Decimal
    is_small_sample: bool


def _stance_words_of(text: str) -> tuple[int, int]:
    """(positive_count, negative_count) sentiment words in one item's text."""
    words = re.findall(r"[a-z']+", text.lower())
    return (
        sum(1 for w in words if w in _POSITIVE_WORDS),
        sum(1 for w in words if w in _NEGATIVE_WORDS),
    )


def _stance_of(text: str) -> str:
    """One item's stance: the sentiment words in ITS text (never the theme
    keywords — v1's first draft made everything neutral that way)."""
    positive, negative = _stance_words_of(text)
    if positive > 0 and negative > 0:
        return Stance.MIXED.value
    if positive > 0:
        return Stance.POSITIVE.value
    if negative > 0:
        return Stance.NEGATIVE.value
    return Stance.NEUTRAL.value


def _majority_stance(stances: list[str]) -> str:
    """The theme's stance: majority of its items'; a tie (or any mixed
    presence alongside its opposite) resolves honestly to mixed."""
    positives = stances.count(Stance.POSITIVE.value)
    negatives = stances.count(Stance.NEGATIVE.value)
    if positives and negatives or stances.count(Stance.MIXED.value) and (positives or negatives):
        return Stance.MIXED.value
    if positives > negatives:
        return Stance.POSITIVE.value
    if negatives > positives:
        return Stance.NEGATIVE.value
    if stances.count(Stance.MIXED.value) > 0:
        return Stance.MIXED.value
    return Stance.NEUTRAL.value


def _confidence_of(sample_size: int) -> Decimal:
    """Deterministic and monotone: more items, more confidence, capped at 1.

    sqrt(n/25) reaches 1.0 at 25 items — a transparent, documented curve, not
    a magic number (§10.3's confidence with methodology).
    """
    if sample_size <= 0:
        return Decimal("0")
    ratio = Decimal(sample_size) / Decimal(25)
    root = ratio.sqrt().quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
    return min(root, Decimal("1.0000"))


def extract_themes(
    items: list[tuple[uuid.UUID, str]],
) -> list[ExtractedTheme]:
    """Derive themes from (item_id, sanitized_text) pairs — DETERMINISTIC.

    Same items → same themes, always (ADR-009). Every theme links the item ids
    it came from (FR-052). Items matching no theme contribute nothing — the
    honest outcome is fewer themes, not invented ones.
    """
    matches: dict[str, dict[uuid.UUID, str]] = {}
    for item_id, text in items:
        words = set(re.findall(r"[a-z']+", text.lower()))
        for theme, keywords in _THEME_LEXICON.items():
            if words.intersection(keywords):
                matches.setdefault(theme, {})[item_id] = text
    themes: list[ExtractedTheme] = []
    for theme in sorted(matches):  # sorted for deterministic order
        per_item = matches[theme]
        stance = _majority_stance([_stance_of(text) for text in per_item.values()])
        sample_size = len(per_item)
        themes.append(
            ExtractedTheme(
                theme=theme,
                stance=stance,
                sample_size=sample_size,
                evidence_item_ids=tuple(sorted(per_item)),
                confidence=_confidence_of(sample_size),
                is_small_sample=sample_size < SMALL_SAMPLE_THRESHOLD,
            )
        )
    return themes


@dataclass(frozen=True, slots=True)
class FeedbackItemSnapshot:
    """One ``feedback_items`` row (read shape)."""

    id: uuid.UUID
    organization_id: uuid.UUID
    source_name: str
    source_url: str | None
    external_ref: str
    published_at: date
    text: str  # SANITIZED text (privacy filtering happened at ingestion)
    permission_basis: str
    reuse_permitted: bool
    product_id: uuid.UUID | None
    category_slug: str | None
    collected_at: datetime
    created_at: datetime


@dataclass(frozen=True, slots=True)
class FeedbackThemeSnapshot:
    """One ``feedback_themes`` row (read shape, FR-052's links included)."""

    id: uuid.UUID
    organization_id: uuid.UUID
    theme: str
    stance: str
    sample_size: int
    method: str
    extractor_version: int
    evidence_item_ids: list[str]
    confidence: str
    is_small_sample: bool
    limitations: str
    scope_key: str
    product_id: uuid.UUID | None
    category_slug: str | None
    created_at: datetime
