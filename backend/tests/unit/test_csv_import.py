"""Unit tests for the safe CSV ingestion primitives (Phase 4, blueprint 8.4)."""

from __future__ import annotations

import uuid

import pytest

from marketpulse.domain.catalogue_schema import CategoryAttributeSchema
from marketpulse.domain.csv_import import (
    ColumnMapping,
    CsvImportError,
    apply_mapping,
    mapping_fingerprint,
    parse_csv,
    validate_mapping,
)

SCHEMA = CategoryAttributeSchema(
    schema_version=1,
    required=("ram_gb",),
    properties={
        "ram_gb": {"type": "integer", "minimum": 1},
        "screen_inches": {"type": "number"},
        "hdr": {"type": "boolean"},
        "tags": {"type": "array"},
    },
)


def test_parse_csv_reads_rows_and_detects_the_delimiter() -> None:
    parsed = parse_csv(b"name;price\nA;1.00\nB;2.00\n", max_bytes=1000, max_rows=10)
    assert parsed.delimiter == ";"
    assert parsed.header == ("name", "price")
    assert parsed.row_count == 2
    assert parsed.rows[1] == {"name": "B", "price": "2.00"}


def test_parse_csv_tolerates_a_bom_and_skips_empty_rows() -> None:
    data = "\ufeffname,price\n\nA,1.00\n,,\nB,2.00\n".encode()
    parsed = parse_csv(data, max_bytes=1000, max_rows=10)
    assert parsed.header == ("name", "price")  # BOM stripped from the first header cell
    assert parsed.row_count == 2  # the blank and all-empty rows are noise, not rows


def test_parse_csv_enforces_the_row_and_size_limits() -> None:
    with pytest.raises(CsvImportError) as big:
        parse_csv(b"x" * 11, max_bytes=10, max_rows=10)
    assert big.value.reason == "too_large"
    with pytest.raises(CsvImportError) as many:
        parse_csv(b"name\n" + b"a\n" * 5, max_bytes=1000, max_rows=4)
    assert many.value.reason == "too_many_rows"


def test_parse_csv_enforces_column_and_cell_limits() -> None:
    with pytest.raises(CsvImportError) as cols:
        parse_csv(",".join(f"c{i}" for i in range(201)).encode(), max_bytes=10**6, max_rows=10)
    assert cols.value.reason == "too_many_columns"
    with pytest.raises(CsvImportError) as cell:
        parse_csv(b"name\n" + b"x" * 101 + b"\n", max_bytes=10**6, max_rows=10, max_cell_chars=100)
    assert cell.value.reason == "cell_too_long"


def test_parse_csv_rejects_binary_shapes_and_bad_encoding() -> None:
    with pytest.raises(CsvImportError) as empty:
        parse_csv(b"", max_bytes=100, max_rows=10)
    assert empty.value.reason == "empty"
    with pytest.raises(CsvImportError) as xlsx:
        parse_csv(b"PK\x03\x04-not-really-zip", max_bytes=100, max_rows=10)
    assert xlsx.value.reason == "format"  # a renamed .xlsx never becomes rows
    with pytest.raises(CsvImportError) as binary:
        parse_csv(b"name\x00price\n1,2\n", max_bytes=100, max_rows=10)
    assert binary.value.reason == "format"
    with pytest.raises(CsvImportError) as encoding:
        parse_csv(b"name,price\n\xff\xfe,2\n", max_bytes=100, max_rows=10)
    assert encoding.value.reason == "encoding"


def test_parse_csv_rejects_broken_headers() -> None:
    with pytest.raises(CsvImportError):
        parse_csv(b"a,,b\n1,2,3\n", max_bytes=100, max_rows=10)  # empty column name
    with pytest.raises(CsvImportError):
        parse_csv(b"a,a\n1,2\n", max_bytes=100, max_rows=10)  # duplicate column names
    with pytest.raises(CsvImportError):
        parse_csv(b"\n\n", max_bytes=100, max_rows=10)  # no header at all


def test_parse_csv_tolerates_short_rows_and_rejects_long_ones() -> None:
    parsed = parse_csv(b"name,price\nA\n", max_bytes=100, max_rows=10)
    assert parsed.rows[0] == {"name": "A", "price": ""}  # missing cell padded empty
    with pytest.raises(CsvImportError) as long_row:
        parse_csv(b"name,price\nA,1.00,surprise\n", max_bytes=100, max_rows=10)
    assert "but the header has 2 columns" in long_row.value.message


MAPPING = ColumnMapping(
    fields={
        "display_name": "Product Name",
        "brand": "Brand",
        "price": "Price",
        "attributes.ram_gb": "RAM (GB)",
    }
)


def test_validate_mapping_reports_every_problem_at_once() -> None:
    header = ("Product Name", "Brand", "Price", "RAM (GB)")
    bad = ColumnMapping(
        fields={"display_name": "Nope", "attributes.gpu": "RAM (GB)", "nonsense": "Brand"}
    )
    errors = validate_mapping(bad, header, ["ram_gb"])
    joined = "\n".join(errors)
    assert "brand' must be mapped" in joined  # required field missing
    assert "Unknown attribute 'gpu'" in joined
    assert "Unknown import field 'nonsense'" in joined
    assert "Column 'Nope' does not exist" in joined


def test_validate_mapping_accepts_a_correct_mapping() -> None:
    header = ("Product Name", "Brand", "Price", "RAM (GB)")
    assert validate_mapping(MAPPING, header, ["ram_gb"]) == []


def test_apply_mapping_coerces_values_to_the_schema_types() -> None:
    row = {
        "Product Name": "NexaBook 15",
        "Brand": "Nexa",
        "Price": "1299.99",
        "RAM (GB)": "16",
        "Screen": "",  # empty cell = field not provided for this row
    }
    mapping = ColumnMapping(
        fields={
            "display_name": "Product Name",
            "brand": "Brand",
            "price": "Price",
            "attributes.ram_gb": "RAM (GB)",
            "attributes.screen_inches": "Screen",
        }
    )
    record = apply_mapping(mapping, row, SCHEMA)
    assert record["display_name"] == "NexaBook 15"
    assert record["price"] == "1299.99"  # money stays text (7.7); parser handles it
    assert record["attributes"] == {"ram_gb": 16}  # string cell -> schema integer
    assert "screen_inches" not in record["attributes"]


def test_apply_mapping_coercion_failure_names_the_row_problem() -> None:
    row = {"Product Name": "X", "Brand": "Y", "RAM (GB)": "sixteen"}
    mapping = ColumnMapping(
        fields={
            "display_name": "Product Name",
            "brand": "Brand",
            "attributes.ram_gb": "RAM (GB)",
        }
    )
    with pytest.raises(CsvImportError) as err:
        apply_mapping(mapping, row, SCHEMA)
    assert "typed integer" in err.value.message  # precise reason -> row-level rejection


def test_mapping_fingerprint_changes_with_any_input() -> None:
    source = uuid.uuid4()
    base = mapping_fingerprint("laptops", source, MAPPING, "checksum-1")
    assert base == mapping_fingerprint("laptops", source, MAPPING, "checksum-1")
    assert base != mapping_fingerprint("laptops", source, MAPPING, "checksum-2")
    remapped = ColumnMapping(fields={**MAPPING.fields, "brand": "Other Column"})
    assert base != mapping_fingerprint("laptops", source, remapped, "checksum-1")
    assert base != mapping_fingerprint("monitors", source, MAPPING, "checksum-1")
    assert base != mapping_fingerprint("laptops", uuid.uuid4(), MAPPING, "checksum-1")
