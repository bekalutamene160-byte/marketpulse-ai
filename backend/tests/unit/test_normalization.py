"""Unit tests for the deterministic normalization utilities (ADR-011)."""

from __future__ import annotations

from decimal import Decimal

from marketpulse.domain.normalization import (
    identity_key,
    money_text,
    normalize_currency,
    normalize_identifier,
    normalize_text,
    parse_capacity_gb,
    parse_display_inches,
    parse_price,
)


def test_identity_key_is_normalized_stable_and_order_dependent() -> None:
    a = identity_key(category_slug="Laptops", brand="HPE", model="EliteBook 840 G9")
    b = identity_key(category_slug="laptops", brand="hpe ", model="elitebook 840 g9")
    assert a == b == "laptops:hpe:elitebook-840-g9"
    assert a != identity_key(category_slug="laptops", brand="hpe", model="elitebook 845 g9")
    assert identity_key(category_slug="laptops", brand="hpe", model="x", variant="16GB") != a


def test_normalize_text_folds_unicode_and_whitespace() -> None:
    assert normalize_text("  Nexus\t7\u00a0 ") == "nexus 7"


def test_normalize_identifier_keeps_alnum_and_hyphens() -> None:
    assert normalize_identifier("ThinkPad X1 Carbon (Gen 11)") == "thinkpad-x1-carbon-gen-11"


def test_parse_price_handles_human_money() -> None:
    assert parse_price("$1,299.99") == Decimal("1299.99")
    assert parse_price("1 299,99") == Decimal("1299.99")
    assert parse_price(1299) == Decimal("1299")
    assert parse_price(Decimal("10.5")) == Decimal("10.5")
    assert parse_price(12.5) == Decimal("12.5")


def test_parse_price_rejects_garbage_without_raising() -> None:
    assert parse_price("free") is None
    assert parse_price("") is None
    assert parse_price(None) is None
    assert parse_price(True) is None
    assert parse_price("-5") is None


def test_money_text_is_canonical_across_storage_scales() -> None:
    # NUMERIC(14,4) read-back must not leak its storage scale onto the wire.
    assert money_text(Decimal("1249.0000")) == "1249.00"
    assert money_text(Decimal("899.5000")) == "899.50"
    assert money_text(Decimal("12.5")) == "12.50"
    assert money_text(Decimal("1299")) == "1299.00"
    assert money_text(Decimal("0.3333")) == "0.3333"  # sub-cent precision survives
    assert money_text(Decimal("0")) == "0.00"


def test_parse_capacity_gb_understands_binary_units() -> None:
    assert parse_capacity_gb("8 GB") == Decimal("8")
    assert parse_capacity_gb("1TB") == Decimal("1024")
    assert parse_capacity_gb("512 GB RAM") == Decimal("512")
    assert parse_capacity_gb("no storage info") is None


def test_parse_display_inches() -> None:
    assert parse_display_inches("15.6-inch") == Decimal("15.6")
    assert parse_display_inches('15,6"') == Decimal("15.6")
    assert parse_display_inches("15.6 inch display") == Decimal("15.6")
    assert parse_display_inches("big") is None


def test_normalize_currency_is_strict_iso_4217() -> None:
    assert normalize_currency("usd") == "USD"
    assert normalize_currency("EUR") == "EUR"
    assert normalize_currency("euro") is None
    assert normalize_currency("US") is None
    assert normalize_currency(None) is None
