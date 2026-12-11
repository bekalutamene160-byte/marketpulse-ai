"""Safe CSV ingestion primitives: parsing, column mapping, fingerprinting (Phase 4).

Blueprint 8.4 and FR-013 govern this module:

- Parsing is DEFENSIVE. Byte-size, row-count, column-count and cell-size limits
  are enforced before any row is handed on; the content must decode as UTF-8
  (byte-order mark tolerated); zip/xlsx/gzip magic bytes are rejected outright.
  Nothing here executes spreadsheet content — the stdlib ``csv`` module reads
  text and nothing else, so a malicious ``=cmd()`` cell is inert data, never code.
- Column mapping is EXPLICIT. The owner says which CSV column feeds which import
  field (FR-013's mapping preview). Validation returns EVERY problem as a list so
  the UI can show them all at once, not one at a time.
- Values are coerced per the CATEGORY SCHEMA (ADR-006): a CSV cell is always a
  string, but a category attribute typed ``integer`` must arrive as an integer.
  Coercion failures become row-level rejections, never crashes.
- Idempotency (8.4): ``mapping_fingerprint`` digests category + source + mapping
  + file checksum. Re-committing the same upload with the same mapping is
  detectable; a changed file or remapped columns always forms a NEW import batch.

This module is pure domain code: stdlib only, no I/O beyond in-memory bytes, no
framework imports (enforced by tests/unit/test_architecture.py).
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from marketpulse.domain.catalogue_schema import CategoryAttributeSchema

#: Hard safety rails independent of runtime settings (settings may only LOWER these).
MAX_COLUMNS = 200
MAX_CELL_CHARS = 10_000
_SNIFF_SAMPLE_CHARS = 5_000
_SNIFF_DELIMITERS = ",;\t"

#: The fixed (non-attribute) import fields a CSV column can feed. ``external_id``
#: is optional: it defaults to a normalized form of ``display_name`` in the import
#: service. ``attributes.<name>`` fields are validated against the category schema.
SCALAR_FIELDS = frozenset(
    {
        "display_name",
        "brand",
        "external_id",
        "canonical_model",
        "sku",
        "gtin",
        "manufacturer",
        "listing_title",
        "price",
        "currency",
        "availability",
        "source_url",
    }
)
REQUIRED_FIELDS = frozenset({"display_name", "brand"})
ATTRIBUTE_PREFIX = "attributes."


class CsvImportError(Exception):
    """A CSV problem with a stable machine reason and a safe human message."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason  # "empty" | "too_large" | "too_many_rows" | ...
        self.message = message  # safe for the API response


@dataclass(frozen=True, slots=True)
class ParsedCsv:
    """The safely parsed file: header, rows as plain dicts, detected delimiter."""

    header: tuple[str, ...]
    rows: list[dict[str, str]]
    delimiter: str

    @property
    def row_count(self) -> int:
        return len(self.rows)

    def sample(self, size: int) -> list[dict[str, str]]:
        return self.rows[:size]


def parse_csv(
    data: bytes,
    *,
    max_bytes: int,
    max_rows: int,
    max_columns: int = MAX_COLUMNS,
    max_cell_chars: int = MAX_CELL_CHARS,
) -> ParsedCsv:
    """Parse untrusted upload bytes into rows under strict limits (blueprint 8.4).

    Raises :class:`CsvImportError` with a stable ``reason`` for every rejected
    shape; the caller maps reasons onto HTTP statuses once, centrally.
    """
    if not data:
        raise CsvImportError("empty", "The uploaded file is empty.")
    if len(data) > max_bytes:
        raise CsvImportError(
            "too_large", f"The file is larger than the {max_bytes // (1024 * 1024)} MB limit."
        )
    if data[:2] == b"PK" or data[:2] == b"\x1f\x8b" or data[:4] == b"%PDF":
        raise CsvImportError(
            "format",
            "Compressed or binary files (XLSX/zip/gzip/PDF) are not supported; "
            "upload a plain CSV file encoded as UTF-8.",
        )
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise CsvImportError(
            "encoding", "The file is not valid UTF-8 text; re-export it as UTF-8 CSV."
        ) from None
    if "\x00" in text:
        raise CsvImportError("format", "The file contains binary content and is not a CSV.")

    delimiter = _sniff_delimiter(text)
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)

    header = _read_header(reader, max_columns)
    rows: list[dict[str, str]] = []
    for row_index, raw_row in enumerate(reader, start=2):  # header was line 1
        if not raw_row:
            continue  # blank line
        cells = [c.strip() for c in raw_row]
        if not any(cells):
            continue  # a fully empty row is noise, not an error
        if len(cells) > len(header):
            raise CsvImportError(
                "format",
                f"Row {row_index} has {len(cells)} values but the header has "
                f"{len(header)} columns.",
            )
        if len(rows) >= max_rows:
            raise CsvImportError("too_many_rows", f"The file exceeds the {max_rows}-row limit.")
        cells += [""] * (len(header) - len(cells))  # tolerate short rows
        for column, cell in zip(header, cells, strict=True):
            if len(cell) > max_cell_chars:
                raise CsvImportError(
                    "cell_too_long",
                    f"Row {row_index} column {column!r} exceeds the "
                    f"{max_cell_chars}-character cell limit.",
                )
        rows.append(dict(zip(header, cells, strict=True)))
    return ParsedCsv(header=tuple(header), rows=rows, delimiter=delimiter)


def _sniff_delimiter(text: str) -> str:
    """Detect , ; or tab from a small sample; a flat single-column file is ','."""
    try:
        dialect = csv.Sniffer().sniff(text[:_SNIFF_SAMPLE_CHARS], delimiters=_SNIFF_DELIMITERS)
        return dialect.delimiter
    except csv.Error:
        return ","


def _read_header(reader: Iterator[list[str]], max_columns: int) -> list[str]:
    for raw_row in reader:
        cells = [c.strip() for c in raw_row]
        if not any(cells):
            continue
        if len(cells) > max_columns:
            raise CsvImportError("too_many_columns", f"The file exceeds {max_columns} columns.")
        empty = [i for i, c in enumerate(cells) if not c]
        if empty:
            raise CsvImportError(
                "format",
                f"The header row has empty column names (positions {empty}); "
                "every column needs a name.",
            )
        duplicates = sorted({c for c in cells if cells.count(c) > 1})
        if duplicates:
            raise CsvImportError(
                "format",
                f"The header has duplicate column names: {', '.join(duplicates)}; "
                "column names must be unique for mapping.",
            )
        return cells
    raise CsvImportError("format", "The file has no header row.")


@dataclass(frozen=True, slots=True)
class ColumnMapping:
    """The owner's answer to "which CSV column feeds which import field"."""

    fields: dict[str, str]


def validate_mapping(
    mapping: ColumnMapping,
    header: tuple[str, ...],
    schema_property_names: list[str],
) -> list[str]:
    """Every mapping problem at once: unknown fields, missing columns, gaps."""
    errors: list[str] = []
    header_set = set(header)
    properties = set(schema_property_names)
    if not mapping.fields:
        errors.append(
            "The mapping is empty: select a CSV column for at least 'display_name' and 'brand'."
        )
    for field, column in sorted(mapping.fields.items()):
        if not column:
            errors.append(f"Field {field!r} has no column selected.")
            continue
        if field.startswith(ATTRIBUTE_PREFIX):
            attribute = field[len(ATTRIBUTE_PREFIX) :]
            if attribute not in properties:
                errors.append(
                    f"Unknown attribute {attribute!r} for this category schema "
                    f"(known: {', '.join(sorted(properties)) or 'none'})."
                )
        elif field not in SCALAR_FIELDS:
            errors.append(f"Unknown import field {field!r}.")
        if column not in header_set:
            errors.append(f"Column {column!r} does not exist in the uploaded file.")
    for required in sorted(REQUIRED_FIELDS):
        if required not in mapping.fields:
            errors.append(f"Required field {required!r} must be mapped.")
    return errors


def apply_mapping(
    mapping: ColumnMapping, row: dict[str, str], schema: CategoryAttributeSchema
) -> dict[str, Any]:
    """Turn one CSV row into an import record shaped like the fixture records.

    Scalar cells stay strings (the price parser handles money text; empty means
    "not provided"). Attribute cells are coerced to the schema's declared type —
    a CSV cell is text, but ``ram_gb: integer`` must land as an integer for the
    schema validator. Coercion failures raise :class:`CsvImportError` so the row
    is rejected with a precise reason instead of silently storing wrong data.
    """
    record: dict[str, Any] = {}
    for field, column in sorted(mapping.fields.items()):
        value = (row.get(column) or "").strip()
        if not value:
            continue  # empty cell = field not provided for this row
        if field.startswith(ATTRIBUTE_PREFIX):
            attribute = field[len(ATTRIBUTE_PREFIX) :]
            spec = schema.properties.get(attribute)
            if spec is None:
                raise CsvImportError(
                    "mapping", f"Unknown attribute {attribute!r} for this category schema."
                )
            record.setdefault("attributes", {})[attribute] = _coerce(attribute, value, spec)
        else:
            record[field] = value
    return record


def _coerce(attribute: str, raw: str, spec: dict[str, Any]) -> Any:
    """Cast one CSV cell to the schema type, or fail the row with a clear reason."""
    kind = spec.get("type", "string")
    if kind == "integer":
        try:
            return int(raw)
        except ValueError:
            raise CsvImportError(
                "coercion",
                f"Attribute {attribute!r} is typed integer but {raw!r} is not one.",
            ) from None
    if kind == "number":
        try:
            return float(raw)
        except ValueError:
            raise CsvImportError(
                "coercion", f"Attribute {attribute!r} is typed number but {raw!r} is not one."
            ) from None
    if kind == "boolean":
        lowered = raw.lower()
        if lowered in ("true", "1"):
            return True
        if lowered in ("false", "0"):
            return False
        raise CsvImportError(
            "coercion",
            f"Attribute {attribute!r} is typed boolean but {raw!r} is not true/false.",
        )
    return raw  # string — and array/object cells fail schema validation as-is


def coerce_typed_attributes(
    attributes: dict[str, Any], schema: CategoryAttributeSchema
) -> dict[str, Any]:
    """Coerce KNOWN schema-typed attribute values; unknown keys pass verbatim.

    Web pages yield TEXT everywhere (8.2 step 5), but ``ram_gb: integer`` must
    land as an integer for the schema validator — the same rule a CSV cell
    obeys. Coercion failures raise :class:`CsvImportError` so the record is
    rejected with a precise reason instead of silently storing wrong data.
    Keys the schema does not know are NOT dropped here: the central validation
    rejects them with the precise reason (extraction never guesses).
    """
    out: dict[str, Any] = {}
    for name, value in attributes.items():
        spec = schema.properties.get(name)
        if spec is None or not isinstance(value, str):
            out[name] = value  # unknown to the schema, or already typed
            continue
        out[name] = _coerce(name, value, spec)
    return out


def mapping_fingerprint(
    category_slug: str, source_id: uuid.UUID, mapping: ColumnMapping, evidence_checksum: str
) -> str:
    """The idempotency key (blueprint 8.4): same file + mapping + source/category.

    A stable SHA-256 over canonical JSON: re-committing the identical upload and
    mapping yields the same fingerprint (→ duplicate, no new observations), while
    ANY change — new file, remapped column, different source or category — yields
    a new one (→ a fresh import batch).
    """
    payload = json.dumps(
        {
            "category": category_slug.strip().lower(),
            "source": str(source_id),
            "mapping": dict(sorted(mapping.fields.items())),
            "checksum": evidence_checksum,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
