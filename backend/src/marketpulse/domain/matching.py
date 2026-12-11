"""Product matching domain (Phase 8, blueprint 10.1 + FR-037..039 semantics).

The LAYERED, DETERMINISTIC match engine (10.1). Rules of the house:

- **No LLM and no fuzzy guess is ever authoritative**: deterministic identifiers,
  rules and human review govern accepted matches (10.1). Title tokens are
  SUPPORTING evidence only — they can raise or lower a score but never alone
  produce `exact`.
- The engine returns one of `exact | probable | ambiguous | unmatched` with a
  score, the method that produced it, the matched fields, and the conflicts.
  Human decisions later map a proposal to `confirmed | rejected` (service
  layer); `unmatched` is a RESULT, not a row — an unmatched listing simply has
  no match.
- **Variant comparability is a hard guard**: when both sides carry a
  category-specific variant fact (capacity/display/color, parsed by the Phase 3
  normalizers) and they DIFFER, the best possible outcome is `ambiguous` with
  the conflict recorded — a 512GB competitor offer must never auto-confirm as
  the 256GB customer product.
- Brand mismatch is a hard stop (different manufacturers are not the same
  product, whatever the title says).

This module is PURE: no I/O, no frameworks — the services and repositories
speak its language.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from typing import Any

from marketpulse.domain.normalization import (
    identity_key,
    normalize_identifier,
    normalize_text,
    parse_capacity_gb,
    parse_display_inches,
)

# --- closed vocabularies ------------------------------------------------------


class MatchType(StrEnum):
    """The 10.1 ladder. `unmatched` is a result, never a persisted row."""

    EXACT = "exact"
    PROBABLE = "probable"
    AMBIGUOUS = "ambiguous"
    UNMATCHED = "unmatched"
    REJECTED = "rejected"


class MatchStatus(StrEnum):
    """Lifecycle of a persisted proposal: machine-proposed → human-decided."""

    CONFIRMED = "confirmed"
    PENDING = "pending"
    REJECTED = "rejected"


class MatchMethod(StrEnum):
    """HOW the score was produced (recorded on every row — reproducible)."""

    IDENTIFIER = "identifier"  # L1: gtin/sku exact on both sides
    IDENTITY = "identity"  # L2: brand + normalized canonical model
    RULES = "rules"  # L3/L4: model/attribute/title scoring


# --- stable error codes (18.1) ----------------------------------------------

#: The listing id is unknown to this organization (or not visible).
MATCH_LISTING_NOT_FOUND = "MATCH_LISTING_NOT_FOUND"
#: The match row is unknown to this organization.
MATCH_NOT_FOUND = "MATCH_NOT_FOUND"
#: A transition the row does not allow (confirm a rejected row, etc.).
MATCH_INVALID_TRANSITION = "MATCH_INVALID_TRANSITION"
#: The listing belongs to a customer-owned source (nothing to match).
MATCH_NOT_COMPETITOR = "MATCH_NOT_COMPETITOR"

# --- score thresholds (fixed constants: reproducible, versioned in code) -----

#: Token-overlap floor below which the pair is simply unmatched.
SCORE_UNMATCHED_BELOW = Decimal("0.55")
#: At/above this score the rules ladder says `probable` (auto-confirmed).
SCORE_PROBABLE_MIN = Decimal("0.80")
#: Partial credit for a title-token overlap (supporting evidence only).
TITLE_TOKEN_WEIGHT = Decimal("0.20")
#: Partial credit for shared category-attribute facts (capacity/display/color).
ATTRIBUTE_WEIGHT = Decimal("0.30")
#: Partial credit for a normalized-model token overlap.
MODEL_TOKEN_WEIGHT = Decimal("0.50")


@dataclass(frozen=True, slots=True)
class MatchCandidate:
    """One side of a comparison — a product fact bundle (10.1 inputs).

    `is_customer_owned` marks which side is the catalogue: the engine never
    scores two competitor listings against each other.
    """

    product_id: str
    category_slug: str
    brand: str
    canonical_model: str | None
    sku: str | None
    gtin: str | None
    attributes: dict[str, Any] = field(default_factory=dict)
    title: str | None = None
    is_customer_owned: bool = False


@dataclass(frozen=True, slots=True)
class MatchResult:
    """The engine's verdict for one pair (10.1 return contract)."""

    match_type: MatchType
    score: Decimal
    method: MatchMethod
    matched_fields: tuple[str, ...]
    conflicts: tuple[str, ...]
    detail: dict[str, Any] = field(default_factory=dict)


class MatchError(Exception):
    """A matching rule violation — PERMANENT, never retried (18.2)."""

    def __init__(self, message: str, *, error_code: str) -> None:
        super().__init__(message)
        self.message = message
        self.error_code = error_code


# --- pure helpers -------------------------------------------------------------


def _tokens(value: str | None) -> frozenset[str]:
    """Normalized word tokens of a title/model string (order-free)."""
    if not value:
        return frozenset()
    return frozenset(t for t in normalize_text(value).split() if t)


def _as_number(raw: object) -> Decimal | None:
    """A numeric fact as Decimal: numbers pass through, numeric strings parse.

    The Phase 3 parsers are string-oriented by contract ("512 GB"); the
    attribute KEYS carry the unit here (``storage_gb`` is GB, ``display_inches``
    is inches), so a bare number is already the fact in that unit — and a
    unit-bearing string parses through the same parser the CSV path uses.
    """
    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float, Decimal)):
        return Decimal(str(raw))
    if isinstance(raw, str):
        stripped = raw.strip()
        try:
            return Decimal(stripped)
        except Exception:
            return None
    return None


def _variant_facts(category_slug: str, attributes: dict[str, Any]) -> dict[str, str]:
    """The category-specific facts that define a VARIANT (like-for-like guard).

    Deterministic: capacity in GB, display in inches, color as normalized
    text. Numbers are facts in the key's unit; strings parse through the
    Phase 3 parsers ("512 GB", "1TB", "15.6-inch"). Only facts BOTH sides
    know can ever conflict — absence is honest unknown, never a mismatch.
    """
    facts: dict[str, str] = {}
    raw_capacity = attributes.get("storage_gb")
    if raw_capacity is None:
        raw_capacity = attributes.get("capacity")
    if isinstance(raw_capacity, str):
        capacity = parse_capacity_gb(raw_capacity)
    else:
        capacity = _as_number(raw_capacity)
    if capacity is not None:
        facts["capacity"] = str(capacity.normalize())
    raw_display = attributes.get("display_inches")
    if isinstance(raw_display, str):
        display = parse_display_inches(raw_display)
    else:
        display = _as_number(raw_display)
    if display is not None:
        facts["display"] = str(display.normalize())
    color = attributes.get("color")
    if color:
        facts["color"] = normalize_text(str(color))
    return facts


def variant_key(category_slug: str, attributes: dict[str, Any]) -> str:
    """The deterministic variant bucket key (price intelligence comparability).

    Same (category, variant_key) = like-for-like; a DIFFERENT key is a
    different variant whose prices must never be combined or averaged
    (blueprint 10.2: no bundle-vs-base without explicit normalization).
    """
    facts = _variant_facts(category_slug, attributes)
    if not facts:
        return "base"
    joined = ",".join(f"{k}={facts[k]}" for k in sorted(facts))
    return f"base[{joined}]"


def _attribute_agreement(
    left: dict[str, str], right: dict[str, str]
) -> tuple[Decimal, tuple[str, ...], tuple[str, ...]]:
    """Shared-fact agreement: score fraction + matched + conflicted names."""
    matched: list[str] = []
    conflicts: list[str] = []
    shared = [k for k in sorted(set(left) & set(right))]
    if not shared:
        return Decimal("0"), (), ()
    for key in shared:
        if left[key] == right[key]:
            matched.append(key)
        else:
            conflicts.append(key)
    score = Decimal(len(matched)) / Decimal(len(shared))
    return score, tuple(matched), tuple(conflicts)


def _jaccard(left: frozenset[str], right: frozenset[str]) -> Decimal:
    """Token overlap as a 0..1 fraction (title/model supporting evidence)."""
    if not left or not right:
        return Decimal("0")
    union = len(left | right)
    if union == 0:
        return Decimal("0")
    return Decimal(len(left & right)) / Decimal(union)


def score_match(competitor: MatchCandidate, customer: MatchCandidate) -> MatchResult:
    """The layered engine (10.1). Pure: same inputs, same verdict, always."""
    # Hard guard 0: category must agree — a phone is never a laptop.
    if competitor.category_slug != customer.category_slug:
        return MatchResult(
            match_type=MatchType.UNMATCHED,
            score=Decimal("0"),
            method=MatchMethod.RULES,
            matched_fields=(),
            conflicts=("category",),
            detail={"reason": "category mismatch"},
        )
    # Hard guard 1: brand must agree (normalized).
    comp_brand = normalize_text(competitor.brand)
    cust_brand = normalize_text(customer.brand)
    if comp_brand != cust_brand:
        return MatchResult(
            match_type=MatchType.UNMATCHED,
            score=Decimal("0"),
            method=MatchMethod.RULES,
            matched_fields=(),
            conflicts=("brand",),
            detail={"reason": "brand mismatch"},
        )

    matched_fields: list[str] = []
    conflicts: list[str] = []

    # --- L1: trustworthy identifiers (both sides must know the value) -------
    for id_field in ("gtin", "sku"):
        comp_id = normalize_identifier(getattr(competitor, id_field) or "")
        cust_id = normalize_identifier(getattr(customer, id_field) or "")
        if not (comp_id and cust_id):
            continue
        # Identifier equality is decisive — but a VARIANT conflict still caps
        # the verdict: same GTIN with different stated facts is a data
        # conflict, not a free pass (10.1: conflicting candidates go to review).
        if comp_id == cust_id:
            matched_fields.append(id_field)
            attr_score, attr_matched, attr_conflicts = _attribute_agreement(
                _variant_facts(competitor.category_slug, competitor.attributes),
                _variant_facts(customer.category_slug, customer.attributes),
            )
            matched_fields.extend(attr_matched)
            conflicts.extend(attr_conflicts)
            if attr_conflicts:
                return MatchResult(
                    match_type=MatchType.AMBIGUOUS,
                    score=Decimal("0.90"),
                    method=MatchMethod.IDENTIFIER,
                    matched_fields=tuple(matched_fields),
                    conflicts=tuple(conflicts),
                    detail={"reason": f"{id_field} equal but variant facts conflict"},
                )
            return MatchResult(
                match_type=MatchType.EXACT,
                score=Decimal("1.00"),
                method=MatchMethod.IDENTIFIER,
                matched_fields=tuple(matched_fields),
                conflicts=(),
                detail={"reason": f"{id_field} equal"},
            )
        # A KNOWN identifier that differs is decisive NEGATIVE evidence.
        return MatchResult(
            match_type=MatchType.UNMATCHED,
            score=Decimal("0"),
            method=MatchMethod.IDENTIFIER,
            matched_fields=(),
            conflicts=(id_field,),
            detail={"reason": f"{id_field} differs"},
        )

    # --- L2: brand + normalized canonical model ------------------------------
    comp_model = normalize_text(competitor.canonical_model or "")
    cust_model = normalize_text(customer.canonical_model or "")
    if comp_model and cust_model and comp_model == cust_model:
        matched_fields.append("canonical_model")
        attr_score, attr_matched, attr_conflicts = _attribute_agreement(
            _variant_facts(competitor.category_slug, competitor.attributes),
            _variant_facts(customer.category_slug, customer.attributes),
        )
        matched_fields.extend(attr_matched)
        conflicts.extend(attr_conflicts)
        if attr_conflicts:
            # Same model, different stated variant → human review (10.1).
            return MatchResult(
                match_type=MatchType.AMBIGUOUS,
                score=Decimal("0.90"),
                method=MatchMethod.IDENTITY,
                matched_fields=tuple(matched_fields),
                conflicts=tuple(conflicts),
                detail={"reason": "model equal but variant facts conflict"},
            )
        return MatchResult(
            match_type=MatchType.EXACT,
            score=Decimal("1.00"),
            method=MatchMethod.IDENTITY,
            matched_fields=tuple(matched_fields),
            conflicts=(),
            detail={"reason": "brand + canonical model equal"},
        )

    # --- L3/L4: scored rules (model tokens + attributes + title support) ----
    model_overlap = _jaccard(_tokens(competitor.canonical_model), _tokens(customer.canonical_model))
    attr_score, attr_matched, attr_conflicts = _attribute_agreement(
        _variant_facts(competitor.category_slug, competitor.attributes),
        _variant_facts(customer.category_slug, customer.attributes),
    )
    title_overlap = _jaccard(_tokens(competitor.title), _tokens(customer.title))
    score = (
        model_overlap * MODEL_TOKEN_WEIGHT
        + attr_score * ATTRIBUTE_WEIGHT
        + title_overlap * TITLE_TOKEN_WEIGHT
    ) / (MODEL_TOKEN_WEIGHT + ATTRIBUTE_WEIGHT + TITLE_TOKEN_WEIGHT)
    matched_fields.extend(attr_matched)
    conflicts.extend(attr_conflicts)
    if model_overlap > 0:
        matched_fields.append("model_tokens")
    if title_overlap > 0:
        matched_fields.append("title_tokens")

    if conflicts and score >= SCORE_UNMATCHED_BELOW:
        # Any variant conflict caps the verdict at AMBIGUOUS: never auto-confirm
        # a pair whose stated facts disagree (like-for-like guard, 10.2).
        return MatchResult(
            match_type=MatchType.AMBIGUOUS,
            score=score,
            method=MatchMethod.RULES,
            matched_fields=tuple(matched_fields),
            conflicts=tuple(conflicts),
            detail={"reason": "scored candidate with variant conflicts"},
        )
    if score >= SCORE_PROBABLE_MIN:
        return MatchResult(
            match_type=MatchType.PROBABLE,
            score=score,
            method=MatchMethod.RULES,
            matched_fields=tuple(matched_fields),
            conflicts=tuple(conflicts),
            detail={"reason": "rules score at/above the probable threshold"},
        )
    if score >= SCORE_UNMATCHED_BELOW:
        return MatchResult(
            match_type=MatchType.AMBIGUOUS,
            score=score,
            method=MatchMethod.RULES,
            matched_fields=tuple(matched_fields),
            conflicts=tuple(conflicts),
            detail={"reason": "rules score in the review band"},
        )
    return MatchResult(
        match_type=MatchType.UNMATCHED,
        score=score,
        method=MatchMethod.RULES,
        matched_fields=tuple(matched_fields),
        conflicts=tuple(conflicts),
        detail={"reason": "score below the review band"},
    )


def best_matches(competitor: MatchCandidate, customers: list[MatchCandidate]) -> list[MatchResult]:
    """Score one competitor against every customer candidate, best first.

    Ambiguous ties stay ambiguous on purpose: the REVIEW QUEUE, not the
    engine, decides which candidate wins (10.1 layer 6).
    """
    results = [score_match(competitor, candidate) for candidate in customers]
    ranked = sorted(
        range(len(results)),
        key=lambda i: (results[i].score, -i),
        reverse=True,
    )
    return [results[i] for i in ranked]


def reproducible_identity_key(
    *, category_slug: str, brand: str, model: str, variant: str | None
) -> str:
    """The identity key EXACTLY as Phase 3 builds it (re-exported contract)."""
    return identity_key(category_slug=category_slug, brand=brand, model=model, variant=variant)
