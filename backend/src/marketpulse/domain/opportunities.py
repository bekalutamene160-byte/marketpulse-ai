"""The opportunity engine domain (Phase 11, blueprint §10.5 + FR-060..064 + §7.4).

The rules of the house, stated once:

- **Deterministic and versioned** (FR-060, ADR-009): the score is pure
  arithmetic over the factor values and weights — same inputs, same score,
  forever, under ``SCORE_VERSION``. The engine never calls a model.
- **Score and confidence are SEPARATE** (FR-062): the score says how attractive
  the opportunity looks under the owner's configured weights; confidence says
  how much to trust the evidence underneath (coverage, samples, freshness,
  corroboration). They are different numbers with different meanings.
- **Missing evidence lowers confidence, never invents values** (FR-063):
  a factor without data is flagged ``missing``, contributes 0 to the weighted
  sum, and its weight is EXCLUDED from the denominator — so a missing factor
  neither drags the score down nor fakes a contribution. Confidence drops
  because the available-weight share shrinks. The two factors that need
  cost/margin/stock data (maturity/availability, price-position) are missing
  in v1 by DESIGN: §10.5's rule "if cost/margin/stock data is absent, do not
  invent profitability" is enforced structurally — no code path can emit a
  profit or revenue claim.
- **Weights are configuration, not immutable facts** (FR-061): the owner's
  settings carry per-factor weights (validated non-negative, at least one
  positive); the defaults live here and are displayed with the breakdown.
- **Every opportunity explains itself** (FR-064): why it appeared, assumptions,
  limitations, the recommended next validation step, and the calculation
  version are built deterministically from the factor inputs.
- **The owner's review outranks the engine**: candidates are born ``new`` and
  move through ``under_review`` to ``accepted``/``rejected``; a rejected
  candidate is never resurrected by a refresh.

This module is PURE: no I/O, no frameworks.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum

# --- the score contract ---------------------------------------------------------

#: Bump on every change to the formula or factor definitions (FR-060/FR-064).
SCORE_VERSION = 1


class FactorKey(StrEnum):
    """The §10.5 candidate factors (weights are configuration)."""

    #: Local assortment gap / competitor coverage gap.
    LOCAL_GAP = "local_gap"
    #: Customer feedback unmet-need signal (negative themes, Phase 10).
    FEEDBACK_UNMET_NEED = "feedback_unmet_need"
    #: Global trend momentum and relevance (Phase 10 signals).
    TREND_MOMENTUM = "trend_momentum"
    #: Product/technology maturity and availability evidence (needs availability
    #: data — missing in v1 by design, FR-063).
    MATURITY_AVAILABILITY = "maturity_availability"
    #: Retailer strategic fit — the owner's own strategic input.
    BUSINESS_FIT = "business_fit"
    #: Price-position feasibility — only where comparable prices AND margin/cost
    #: information exist (absent in v1 by design; never invented, §10.5).
    PRICE_POSITION = "price_position"


#: §10.5's default weights (configuration seeds; the owner can tune them).
DEFAULT_WEIGHTS: dict[str, float] = {
    FactorKey.LOCAL_GAP.value: 0.25,
    FactorKey.FEEDBACK_UNMET_NEED.value: 0.30,
    FactorKey.TREND_MOMENTUM.value: 0.20,
    FactorKey.MATURITY_AVAILABILITY.value: 0.10,
    FactorKey.BUSINESS_FIT.value: 0.10,
    FactorKey.PRICE_POSITION.value: 0.05,
}

#: Review status vocabulary (§13.7's review status; ADR-010's approval spirit).
NEW = "new"
UNDER_REVIEW = "under_review"
ACCEPTED = "accepted"
REJECTED = "rejected"
STATUSES: tuple[str, ...] = (NEW, UNDER_REVIEW, ACCEPTED, REJECTED)
#: Statuses a refresh must PRESERVE (the owner's judgement is not overwritten).
PROTECTED_STATUSES: tuple[str, ...] = (ACCEPTED, REJECTED, UNDER_REVIEW)


class OpportunityError(Exception):
    """An opportunity rule violation — PERMANENT, never retried (18.2)."""


# --- inputs (gathered by the ports layer from REAL verified data) ----------------


@dataclass(frozen=True, slots=True)
class CategoryInputs:
    """Everything the engine knows about ONE fit category (all real data)."""

    category_slug: str
    display_name: str
    #: The owner's strategic fit for this category, 0..1 (their input).
    business_fit: float
    #: Own catalogue products in the category (the local gap signal).
    product_count: int
    #: Negative feedback themes for the category (Phase 10): (theme, sample_size).
    negative_themes: tuple[tuple[str, int], ...]
    #: Positive feedback themes — CONTRARY evidence for an unmet-need story.
    positive_themes: tuple[tuple[str, int], ...]
    #: Trend signals matching the category: (topic, value 0-100, is_small_sample).
    trend_signals: tuple[tuple[str, float, bool], ...]
    #: When the newest gathered evidence was collected (None = none yet). The
    #: provider only gathers RECENT evidence; this makes freshness computable.
    newest_evidence_at: datetime | None
    # Provenance is separate from scoring inputs: it makes every derived
    # evidence card traceable without changing the deterministic score.
    feedback_evidence: tuple[dict[str, object], ...] = ()
    trend_evidence: tuple[dict[str, object], ...] = ()


# --- factor computation -----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Factor:
    """One factor's contribution, fully displayed (FR-061's breakdown)."""

    key: str
    value: float  # normalized 0..1; 0.0 when missing
    weight: float
    available: bool  # False = missing data (FR-063)
    missing_reason: str | None
    input_summary: str


def _norm(value: float, cap: float) -> float:
    """Linear normalization to 0..1 with a saturation cap (deterministic)."""
    if cap <= 0:
        return 0.0
    return min(1.0, max(0.0, value / cap))


def compute_factors(inputs: CategoryInputs) -> list[Factor]:
    """The six §10.5 factors for one category — every rule visible."""
    factors: list[Factor] = []

    # Local assortment gap: fewer own products = bigger gap (saturates at 5).
    gap = max(0.0, 1.0 - inputs.product_count / 5)  # saturates at 5 products
    factors.append(
        Factor(
            key=FactorKey.LOCAL_GAP.value,
            value=gap,
            weight=0.0,  # weights are applied by score(); values only here
            available=True,
            missing_reason=None,
            input_summary=f"{inputs.product_count} own product(s) in category",
        )
    )

    # Feedback unmet-need: negative-theme item volume (saturates at 20 items);
    # positive themes are the CONTRARY signal (shown in the evidence links).
    negative_items = sum(size for _, size in inputs.negative_themes)
    factors.append(
        Factor(
            key=FactorKey.FEEDBACK_UNMET_NEED.value,
            value=_norm(negative_items, 20),
            weight=0.0,
            available=len(inputs.negative_themes) > 0,
            missing_reason=None
            if inputs.negative_themes
            else "no feedback themes collected for this category yet",
            input_summary=(
                f"{len(inputs.negative_themes)} negative theme(s), {negative_items} item(s)"
                + (
                    f"; contrary: {len(inputs.positive_themes)} positive theme(s)"
                    if inputs.positive_themes
                    else ""
                )
            ),
        )
    )

    # Trend momentum: best matching signal's value / 100 (§10.4: relative
    # interest, never sales). Small samples are flagged in the narrative.
    if inputs.trend_signals:
        best = max(inputs.trend_signals, key=lambda t: t[1])
        factors.append(
            Factor(
                key=FactorKey.TREND_MOMENTUM.value,
                value=_norm(best[1], 100),
                weight=0.0,
                available=True,
                missing_reason=None,
                input_summary=(
                    f"trend '{best[0]}' at {best[1]:.1f}/100"
                    + (" (small sample)" if best[2] else "")
                ),
            )
        )
    else:
        factors.append(
            Factor(
                key=FactorKey.TREND_MOMENTUM.value,
                value=0.0,
                weight=0.0,
                available=False,
                missing_reason="no trend signals match this category yet",
                input_summary="no matching trend signal",
            )
        )

    # Maturity/availability: needs availability evidence no connector provides
    # yet — missing by design (FR-063 demonstrated with REAL missing data).
    factors.append(
        Factor(
            key=FactorKey.MATURITY_AVAILABILITY.value,
            value=0.0,
            weight=0.0,
            available=False,
            missing_reason=(
                "availability evidence requires a connected source (not configured in this release)"
            ),
            input_summary="no availability data",
        )
    )

    # Business fit: the owner's own strategic input (always available when the
    # category is in the fit list — that is the entry condition).
    factors.append(
        Factor(
            key=FactorKey.BUSINESS_FIT.value,
            value=_norm(inputs.business_fit, 1),
            weight=0.0,
            available=True,
            missing_reason=None,
            input_summary=f"owner-set fit {inputs.business_fit:.2f}",
        )
    )

    # Price-position: §10.5 — "only where comparable prices and margin/cost
    # information exist". Margin/cost data is absent in v1: missing, never
    # invented. No code path below can produce a profit/revenue claim.
    factors.append(
        Factor(
            key=FactorKey.PRICE_POSITION.value,
            value=0.0,
            weight=0.0,
            available=False,
            missing_reason=(
                "requires comparable prices AND margin/cost data (absent in this release)"
            ),
            input_summary="no margin/cost data",
        )
    )
    return factors


def validate_weights(weights: dict[str, float]) -> list[str]:
    """FR-061's configurability contract as validation errors."""
    problems: list[str] = []
    for key in weights:
        if key not in {f.value for f in FactorKey}:
            problems.append(f"unknown factor {key!r}")
    for key in {f.value for f in FactorKey}:
        value = weights.get(key)
        if value is None:
            problems.append(f"missing weight for {key!r}")
        elif value < 0:
            problems.append(f"weight for {key!r} cannot be negative")
    if not problems and sum(weights.get(f.value, 0) for f in FactorKey) <= 0:
        problems.append("at least one weight must be positive")
    return problems


# --- score + confidence (separate numbers, FR-062) -------------------------------


def score_of(factors: list[Factor], weights: dict[str, float]) -> float:
    """100 * weighted_sum over AVAILABLE factors (missing weights excluded).

    The denominator is the weight share of available factors, so a missing
    factor neither punishes nor fakes the score — its cost lands on
    confidence, where it belongs (FR-063).
    """
    numerator = 0.0
    denominator = 0.0
    for factor in factors:
        weight = weights.get(factor.key, 0.0)
        if factor.available:
            numerator += weight * factor.value
            denominator += weight
    if denominator <= 0:
        return 0.0
    raw = 100.0 * numerator / denominator
    return float(Decimal(str(raw)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def confidence_of(
    factors: list[Factor],
    weights: dict[str, float],
    inputs: CategoryInputs,
) -> float:
    """The SEPARATE confidence calculation (§10.5's confidence factors).

    Components, all deterministic:
    - coverage: the share of factor weight backed by real data (FR-063);
    - sample: feedback volume vs the small-sample discipline (Phase 10's
      labelling), and trend sample honesty (no invented numbers);
    - corroboration: independent evidence streams whose factors are actually
      AVAILABLE (catalogue + feedback + trend = up to 3 in v1) — evidence with
      a missing factor cannot secretly boost confidence;
    - freshness: how recent the newest evidence is — full trust within 30
      days, linear decay to none at 180 days, a neutral 0.5 when nothing has
      been collected yet (never a fabricated date).
    """
    total_weight = sum(weights.get(f.key, 0.0) for f in factors)
    available_weight = sum(weights.get(f.key, 0.0) for f in factors if f.available)
    coverage = available_weight / total_weight if total_weight > 0 else 0.0

    # corroboration + sample derive from the FACTORS' availability, not the
    # raw inputs: evidence whose factor is missing must not secretly boost
    # confidence (the §10.5 no-double-counting rule, applied here too).
    available_keys = {f.key for f in factors if f.available}
    streams = sum(
        1
        for key in (
            FactorKey.LOCAL_GAP.value,
            FactorKey.FEEDBACK_UNMET_NEED.value,
            FactorKey.TREND_MOMENTUM.value,
        )
        if key in available_keys
    )
    corroboration = streams / 3

    negative_items = (
        sum(size for _, size in inputs.negative_themes)
        if FactorKey.FEEDBACK_UNMET_NEED.value in available_keys
        else 0
    )
    sample = _norm(negative_items, 10) if negative_items else 0.0

    if inputs.newest_evidence_at is None:
        freshness = 0.5  # neutral: no evidence yet, no invented date
    else:
        age_days = max(0.0, (datetime.now(UTC) - inputs.newest_evidence_at).total_seconds() / 86400)
        freshness = max(0.0, 1.0 - age_days / 180)

    raw = 0.4 * coverage + 0.2 * corroboration + 0.2 * sample + 0.2 * freshness
    return float(Decimal(str(raw)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


# --- reproducibility (the exit gate, as a checkable rule) -------------------------


def recompute_from_breakdown(
    breakdown: list[dict[str, object]], weights: dict[str, float]
) -> float:
    """Recompute the score from a STORED factor breakdown (the exit gate).

    The stored rows are dicts shaped like ``Factor.as_row()``; the score must
    be reproducible from them alone.
    """
    factors = [
        Factor(
            key=str(row["key"]),
            value=float(str(row["value"])),
            weight=0.0,
            available=bool(row["available"]),
            missing_reason=(
                str(row["missing_reason"]) if row.get("missing_reason") is not None else None
            ),
            input_summary=str(row.get("input_summary", "")),
        )
        for row in breakdown
    ]
    return score_of(factors, weights)


def factor_rows(factors: list[Factor], weights: dict[str, float]) -> list[dict[str, object]]:
    """The stored/wire shape of the breakdown — weight AT display time."""
    return [
        {
            "key": f.key,
            "value": round(f.value, 4),
            "weight": weights.get(f.key, 0.0),
            "available": f.available,
            "missing_reason": f.missing_reason,
            "input_summary": f.input_summary,
        }
        for f in factors
    ]


# --- narratives (FR-064: explanation, assumptions, limitations, next step) --------


def why_text(inputs: CategoryInputs, factors: list[Factor]) -> str:
    """`why this appeared` — deterministic from the inputs."""
    parts: list[str] = [f"Category '{inputs.display_name}' flagged by the engine because:"]
    gap = next(f for f in factors if f.key == FactorKey.LOCAL_GAP.value)
    parts.append(f"- local assortment gap: {gap.input_summary}")
    if inputs.negative_themes:
        names = ", ".join(f"{name} ({size})" for name, size in inputs.negative_themes[:3])
        parts.append(f"- customer complaints cluster here: {names}")
    else:
        parts.append("- no customer feedback collected for this category yet")
    if inputs.trend_signals:
        best = max(inputs.trend_signals, key=lambda t: t[1])
        parts.append(
            f"- global trend signal '{best[0]}' at {best[1]:.1f}/100 relative interest (not sales)"
        )
    else:
        parts.append("- no matching global trend signal yet")
    return "\n".join(parts)


def assumptions_text(factors: list[Factor]) -> str:
    """The assumptions/limitations block: the missing factors SAY SO (FR-063)."""
    missing = [f for f in factors if not f.available]
    lines = [f"- {f.key}: {f.missing_reason}" for f in missing]
    return "\n".join(lines) if lines else "- none"


LIMITATIONS_TEXT = (
    "The score is a weighted opinion over limited evidence, not a forecast. "
    "Feedback themes come from public reviews (not representative surveys) and "
    "trend signals are relative search interest (not sales). No profitability "
    "is claimed anywhere: margin/cost data is absent in this release."
)


def validate_next_text(
    inputs: CategoryInputs, factors: list[Factor], weights: dict[str, float]
) -> str:
    """`what the owner should validate next` — driven by the TOP weighted factor."""
    available = [f for f in factors if f.available and f.value > 0]
    if not available:
        return (
            "Gather evidence first: connect a feedback source or a trend source for this category."
        )
    top = max(available, key=lambda f: f.value * weights.get(f.key, 0.0))
    steps = {
        FactorKey.FEEDBACK_UNMET_NEED.value: (
            f"Read the underlying feedback items for '{inputs.display_name}' and spot-check "
            "whether the complaint themes match real return/warranty reasons."
        ),
        FactorKey.TREND_MOMENTUM.value: (
            f"Check supplier availability and pricing for '{inputs.display_name}' before "
            "trusting the search-interest signal — interest is not demand."
        ),
        FactorKey.LOCAL_GAP.value: (
            f"Confirm the gap is real: review competitor coverage for '{inputs.display_name}' "
            "and check whether customers asked for it."
        ),
        FactorKey.BUSINESS_FIT.value: (
            f"Re-check that '{inputs.display_name}' still fits the store's positioning "
            "before investing further."
        ),
    }
    return steps.get(top.key, "Validate demand with a small, measurable test before committing.")


# --- the candidate (the stored row's shape) ---------------------------------------


@dataclass(frozen=True, slots=True)
class OpportunitySnapshot:
    """One ``opportunities`` row (read shape)."""

    id: uuid.UUID
    organization_id: uuid.UUID
    category_slug: str
    display_name: str
    score: float
    confidence: float
    status: str
    score_version: int
    factor_breakdown: list[dict[str, object]]
    why: str
    assumptions: str
    limitations: str
    validate_next: str
    owner_notes: str | None
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class EvidenceSnapshot:
    """One ``opportunity_evidence`` row (read shape)."""

    id: uuid.UUID
    opportunity_id: uuid.UUID
    kind: str  # supporting | contradicting
    source_type: str  # local_gap | feedback_theme | trend_signal | owner_input
    ref: dict[str, object]  # explicit pointer (theme id / trend id / the fact)
    summary: str
    created_at: datetime


def build_evidence(inputs: CategoryInputs, factors: list[Factor]) -> list[dict[str, object]]:
    """The explicit evidence links (§7.4's opportunity_evidence).

    Supporting links point at the REAL rows behind the positive factors; the
    contrary links carry the §10.5 requirement (positive themes contradict an
    unmet-need story; a weak trend contradicts momentum).
    """
    rows: list[dict[str, object]] = []
    gap = next(f for f in factors if f.key == FactorKey.LOCAL_GAP.value)
    rows.append(
        {
            "kind": "supporting" if gap.value >= 0.5 else "contradicting",
            "source_type": "local_gap",
            "ref": {"product_count": inputs.product_count, "category_slug": inputs.category_slug},
            "summary": gap.input_summary,
        }
    )
    feedback_by_theme = {
        str(item.get("theme")): item
        for item in inputs.feedback_evidence
        if isinstance(item.get("theme"), str)
    }
    for name, size in inputs.negative_themes:
        source = feedback_by_theme.get(name, {})
        ref: dict[str, object] = {"theme": name, "sample_size": size}
        if source:
            ref.update({key: value for key, value in source.items() if key != "theme"})
        rows.append(
            {
                "kind": "supporting",
                "source_type": "feedback_theme",
                "ref": ref,
                "summary": f"negative theme '{name}' with {size} item(s)",
            }
        )
    for name, size in inputs.positive_themes:
        source = feedback_by_theme.get(name, {})
        ref = {"theme": name, "sample_size": size}
        if source:
            ref.update({key: value for key, value in source.items() if key != "theme"})
        rows.append(
            {
                "kind": "contradicting",
                "source_type": "feedback_theme",
                "ref": ref,
                "summary": (
                    f"positive theme '{name}' with {size} item(s) — satisfaction exists here"
                ),
            }
        )
    trend_by_topic = {
        str(item.get("topic")): item
        for item in inputs.trend_evidence
        if isinstance(item.get("topic"), str)
    }
    for topic, value, small in inputs.trend_signals:
        source = trend_by_topic.get(topic, {})
        ref = {"topic": topic, "value": value, "is_small_sample": small}
        ref.update({key: item for key, item in source.items() if key != "topic"})
        rows.append(
            {
                "kind": "supporting" if value >= 50 else "contradicting",
                "source_type": "trend_signal",
                "ref": ref,
                "summary": f"trend '{topic}' at {value:.1f}/100 relative interest (not sales)",
            }
        )
    rows.append(
        {
            "kind": "supporting",
            "source_type": "owner_input",
            "ref": {"business_fit": inputs.business_fit},
            "summary": f"owner-set strategic fit {inputs.business_fit:.2f}",
        }
    )
    return rows
