"""Category attribute schemas: versioned, configuration-driven validation (ADR-006).

A category definition carries a JSON-Schema-shaped description of the attributes
every product in that category may have. This module owns the VALIDATION HALF of
that contract: a pure, deterministic validator that decides whether an attributes
object is acceptable for a category version. No framework imports (blueprint 5.4),
no third-party JSON Schema dependency: the supported subset is explicit, closed and
fully unit-tested — ``type`` (with ``array``/``object`` shallow checks), ``required``,
``enum``, numeric bounds and string length bounds. Everything else a category might
want later (cross-field rules, unit conversion) belongs to normalization utilities
or a future version, not to hidden magic here.

Schema versioning rule: a category definition's ``schema_version`` must be bumped
whenever its schema changes. A product row stores the ``schema_version`` it was
validated against, so old observations stay interpretable after the schema evolves.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

_ATTRIBUTE_TYPES = frozenset({"string", "number", "integer", "boolean", "array", "object"})


class SchemaError(Exception):
    """The category schema ITSELF is malformed (configuration bug, not user input)."""


@dataclass(frozen=True, slots=True)
class CategoryAttributeSchema:
    """A validated, immutable attribute schema for one category version."""

    schema_version: int
    required: tuple[str, ...]
    properties: dict[str, dict[str, Any]]

    def __post_init__(self) -> None:
        if self.schema_version < 1:
            raise SchemaError("schema_version must be >= 1")
        for name in self.required:
            if name not in self.properties:
                raise SchemaError(f"required attribute {name!r} has no property definition")
        for name, spec in self.properties.items():
            if not isinstance(name, str) or not name:
                raise SchemaError("attribute names must be non-empty strings")
            if not isinstance(spec, dict) or spec.get("type") not in _ATTRIBUTE_TYPES:
                raise SchemaError(
                    f"attribute {name!r} needs a 'type' from {sorted(_ATTRIBUTE_TYPES)}"
                )

    def validate(self, attributes: object) -> list[str]:
        """Return every violation as a human-readable message (empty list = valid).

        Unknown attributes are REJECTED (fail closed): a typo like ``ram_size``
        must surface as an error, not silently disappear into the JSONB blob.
        """
        if not isinstance(attributes, dict):
            return ["attributes must be a JSON object"]
        errors: list[str] = []
        for name in self.required:
            if name not in attributes:
                errors.append(f"missing required attribute {name!r}")
        for name, value in attributes.items():
            spec = self.properties.get(name)
            if spec is None:
                errors.append(f"unknown attribute {name!r} for this category schema")
                continue
            errors.extend(self._validate_value(name, spec, value))
        return errors

    def _validate_value(self, name: str, spec: dict[str, Any], value: object) -> list[str]:
        kind = spec["type"]
        if value is None:
            if spec.get("nullable") is True:
                return []
            return [f"attribute {name!r} must not be null"]
        if kind == "string":
            if not isinstance(value, str):
                return [f"attribute {name!r} must be a string"]
            minimum = spec.get("minLength")
            maximum = spec.get("maxLength")
            if minimum is not None and len(value) < minimum:
                return [f"attribute {name!r} must be at least {minimum} characters"]
            if maximum is not None and len(value) > maximum:
                return [f"attribute {name!r} must be at most {maximum} characters"]
        elif kind in ("number", "integer"):
            if kind == "integer" and (not isinstance(value, int) or isinstance(value, bool)):
                return [f"attribute {name!r} must be an integer"]
            if kind == "number" and (
                not isinstance(value, (int, float)) or isinstance(value, bool)
            ):
                return [f"attribute {name!r} must be a number"]
            minimum = spec.get("minimum")
            maximum = spec.get("maximum")
            if minimum is not None and value < minimum:
                return [f"attribute {name!r} must be >= {minimum}"]
            if maximum is not None and value > maximum:
                return [f"attribute {name!r} must be <= {maximum}"]
        elif kind == "boolean":
            if not isinstance(value, bool):
                return [f"attribute {name!r} must be a boolean"]
        elif kind == "array" and not isinstance(value, list):
            return [f"attribute {name!r} must be an array"]
        elif kind == "object" and not isinstance(value, dict):
            return [f"attribute {name!r} must be an object"]
        enum = spec.get("enum")
        if enum is not None and value not in enum:
            return [f"attribute {name!r} must be one of: {', '.join(str(v) for v in enum)}"]
        return []

    def property_names(self) -> list[str]:
        """Attribute names in definition order, for building UI forms."""
        return list(self.properties.keys())


def build_attribute_schema(
    schema_version: int, required: list[str], properties: dict[str, dict[str, Any]]
) -> CategoryAttributeSchema:
    """Construct a schema, surfacing configuration errors as SchemaError."""
    return CategoryAttributeSchema(
        schema_version=schema_version, required=tuple(required), properties=properties
    )
