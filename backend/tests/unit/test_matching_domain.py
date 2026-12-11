"""The matching engine over pure inputs (Phase 8, blueprint 10.1).

Proves the ladder: identifier exactness, identity exactness, rules scoring
with title-as-supporting-evidence-only, variant-conflict capping, brand
hard-stop, category guard, and the review band. Deterministic: same inputs,
same verdict.
"""

from __future__ import annotations

from decimal import Decimal

from marketpulse.domain.matching import (
    MatchCandidate,
    MatchMethod,
    MatchType,
    score_match,
    variant_key,
)


def competitor(**overrides: object) -> MatchCandidate:
    defaults: dict = {
        "product_id": "comp-1",
        "category_slug": "laptops",
        "brand": "Dell",
        "canonical_model": "XPS 15 9530",
        "sku": None,
        "gtin": None,
        "attributes": {"storage_gb": 512},
        "title": "Dell XPS 15 9530 laptop 16GB",
        "is_customer_owned": False,
    }
    defaults.update(overrides)
    return MatchCandidate(**defaults)


def customer(**overrides: object) -> MatchCandidate:
    defaults: dict = {
        "product_id": "cust-1",
        "category_slug": "laptops",
        "brand": "Dell",
        "canonical_model": "XPS 15 9530",
        "sku": None,
        "gtin": None,
        "attributes": {"storage_gb": 512},
        "title": "Dell XPS 15 9530",
        "is_customer_owned": True,
    }
    defaults.update(overrides)
    return MatchCandidate(**defaults)


class TestExact:
    def test_identifier_exactness(self) -> None:
        result = score_match(competitor(gtin="0196802312345"), customer(gtin="0196802312345"))
        assert result.match_type is MatchType.EXACT
        assert result.score == Decimal("1.00")
        assert result.method is MatchMethod.IDENTIFIER
        assert "gtin" in result.matched_fields

    def test_sku_exactness(self) -> None:
        result = score_match(competitor(sku="XPS-9530-16"), customer(sku="xps 9530 16"))
        assert result.match_type is MatchType.EXACT
        assert result.method is MatchMethod.IDENTIFIER

    def test_brand_and_normalized_model_exactness(self) -> None:
        result = score_match(
            competitor(canonical_model="XPS  15 9530"), customer(canonical_model="xps 15 9530")
        )
        assert result.match_type is MatchType.EXACT
        assert result.method is MatchMethod.IDENTITY

    def test_identifier_difference_is_decisive_negative(self) -> None:
        result = score_match(competitor(gtin="0196802312345"), customer(gtin="0196802999999"))
        assert result.match_type is MatchType.UNMATCHED
        assert "gtin" in result.conflicts


class TestGuards:
    def test_brand_mismatch_is_a_hard_stop(self) -> None:
        result = score_match(competitor(brand="Lenovo"), customer())
        assert result.match_type is MatchType.UNMATCHED
        assert result.conflicts == ("brand",)
        assert result.score == Decimal("0")

    def test_category_mismatch_is_a_hard_stop(self) -> None:
        result = score_match(competitor(category_slug="smartphones"), customer())
        assert result.match_type is MatchType.UNMATCHED
        assert result.conflicts == ("category",)

    def test_variant_conflict_caps_even_an_identifier_match(self) -> None:
        # same GTIN, different stated capacity: a data conflict, NOT a free pass
        result = score_match(
            competitor(gtin="0196802312345", attributes={"storage_gb": 512}),
            customer(gtin="0196802312345", attributes={"storage_gb": 256}),
        )
        assert result.match_type is MatchType.AMBIGUOUS
        assert "capacity" in result.conflicts

    def test_variant_conflict_caps_an_identity_match(self) -> None:
        result = score_match(
            competitor(attributes={"display_inches": 15.6}),
            customer(attributes={"display_inches": 14}),
        )
        assert result.match_type is MatchType.AMBIGUOUS
        assert "display" in result.conflicts


class TestRules:
    def test_high_rules_score_is_probable(self) -> None:
        # no identifiers, no exact model: token + attribute + title evidence
        result = score_match(
            competitor(gtin=None, sku=None, canonical_model="XPS 15 9530"),
            customer(gtin=None, sku=None, canonical_model="XPS 15 9530 touchscreen"),
        )
        assert result.match_type is MatchType.PROBABLE
        assert result.method is MatchMethod.RULES

    def test_title_alone_can_never_confirm(self) -> None:
        # identical titles but DIFFERENT model + conflicting capacity
        result = score_match(
            competitor(canonical_model="Inspiron 3000", attributes={"storage_gb": 128}),
            customer(canonical_model="XPS 15 9530", attributes={"storage_gb": 512}),
        )
        assert result.match_type in (MatchType.AMBIGUOUS, MatchType.UNMATCHED)
        assert result.match_type is not MatchType.EXACT
        assert result.method is MatchMethod.RULES

    def test_mid_score_enters_the_review_band(self) -> None:
        result = score_match(
            competitor(
                canonical_model="XPS 15",
                title="Dell XPS 15 laptop",
                attributes={"storage_gb": 512},
            ),
            customer(
                canonical_model="XPS 17",
                title="Dell XPS 17 laptop",
                attributes={"storage_gb": 512},
            ),
        )
        assert result.match_type is MatchType.AMBIGUOUS
        assert Decimal("0.55") <= result.score < Decimal("0.80")

    def test_low_score_is_unmatched(self) -> None:
        result = score_match(
            competitor(canonical_model="Latitude 3420", title="Dell Latitude 3420"),
            customer(canonical_model="XPS 15 9530", title="Dell XPS 15 9530"),
        )
        assert result.match_type is MatchType.UNMATCHED


class TestVariantKey:
    def test_deterministic_and_attribute_driven(self) -> None:
        assert variant_key("laptops", {"storage_gb": 512, "color": "Silver"}) == variant_key(
            "laptops", {"storage_gb": "512 GB", "color": "silver"}
        )
        assert variant_key("laptops", {}) == "base"
        assert variant_key("laptops", {"storage_gb": 512}) != variant_key(
            "laptops", {"storage_gb": 256}
        )

    def test_string_units_parse_through_the_phase3_parsers(self) -> None:
        assert "capacity=1024" in variant_key("laptops", {"storage_gb": "1TB"})  # 1 TB = 1024 GB
        assert "display=15.6" in variant_key("laptops", {"display_inches": "15.6-inch"})
