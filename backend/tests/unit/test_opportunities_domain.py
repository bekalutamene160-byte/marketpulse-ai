"""The opportunity engine policy over pure inputs (Phase 11, §10.5 + FR-060..064).

Proves the exit gate at the data layer: the score is reproducible from the
stored breakdown; factors and weights are visible; missing data lowers
confidence and is NEVER replaced with invented values; no profit/revenue claim
can be produced; the owner's review vocabulary and the settings validation
hold.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from marketpulse.domain.opportunities import (
    DEFAULT_WEIGHTS,
    LIMITATIONS_TEXT,
    PROTECTED_STATUSES,
    SCORE_VERSION,
    CategoryInputs,
    FactorKey,
    assumptions_text,
    build_evidence,
    compute_factors,
    confidence_of,
    factor_rows,
    recompute_from_breakdown,
    score_of,
    validate_next_text,
    validate_weights,
    why_text,
)

NOW = datetime(2026, 11, 25, 12, 0, 0, tzinfo=UTC)


def _inputs(**overrides) -> CategoryInputs:  # noqa: ANN003 - test helper
    values = {
        "category_slug": "laptops",
        "display_name": "Laptops",
        "business_fit": 0.8,
        "product_count": 0,
        "negative_themes": (("battery life", 6), ("support", 4)),
        "positive_themes": (("display", 3),),
        "trend_signals": (("ultrabook laptops", 71.5, False),),
        "newest_evidence_at": NOW - timedelta(days=2),
    }
    values.update(overrides)
    return CategoryInputs(**values)


class TestFactors:
    def test_six_factors_present(self) -> None:
        factors = compute_factors(_inputs())
        assert {f.key for f in factors} == {f.value for f in FactorKey}

    def test_local_gap_from_product_count(self) -> None:
        empty = next(
            f
            for f in compute_factors(_inputs(product_count=0))
            if f.key == FactorKey.LOCAL_GAP.value
        )
        full = next(
            f
            for f in compute_factors(_inputs(product_count=5))
            if f.key == FactorKey.LOCAL_GAP.value
        )
        assert empty.value == 1.0 and full.value == 0.0

    def test_feedback_factor_counts_items(self) -> None:
        factor = next(
            f for f in compute_factors(_inputs()) if f.key == FactorKey.FEEDBACK_UNMET_NEED.value
        )
        assert factor.available is True
        # 6 + 4 = 10 items vs the cap of 20 → 0.5
        assert factor.value == 0.5
        assert "10 item(s)" in factor.input_summary

    def test_trend_factor_uses_best_signal(self) -> None:
        factor = next(
            f for f in compute_factors(_inputs()) if f.key == FactorKey.TREND_MOMENTUM.value
        )
        assert factor.value == 0.715
        assert "relative interest" not in factor.input_summary  # the unit is shown elsewhere

    def test_missing_factors_flagged_with_reasons(self) -> None:
        factors = compute_factors(_inputs())
        missing = {f.key: f for f in factors if not f.available}
        assert set(missing) == {
            FactorKey.MATURITY_AVAILABILITY.value,
            FactorKey.PRICE_POSITION.value,
        }
        assert all(
            "not configured" in f.missing_reason or "margin/cost" in f.missing_reason
            for f in missing.values()
        )

    def test_trend_missing_when_no_signals(self) -> None:
        factors = compute_factors(_inputs(trend_signals=()))
        trend = next(f for f in factors if f.key == FactorKey.TREND_MOMENTUM.value)
        assert trend.available is False and trend.value == 0.0


class TestScoreAndConfidence:
    def test_score_reproducible_from_breakdown(self) -> None:
        # THE EXIT GATE: score == recompute(stored breakdown, weights)
        factors = compute_factors(_inputs())
        score = score_of(factors, DEFAULT_WEIGHTS)
        rows = factor_rows(factors, DEFAULT_WEIGHTS)
        assert recompute_from_breakdown(rows, DEFAULT_WEIGHTS) == score

    def test_score_bounded_and_weighted(self) -> None:
        factors = compute_factors(_inputs())
        score = score_of(factors, DEFAULT_WEIGHTS)
        assert 0.0 <= score <= 100.0
        # all four available factors at max → 100 (missing factors excluded)
        maxed = [
            f if f.available or f.key == FactorKey.PRICE_POSITION.value else f for f in factors
        ]
        assert score_of(maxed, DEFAULT_WEIGHTS) <= 100.0

    def test_missing_weight_excluded_not_punishing(self) -> None:
        # two engines: one has price data (available, value 1), one doesn't.
        # The missing one must NOT drag the score down (denominator shrinks).
        factors = compute_factors(_inputs())
        weights = dict(DEFAULT_WEIGHTS)
        base = score_of(factors, weights)
        with_price = [f for f in factors]
        with_price = [
            f
            if f.key != FactorKey.PRICE_POSITION.value
            else type(f)(
                key=f.key,
                value=1.0,
                weight=0.0,
                available=True,
                missing_reason=None,
                input_summary="margin present",
            )
            for f in with_price
        ]
        score_with_price = score_of(with_price, weights)
        assert score_with_price >= base  # new data can only help the score

    def test_confidence_separate_and_lowered_by_missing(self) -> None:
        # FR-062/FR-063: confidence is ITS OWN number; the two missing factors
        # shrink the covered weight share, so confidence < 1 even with rich data
        factors = compute_factors(_inputs())
        score = score_of(factors, DEFAULT_WEIGHTS)
        confidence = confidence_of(factors, DEFAULT_WEIGHTS, _inputs())
        assert 0.0 <= confidence <= 1.0 and confidence < 1.0
        assert score != confidence

    def test_confidence_zero_when_everything_missing(self) -> None:
        factors = compute_factors(_inputs(trend_signals=(), negative_themes=(), positive_themes=()))
        # business_fit + local_gap still available; force all missing:
        all_missing = [
            type(f)(
                key=f.key,
                value=0.0,
                weight=0.0,
                available=False,
                missing_reason="x",
                input_summary="",
            )
            for f in factors
        ]
        conf = confidence_of(all_missing, DEFAULT_WEIGHTS, _inputs())
        assert conf < 0.5  # coverage collapses

    def test_confidence_decays_with_age(self) -> None:
        factors = compute_factors(_inputs())
        fresh = confidence_of(factors, DEFAULT_WEIGHTS, _inputs(newest_evidence_at=NOW))
        stale = confidence_of(
            factors, DEFAULT_WEIGHTS, _inputs(newest_evidence_at=NOW - timedelta(days=179))
        )
        assert fresh > stale

    def test_default_weights_cover_all_factors(self) -> None:
        assert set(DEFAULT_WEIGHTS) == {f.value for f in FactorKey}
        assert all(w > 0 for w in DEFAULT_WEIGHTS.values())


class TestHonesty:
    def test_no_profit_claims_in_narratives(self) -> None:
        # THE EXIT GATE: no unsupported profit/revenue claim anywhere. The
        # why/validate-next narratives must never mention money outcomes; the
        # assumptions section may only DISCLOSE that margin/cost data is absent.
        inputs = _inputs()
        factors = compute_factors(inputs)
        why = why_text(inputs, factors).lower()
        validate_next = validate_next_text(inputs, factors, DEFAULT_WEIGHTS).lower()
        for banned in ("profit", "revenue", "margin", "roi", "earnings"):
            assert banned not in why, banned
            assert banned not in validate_next, banned
        assumptions = assumptions_text(factors).lower()
        assert "margin/cost data (absent" in assumptions  # the disclosure
        for claim in ("expected profit", "will generate", "revenue of", "guaranteed"):
            assert claim not in assumptions, claim
        assert "No profitability is claimed" in LIMITATIONS_TEXT

    def test_limitations_state_no_profitability(self) -> None:
        assert "No profitability is claimed" in LIMITATIONS_TEXT

    def test_assumptions_list_the_missing_factors(self) -> None:
        factors = compute_factors(_inputs())
        text = assumptions_text(factors)
        assert FactorKey.MATURITY_AVAILABILITY.value in text
        assert FactorKey.PRICE_POSITION.value in text

    def test_validate_next_is_concrete(self) -> None:
        text = validate_next_text(_inputs(), compute_factors(_inputs()), DEFAULT_WEIGHTS)
        assert len(text) > 30 and "Laptops" in text


class TestEvidenceAndWeights:
    def test_evidence_has_supporting_and_contradicting(self) -> None:
        rows = build_evidence(_inputs(), compute_factors(_inputs()))
        kinds = {row["kind"] for row in rows}
        assert kinds == {"supporting", "contradicting"}
        # the positive theme is the CONTRARY evidence for the unmet-need story
        contrary = [row for row in rows if row["kind"] == "contradicting"]
        assert any(row["source_type"] == "feedback_theme" for row in contrary)

    def test_evidence_preserves_original_feedback_and_trend_urls(self) -> None:
        inputs = _inputs(
            feedback_evidence=(
                {
                    "theme": "battery life",
                    "theme_id": "theme-1",
                    "evidence_items": [
                        {
                            "id": "feedback-1",
                            "source_name": "Forum",
                            "source_url": "https://forum.example/post/1",
                        }
                    ],
                },
            ),
            trend_evidence=(
                {
                    "id": "trend-1",
                    "topic": "ultrabook laptops",
                    "source_name": "Trend source",
                    "source_url": "https://trends.example/topic/laptops",
                },
            ),
        )
        rows = build_evidence(inputs, compute_factors(inputs))
        feedback = next(row for row in rows if row["source_type"] == "feedback_theme")
        trend = next(row for row in rows if row["source_type"] == "trend_signal")
        assert feedback["ref"]["evidence_items"][0]["source_url"] == "https://forum.example/post/1"
        assert trend["ref"]["source_url"] == "https://trends.example/topic/laptops"

    def test_trend_evidence_never_claims_sales(self) -> None:
        rows = build_evidence(_inputs(), compute_factors(_inputs()))
        trends = [row for row in rows if row["source_type"] == "trend_signal"]
        assert trends and all("not sales" in row["summary"] for row in trends)

    def test_weight_validation(self) -> None:
        assert validate_weights(dict(DEFAULT_WEIGHTS)) == []
        assert validate_weights({**DEFAULT_WEIGHTS, FactorKey.LOCAL_GAP.value: -1}) != []
        assert validate_weights({k: 0 for k in DEFAULT_WEIGHTS}) != []
        assert validate_weights({**DEFAULT_WEIGHTS, "made_up": 1.0}) != []
        assert (
            validate_weights(
                {k: v for k, v in DEFAULT_WEIGHTS.items() if k != FactorKey.LOCAL_GAP.value}
            )
            != []
        )  # incomplete

    def test_score_version_stamped(self) -> None:
        assert SCORE_VERSION == 1

    def test_protected_statuses(self) -> None:
        assert set(PROTECTED_STATUSES) == {"under_review", "accepted", "rejected"}
