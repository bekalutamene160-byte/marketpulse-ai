"""Deterministic normalization utilities for catalogue identity and values (ADR-011).

Connectors and imports arrive with messy human text ("HPE", "8 GB RAM", "15.6-inch").
These pure functions turn such values into stable, comparable forms BEFORE anything
is stored, so identity keys, matching and price arithmetic never depend on string
formatting. Every function is side-effect free and unit-tested; none of them talk
to a database or a network.

Money rule (blueprint 7.7): prices parse into ``Decimal`` strings — never binary
floats. Currency stays a separate ISO 4217 code; conversion is out of scope here.
``money_text`` renders the canonical TEXT form for domain/API boundaries so the
database NUMERIC storage scale never leaks onto the wire.
"""

from __future__ import annotations

import re
import unicodedata
from decimal import Decimal, InvalidOperation

_WHITESPACE = re.compile(r"\s+")
_NON_WORD = re.compile(r"[^a-z0-9]+")

# Display sizes ("15.6-inch", '15,6"', "15.6 in") -> inches. The lookahead rejects
# letter continuations ("15.6 info") while still matching a trailing quote mark,
# where a word boundary would fail (a quote is not a word character).
_SIZE_INCHES = re.compile(r'(\d+(?:[.,]\d+)?)\s*-?\s*(?:inches|inch|″|")(?![a-z])', re.IGNORECASE)
# Memory/storage ("8 GB", "512gb", "1 TB", "16gb ram") -> value + binary unit.
_CAPACITY = re.compile(r"(\d+(?:[.,]\d+)?)\s*(tb|gb|mb|kb)\b", re.IGNORECASE)

_CAPACITY_TO_GB: dict[str, Decimal] = {
    "tb": Decimal("1024"),
    "gb": Decimal("1"),
    "mb": Decimal("0.0009765625"),
    "kb": Decimal("0.00000095367432"),
}


def normalize_text(value: str) -> str:
    """Collapse whitespace, strip, NFKC-normalize; lowercase for identity use."""
    if not value:
        return ""
    folded = unicodedata.normalize("NFKC", value)
    return _WHITESPACE.sub(" ", folded).strip().lower()


def normalize_identifier(value: str) -> str:
    """A compare-safe identifier token: lowercase letters and digits only."""
    if not value:
        return ""
    folded = unicodedata.normalize("NFKC", value).lower()
    return _NON_WORD.sub("-", folded).strip("-")


def identity_key(*, category_slug: str, brand: str, model: str, variant: str | None = None) -> str:
    """The canonical product identity key (blueprint 7.4 ``products.identity_key``).

    Deterministic and collision-resistant by construction: category + brand + model
    (both normalized), optionally the variant. Uniqueness is enforced per tenant in
    the schema; this function only guarantees that the same human input always
    yields the same key, and different input almost never does.
    """
    parts = [
        normalize_identifier(category_slug),
        normalize_identifier(brand),
        normalize_identifier(model),
    ]
    if variant:
        parts.append(normalize_identifier(variant))
    return ":".join(part for part in parts if part)


def parse_price(raw: object) -> Decimal | None:
    """Parse a human price into a Decimal, or None when it is not a price.

    Accepts numbers and strings like "1 299,99", "$1,299.99", "1299". Rejects
    garbage with None instead of raising: import rows must be REJECTABLE, not
    crash the import. Thousands separators are resolved by position (the last
    separator before exactly two trailing digits is decimal — the common retail
    convention), never by locale guessing.
    """
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, Decimal)):
        return Decimal(raw)
    if isinstance(raw, float):
        # A float price is normalized through its string form to avoid binary noise.
        return Decimal(str(raw))
    if not isinstance(raw, str):
        return None
    text = raw.replace("\u00a0", " ").strip()
    if not text:
        return None
    # A negative or accounting-style value is not a retail price: reject outright
    # instead of silently stripping the sign and returning a positive number.
    if "-" in text or "(" in text:
        return None
    text = re.sub(r"[^\d.,]", "", text)
    if not text:
        return None
    if text.count(",") and text.count("."):
        # Both separators present: the LAST one is the decimal separator.
        if text.rfind(",") > text.rfind("."):
            text = text.replace(".", "").replace(",", ".")
        else:
            text = text.replace(",", "")
    elif text.count(","):
        head, _, tail = text.rpartition(",")
        text = f"{head.replace(',', '')},{tail}" if head else text
    try:
        value = Decimal(text.replace(",", ".")) if "," in text else Decimal(text)
    except InvalidOperation:
        return None
    if value < 0:
        return None
    return value


def money_text(value: Decimal) -> str:
    """Canonical money TEXT for domain and API boundaries (blueprint 7.7).

    Prices are stored in Postgres ``NUMERIC(14, 4)``, and that storage scale
    leaks into read values: a price written as "1249.00" reads back as
    ``Decimal('1249.0000')``, so plain ``str()`` would put four fractional
    digits on the wire for what the caller entered with two. The canonical
    form strips trailing zeros and keeps at least two fractional digits
    ("1249.0000" -> "1249.00", "12.5" -> "12.50"), while genuine sub-cent
    precision survives ("0.3333" stays "0.3333"). Exact Decimal text end to
    end — never binary float.
    """
    text = format(value.normalize(), "f")  # plain notation, no trailing zeros
    head, separator, frac = text.partition(".")
    if not separator:
        return f"{text}.00"
    if len(frac) == 1:
        return f"{head}.{frac}0"
    return text


def parse_capacity_gb(raw: object) -> Decimal | None:
    """Parse "8 GB", "1TB", "512 GB RAM" into gigabytes, or None when not a capacity."""
    if not isinstance(raw, str):
        return None
    match = _CAPACITY.search(raw)
    if match is None:
        return None
    amount = parse_price(match.group(1))
    if amount is None:
        return None
    unit = match.group(2).lower()
    return amount * _CAPACITY_TO_GB[unit]


def parse_display_inches(raw: object) -> Decimal | None:
    """Parse "15.6-inch", '15,6"', "15.6 in" into inches, or None."""
    if not isinstance(raw, str):
        return None
    match = _SIZE_INCHES.search(raw)
    if match is None:
        return None
    return parse_price(match.group(1).replace(",", "."))


def normalize_currency(raw: object) -> str | None:
    """Normalize a currency to an ISO 4217 upper-case code, or None."""
    if not isinstance(raw, str):
        return None
    code = raw.strip().upper()
    if not re.fullmatch(r"[A-Z]{3}", code):
        return None
    return code
