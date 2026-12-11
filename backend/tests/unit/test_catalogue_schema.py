"""Unit tests for the versioned category attribute schema validator (ADR-006)."""

from __future__ import annotations

import pytest

from marketpulse.domain.catalogue_schema import SchemaError, build_attribute_schema

LAPTOP_PROPERTIES = {
    "processor_family": {"type": "string", "enum": ["intel", "amd", "arm"], "label": "Processor"},
    "ram_gb": {"type": "integer", "minimum": 1, "maximum": 512},
    "screen_inches": {"type": "number", "minimum": 5, "maximum": 21},
    "touchscreen": {"type": "boolean"},
    "ports": {"type": "array"},
    "oem_metadata": {"type": "object"},
    "warranty_note": {"type": "string", "nullable": True, "maxLength": 200},
}


def _schema() -> object:
    return build_attribute_schema(1, ["ram_gb"], LAPTOP_PROPERTIES)


def test_a_valid_attributes_object_passes() -> None:
    schema = _schema()
    errors = schema.validate(
        {
            "processor_family": "intel",
            "ram_gb": 16,
            "screen_inches": 14.5,
            "touchscreen": True,
            "ports": ["usb-c", "hdmi"],
            "oem_metadata": {"wattage": 65},
            "warranty_note": None,
        }
    )
    assert errors == []


def test_missing_required_attribute_is_rejected() -> None:
    schema = _schema()
    errors = schema.validate({"screen_inches": 14})
    assert any("missing required attribute 'ram_gb'" in e for e in errors)


def test_unknown_attribute_is_rejected_fail_closed() -> None:
    schema = _schema()
    errors = schema.validate({"ram_gb": 16, "ram_size": "16GB"})
    assert any("unknown attribute 'ram_size'" in e for e in errors)


def test_wrong_type_and_enum_and_bounds_are_rejected() -> None:
    schema = _schema()
    errors = schema.validate(
        {"ram_gb": "16", "processor_family": "mips", "screen_inches": 99, "touchscreen": "yes"}
    )
    joined = "; ".join(errors)
    assert "'ram_gb' must be an integer" in joined
    assert "'processor_family' must be one of" in joined
    assert "'screen_inches' must be <= 21" in joined
    assert "'touchscreen' must be a boolean" in joined


def test_nullable_allows_null_but_plain_type_does_not() -> None:
    schema = _schema()
    assert schema.validate({"ram_gb": 8, "warranty_note": None}) == []
    errors = schema.validate({"ram_gb": None})
    assert any("'ram_gb' must not be null" in e for e in errors)


def test_non_object_attributes_is_rejected() -> None:
    schema = _schema()
    assert schema.validate(["ram", 16]) != []


def test_a_required_attribute_without_a_property_is_a_schema_bug() -> None:
    with pytest.raises(SchemaError):
        build_attribute_schema(1, ["battery_wh"], {"ram_gb": {"type": "integer"}})


def test_an_attribute_without_a_known_type_is_a_schema_bug() -> None:
    with pytest.raises(SchemaError):
        build_attribute_schema(1, [], {"ram": {"type": "gigabytes"}})


def test_schema_version_must_be_positive() -> None:
    with pytest.raises(SchemaError):
        build_attribute_schema(0, [], {"ram_gb": {"type": "integer"}})
