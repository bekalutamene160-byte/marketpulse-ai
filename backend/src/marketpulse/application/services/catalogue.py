"""Catalogue use cases: categories, products, and the observation history (Phase 3).

Business rules that live here (all deterministic, all unit-testable without a DB):

- Category schemas are CONFIGURATION: creating or changing one validates the schema
  shape immediately and records a ``schema_version``; a change always bumps the
  version (ADR-006), and products remember which version they were written against.
- Product attributes are validated against the CURRENT category schema before any
  write; unknown/missing/mistyped attributes are rejected with 422 (FR-021).
- ``identity_key`` is derived deterministically and unique per tenant; a duplicate
  is a CONFLICT (FR-020, blueprint 7.5 canonical identity).
- Observations are APPEND-ONLY (ADR-005, FR-025/044): a new accepted observation
  inserts a row and replaces the product's current projection; history is never
  rewritten. ``observed_at`` may not lie about the future (bounded clock skew).
- Money is parsed to ``Decimal`` and stored as text; currency is a separate ISO
  code; the two travel together (blueprint 7.7).

Role checks (who may write) are enforced at the API boundary; the service assumes
an authorized caller, keeping use cases role-agnostic and test-focused.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any

from marketpulse.application.ports.catalogue import (
    CategoryRepository,
    ProductRepository,
    SourceRepository,
)
from marketpulse.application.services.audit import AuditService
from marketpulse.core.clock import Clock
from marketpulse.core.errors import AppError, ErrorCode
from marketpulse.core.ids import new_id
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.audit import AuditAction
from marketpulse.domain.catalogue_schema import CategoryAttributeSchema, SchemaError
from marketpulse.domain.entities import (
    CategoryDefinition,
    Product,
    ProductObservation,
    Source,
)
from marketpulse.domain.normalization import (
    identity_key as build_identity_key,
)
from marketpulse.domain.normalization import (
    money_text,
    normalize_currency,
    normalize_identifier,
    parse_price,
)

#: Closed vocabularies — a value outside them is a validation error, not a silent string.
SOURCE_TYPES = frozenset({"manual", "csv", "web", "api"})
CAPTURE_METHODS = frozenset({"manual", "csv", "web", "api"})
AVAILABILITY_STATES = frozenset({"in_stock", "out_of_stock", "preorder", "unknown"})
LIFECYCLE_STATES = frozenset({"active", "retired"})

_MAX_PAGE = 200
_FUTURE_SKEW = timedelta(minutes=5)


class CatalogueService:
    def __init__(
        self,
        categories: CategoryRepository,
        sources: SourceRepository,
        products: ProductRepository,
        audit: AuditService,
        clock: Clock,
    ) -> None:
        self._categories = categories
        self._sources = sources
        self._products = products
        self._audit = audit
        self._clock = clock

    # --- categories (configuration, ADR-006) ---

    def create_category(
        self,
        *,
        ctx: TenantContext,
        slug: str,
        display_name: str,
        attributes_schema: dict[str, Any],
        required: list[str] | None = None,
        comparison_profile: dict[str, Any] | None = None,
    ) -> CategoryDefinition:
        slug = normalize_identifier(slug)
        if not slug or len(slug) > 64:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "Category slug must be 1-64 letters, digits or hyphens.",
                status_code=422,
                diagnostic=f"category slug rejected: {slug!r}",
            )
        display_name = display_name.strip()
        if not display_name or len(display_name) > 200:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "Category display name must be 1-200 characters.",
                status_code=422,
            )
        schema = self._parse_schema(attributes_schema, required or [], version=1)
        if self._categories.get_by_slug(slug, ctx.organization_id) is not None:
            raise AppError(
                ErrorCode.CONFLICT,
                "A category with that slug already exists.",
                status_code=409,
                diagnostic=f"category slug conflict: {slug}",
            )
        now = self._clock.utcnow()
        category = CategoryDefinition(
            id=new_id(),
            organization_id=ctx.organization_id,
            slug=slug,
            display_name=display_name,
            schema_version=1,
            attributes_schema=schema_to_json(schema),
            comparison_profile=comparison_profile or {},
            created_at=now,
            updated_at=now,
        )
        self._categories.add(category)
        self._audit.record(
            ctx=ctx,
            action=AuditAction.CATEGORY_CREATED,
            entity_type="category",
            entity_id=category.id,
            metadata={"slug": slug, "schema_version": 1},
        )
        return category

    def update_category(
        self,
        *,
        ctx: TenantContext,
        category_id: uuid.UUID,
        attributes_schema: dict[str, Any],
        required: list[str] | None = None,
        display_name: str | None = None,
    ) -> CategoryDefinition:
        """A schema change ALWAYS bumps ``schema_version`` (ADR-006 versioning rule)."""
        category = self._require_category(category_id, ctx.organization_id)
        schema = self._parse_schema(
            attributes_schema, required or [], version=category.schema_version + 1
        )
        updated = CategoryDefinition(
            id=category.id,
            organization_id=category.organization_id,
            slug=category.slug,
            display_name=(display_name or category.display_name).strip(),
            schema_version=category.schema_version + 1,
            attributes_schema=schema_to_json(schema),
            comparison_profile=category.comparison_profile,
            created_at=category.created_at,
            updated_at=self._clock.utcnow(),
        )
        self._categories.add(updated)
        return updated

    def list_categories(self, ctx: TenantContext) -> list[CategoryDefinition]:
        return sorted(
            self._categories.list_for_organization(ctx.organization_id), key=lambda c: c.slug
        )

    def get_category(self, ctx: TenantContext, category_id: uuid.UUID) -> CategoryDefinition:
        return self._require_category(category_id, ctx.organization_id)

    # --- products (category-neutral core, FR-020) ---

    def create_product(
        self,
        *,
        ctx: TenantContext,
        category_id: uuid.UUID,
        display_name: str,
        brand: str,
        attributes: dict[str, Any],
        manufacturer: str | None = None,
        canonical_model: str | None = None,
        sku: str | None = None,
        gtin: str | None = None,
        canonical_url: str | None = None,
    ) -> Product:
        category = self._require_category(category_id, ctx.organization_id)
        schema = schema_from_json(category)
        errors = schema.validate(attributes)
        if errors:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "Product attributes do not match the category schema.",
                status_code=422,
                diagnostic="; ".join(errors),
            )
        product = self._build_product(
            ctx=ctx,
            category=category,
            display_name=display_name,
            brand=brand,
            attributes=attributes,
            schema=schema,
            manufacturer=manufacturer,
            canonical_model=canonical_model,
            sku=sku,
            gtin=gtin,
            canonical_url=canonical_url,
        )
        existing = self._products.get_by_identity_key(product.identity_key, ctx.organization_id)
        if existing is not None:
            raise AppError(
                ErrorCode.CONFLICT,
                "A product with the same identity already exists in this category.",
                status_code=409,
                diagnostic=f"identity_key conflict: {product.identity_key}",
            )
        self._products.add(product)
        self._audit.record(
            ctx=ctx,
            action=AuditAction.PRODUCT_CREATED,
            entity_type="product",
            entity_id=product.id,
            metadata={"identity_key": product.identity_key, "category": category.slug},
        )
        return product

    def get_product(self, ctx: TenantContext, product_id: uuid.UUID) -> Product:
        product = self._products.get(product_id, ctx.organization_id)
        if product is None:
            raise self._not_found("product", product_id)
        return product

    def list_products(
        self,
        ctx: TenantContext,
        *,
        category_slug: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[Product], int]:
        if not 1 <= limit <= _MAX_PAGE:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"limit must be between 1 and {_MAX_PAGE}.",
                status_code=422,
            )
        if offset < 0:
            raise AppError(ErrorCode.VALIDATION_ERROR, "offset must be >= 0.", status_code=422)
        category_id: uuid.UUID | None = None
        if category_slug is not None:
            category = self._categories.get_by_slug(category_slug, ctx.organization_id)
            if category is None:
                raise self._not_found("category", category_slug)
            category_id = category.id
        products = self._products.list_for_organization(
            ctx.organization_id, category_id=category_id, limit=limit, offset=offset
        )
        total = self._products.count_for_organization(ctx.organization_id, category_id=category_id)
        return products, total

    # --- sources (minimal Phase 3 provenance roots; FR-012 separation flag) ---

    def create_source(
        self, *, ctx: TenantContext, name: str, source_type: str = "manual"
    ) -> Source:
        name = name.strip()
        if not name or len(name) > 120:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "Source name must be 1-120 characters.",
                status_code=422,
            )
        if source_type not in SOURCE_TYPES:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"source_type must be one of: {', '.join(sorted(SOURCE_TYPES))}.",
                status_code=422,
            )
        for existing in self._sources.list_for_organization(ctx.organization_id):
            if existing.name == name:
                raise AppError(
                    ErrorCode.CONFLICT,
                    "A source with that name already exists.",
                    status_code=409,
                    diagnostic=f"source name conflict: {name}",
                )
        now = self._clock.utcnow()
        source = Source(
            id=new_id(),
            organization_id=ctx.organization_id,
            name=name,
            source_type=source_type,
            is_customer_owned=True,
            created_at=now,
            updated_at=now,
        )
        self._sources.add(source)
        self._audit.record(
            ctx=ctx,
            action=AuditAction.SOURCE_CREATED,
            entity_type="source",
            entity_id=source.id,
            metadata={"name": name, "source_type": source_type},
        )
        return source

    def list_sources(self, ctx: TenantContext) -> list[Source]:
        return self._sources.list_for_organization(ctx.organization_id)

    # --- observations: append-only history + current projection (ADR-005) ---

    def record_observation(
        self,
        *,
        ctx: TenantContext,
        product_id: uuid.UUID,
        source_id: uuid.UUID,
        capture_method: str,
        observed_at: datetime | None = None,
        price: object = None,
        currency: str | None = None,
        availability: str | None = None,
        listing_id: uuid.UUID | None = None,
        source_url: str | None = None,
        content_hash: str | None = None,
    ) -> ProductObservation:
        product = self._products.get(product_id, ctx.organization_id)
        if product is None:
            raise self._not_found("product", product_id)
        source = self._sources.get(source_id, ctx.organization_id)
        if source is None:
            raise self._not_found("source", source_id)
        if capture_method not in CAPTURE_METHODS:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"capture_method must be one of: {', '.join(sorted(CAPTURE_METHODS))}.",
                status_code=422,
            )
        if availability is not None and availability not in AVAILABILITY_STATES:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"availability must be one of: {', '.join(sorted(AVAILABILITY_STATES))}.",
                status_code=422,
            )
        parsed_price = parse_price(price) if price is not None else None
        parsed_currency = normalize_currency(currency) if currency is not None else None
        if (parsed_price is None) != (parsed_currency is None):
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "price and currency must be provided together.",
                status_code=422,
            )
        now = self._clock.utcnow()
        effective_observed_at = observed_at or now
        if effective_observed_at > now + _FUTURE_SKEW:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "observed_at cannot be in the future.",
                status_code=422,
            )
        observation = ProductObservation(
            id=new_id(),
            organization_id=ctx.organization_id,
            product_id=product.id,
            listing_id=listing_id,
            source_id=source.id,
            capture_method=capture_method,
            observed_at=effective_observed_at,
            collected_at=now,
            price=None if parsed_price is None else money_text(parsed_price),
            currency=parsed_currency,
            availability=availability,
            attributes_snapshot=product.attributes,
            source_url=source_url,
            content_hash=content_hash,
            quality_status="accepted",
        )
        # APPEND ONLY: insert the history row, then replace the replaceable projection.
        self._products.add_observation(observation)
        if observation.quality_status == "accepted":
            self._products.update_projection(
                product.id,
                ctx.organization_id,
                price=observation.price,
                currency=observation.currency,
                availability=observation.availability,
                last_observed_at=observation.observed_at,
            )
        self._audit.record(
            ctx=ctx,
            action=AuditAction.OBSERVATION_RECORDED,
            entity_type="observation",
            entity_id=observation.id,
            metadata={"product_id": str(product.id), "source": source.name},
        )
        return observation

    def list_history(
        self,
        ctx: TenantContext,
        product_id: uuid.UUID,
        *,
        limit: int = 50,
        before: datetime | None = None,
    ) -> list[ProductObservation]:
        if not 1 <= limit <= _MAX_PAGE:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"limit must be between 1 and {_MAX_PAGE}.",
                status_code=422,
            )
        if self._products.get(product_id, ctx.organization_id) is None:
            raise self._not_found("product", product_id)
        return self._products.list_observations(
            product_id, ctx.organization_id, limit=limit, before=before
        )

    # --- internal helpers ---

    def _build_product(
        self,
        *,
        ctx: TenantContext,
        category: CategoryDefinition,
        display_name: str,
        brand: str,
        attributes: dict[str, Any],
        schema: CategoryAttributeSchema,
        manufacturer: str | None,
        canonical_model: str | None,
        sku: str | None,
        gtin: str | None,
        canonical_url: str | None,
    ) -> Product:
        display_name = (display_name or "").strip()
        brand = (brand or "").strip()
        if not display_name or len(display_name) > 300:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "display_name must be 1-300 characters.",
                status_code=422,
            )
        if not brand or len(brand) > 120:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "brand must be 1-120 characters.",
                status_code=422,
            )
        now = self._clock.utcnow()
        key = build_identity_key(
            category_slug=category.slug,
            brand=brand,
            model=canonical_model or display_name,
        )
        return Product(
            id=new_id(),
            organization_id=ctx.organization_id,
            category_id=category.id,
            display_name=display_name,
            brand=brand,
            manufacturer=(manufacturer or None) and manufacturer.strip(),
            canonical_model=(canonical_model or None) and canonical_model.strip(),
            sku=(sku or None) and sku.strip(),
            gtin=(gtin or None) and gtin.strip(),
            canonical_url=(canonical_url or None) and canonical_url.strip(),
            attributes=attributes,
            attributes_schema_version=schema.schema_version,
            identity_key=key,
            lifecycle_status="active",
            current_price=None,
            current_currency=None,
            current_availability=None,
            last_observed_at=None,
            created_at=now,
            updated_at=now,
        )

    def _require_category(self, category_id: uuid.UUID, org_id: uuid.UUID) -> CategoryDefinition:
        category = self._categories.get(category_id, org_id)
        if category is None:
            raise self._not_found("category", category_id)
        return category

    def _parse_schema(
        self, attributes_schema: dict[str, Any], required: list[str], *, version: int
    ) -> CategoryAttributeSchema:
        try:
            return CategoryAttributeSchema(
                schema_version=version, required=tuple(required), properties=attributes_schema
            )
        except SchemaError as exc:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"The category schema is not valid: {exc}",
                status_code=422,
                diagnostic=str(exc),
            ) from exc

    @staticmethod
    def _not_found(entity: str, identifier: object) -> AppError:
        return AppError(
            ErrorCode.NOT_FOUND,
            "The requested item does not exist.",
            status_code=404,
            diagnostic=f"{entity} {identifier} not found for the current tenant",
        )


def schema_from_json(category: CategoryDefinition) -> CategoryAttributeSchema:
    """Rebuild the validated schema object from a category definition's JSON."""
    schema_json = category.attributes_schema
    return CategoryAttributeSchema(
        schema_version=category.schema_version,
        required=tuple(schema_json.get("required", [])),
        properties=schema_json.get("properties", {}),
    )


def schema_to_json(schema: CategoryAttributeSchema) -> dict[str, Any]:
    """The wire/storage form: a plain JSON-serializable dict (version included)."""
    return {
        "schema_version": schema.schema_version,
        "required": list(schema.required),
        "properties": schema.properties,
    }
