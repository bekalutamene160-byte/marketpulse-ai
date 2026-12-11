"""Fixture import: config-driven catalogue population (Phase 3 exit gate).

The gate requires: "import test fixtures for laptops, smartphones, and one third
category using configuration only". This service is the mechanism: it takes a list
of plain record dicts for ANY category slug, validates every record against that
category's stored schema, and lands accepted rows as product + listing + initial
observation. A brand-new category needs ZERO code here — only a category
definition (configuration), which is exactly the ADR-006 extensibility boundary.

Row-level behavior (FR-013 spirit): each record is validated INDEPENDENTLY; a bad
row is rejected with a reason and never blocks the others. The result reports
accepted/rejected counts and per-row reasons — the shape Phase 4's CSV import will
reuse. Idempotency (FR-046): re-importing the same records reuses the product (by
identity key) and the listing (by external_id per source) and records NEW
observations — never duplicate products or listings.

Phase 4 extends the SAME path for the CSV vertical slice: ``dry_run=True`` runs
the full per-row validation while persisting nothing (so the preview can never
disagree with the commit), ``source_id`` attaches rows to an EXISTING source
instead of creating one by name, and the result carries per-row landing plans
and accepted row indexes so the import batch can record per-row outcomes.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from marketpulse.application.ports.catalogue import (
    CategoryRepository,
    ProductRepository,
    SourceRepository,
)
from marketpulse.application.services.catalogue import (
    AVAILABILITY_STATES,
    schema_from_json,
)
from marketpulse.core.errors import AppError, ErrorCode
from marketpulse.core.ids import new_id
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.catalogue_schema import CategoryAttributeSchema
from marketpulse.domain.entities import (
    CategoryDefinition,
    Product,
    ProductListing,
    ProductObservation,
    Source,
)
from marketpulse.domain.normalization import (
    identity_key as build_identity_key,
)
from marketpulse.domain.normalization import (
    money_text,
    normalize_currency,
    normalize_text,
    parse_price,
)


@dataclass(frozen=True, slots=True)
class RejectedRow:
    row_index: int
    reason: str


@dataclass(frozen=True, slots=True)
class FixtureImportResult:
    """The row-level report: what landed, what did not, and why."""

    category_slug: str
    source_name: str
    accepted: int
    rejected: list[RejectedRow] = field(default_factory=list)
    product_ids: list[uuid.UUID] = field(default_factory=list)
    # Populated only for dry-run (preview): the per-row landing plans.
    plans: tuple[PlannedRow, ...] = ()
    # Row indexes of accepted rows, parallel to ``product_ids`` (commit mode):
    # lets the import batch persist per-row outcomes (collection_run_items).
    accepted_rows: tuple[int, ...] = ()

    @property
    def ok(self) -> bool:
        return not self.rejected


@dataclass(frozen=True, slots=True)
class PlannedRow:
    """One accepted row's landing plan: exactly what persistence WILL store.

    Public because ``dry_run`` results carry plans back to the preview report:
    the UI shows the normalized rows the commit would produce, before committing.
    """

    row_index: int
    product: Product
    listing: ProductListing
    price_str: str | None
    currency_str: str | None
    availability: str | None


class FixtureImportService:
    """Imports plain-dict records for any configured category. Configuration only."""

    def __init__(
        self,
        categories: CategoryRepository,
        sources: SourceRepository,
        products: ProductRepository,
    ) -> None:
        self._categories = categories
        self._sources = sources
        self._products = products

    def import_records(
        self,
        *,
        ctx: TenantContext,
        category_slug: str,
        source_name: str | None = None,
        source_id: uuid.UUID | None = None,
        records: list[dict[str, Any]],
        observed_at: datetime | None = None,
        dry_run: bool = False,
        capture_method: str = "csv",
    ) -> FixtureImportResult:
        """Land records through the central validated path (blueprint 8.3).

        ``capture_method`` stamps provenance on every observation (7.3: API/
        webhook/browser/static HTTP/CSV/manual are distinct). The default
        ``csv`` keeps every existing caller unchanged; the Phase 6 website
        collection passes ``web``.
        """
        category = self._categories.get_by_slug(category_slug, ctx.organization_id)
        if category is None:
            raise AppError(
                ErrorCode.NOT_FOUND,
                "The category does not exist for this organization.",
                status_code=404,
                diagnostic=f"fixture import: unknown category slug {category_slug!r}",
            )
        source = self._require_source(ctx, source_name, source_id)
        schema = schema_from_json(category)
        now = observed_at or self._now()
        accepted = 0
        rejected: list[RejectedRow] = []
        product_ids: list[uuid.UUID] = []
        accepted_rows: list[int] = []
        plans: list[PlannedRow] = []

        for index, record in enumerate(records):
            try:
                plan = self._plan_row(
                    ctx=ctx,
                    category=category,
                    schema=schema,
                    source=source,
                    record=record,
                    row_index=index,
                    dry_run=dry_run,
                )
            except AppError as exc:
                rejected.append(RejectedRow(row_index=index, reason=exc.message))
                continue
            accepted += 1
            accepted_rows.append(index)
            plans.append(plan)
            if dry_run:
                continue  # preview mode: identical validation, zero persistence
            observation = ProductObservation(
                id=new_id(),
                organization_id=ctx.organization_id,
                product_id=plan.product.id,
                listing_id=plan.listing.id,
                source_id=source.id,
                capture_method=capture_method,
                observed_at=now,
                collected_at=self._now(),
                price=plan.price_str,
                currency=plan.currency_str,
                availability=plan.availability,
                attributes_snapshot=plan.product.attributes,
                source_url=plan.listing.listing_url,
                content_hash=None,
                quality_status="accepted",
            )
            self._products.add_observation(observation)
            self._products.update_projection(
                plan.product.id,
                ctx.organization_id,
                price=plan.price_str,
                currency=plan.currency_str,
                availability=plan.availability,
                last_observed_at=observation.observed_at,
            )
            product_ids.append(plan.product.id)

        return FixtureImportResult(
            category_slug=category_slug,
            source_name=source.name,
            accepted=accepted,
            rejected=rejected,
            product_ids=product_ids,
            plans=tuple(plans),
            accepted_rows=tuple(accepted_rows),
        )

    def _plan_row(
        self,
        *,
        ctx: TenantContext,
        category: CategoryDefinition,
        schema: CategoryAttributeSchema,
        source: Source,
        record: dict[str, Any],
        row_index: int = 0,
        dry_run: bool = False,
    ) -> PlannedRow:
        attributes = record.get("attributes")
        if not isinstance(attributes, dict):
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "every record needs an 'attributes' object",
                status_code=422,
            )
        errors = schema.validate(attributes)
        if errors:
            raise AppError(ErrorCode.VALIDATION_ERROR, "; ".join(errors), status_code=422)
        display_name = record.get("display_name")
        brand = record.get("brand")
        if not isinstance(display_name, str) or not display_name.strip():
            raise AppError(ErrorCode.VALIDATION_ERROR, "display_name is required", status_code=422)
        if not isinstance(brand, str) or not brand.strip():
            raise AppError(ErrorCode.VALIDATION_ERROR, "brand is required", status_code=422)
        availability = record.get("availability")
        if availability is not None and availability not in AVAILABILITY_STATES:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"availability must be one of: {', '.join(sorted(AVAILABILITY_STATES))}",
                status_code=422,
            )
        price_str = self._price_str(record.get("price"))
        currency_str = self._currency_str(record.get("currency"))
        if (price_str is None) != (currency_str is None):
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "price and currency must be provided together",
                status_code=422,
            )
        external_id = record.get("external_id") or normalize_text(display_name).replace(" ", "-")

        # Product: create or reuse by deterministic identity key (idempotent re-import).
        model = record.get("canonical_model") or display_name
        key = build_identity_key(category_slug=category.slug, brand=brand, model=str(model))
        product = self._products.get_by_identity_key(key, ctx.organization_id)
        if product is None:
            product = Product(
                id=new_id(),
                organization_id=ctx.organization_id,
                category_id=category.id,
                display_name=display_name.strip(),
                brand=brand.strip(),
                manufacturer=record.get("manufacturer"),
                canonical_model=record.get("canonical_model"),
                sku=record.get("sku"),
                gtin=record.get("gtin"),
                canonical_url=record.get("canonical_url"),
                attributes=attributes,
                attributes_schema_version=schema.schema_version,
                identity_key=key,
                lifecycle_status="active",
                current_price=None,
                current_currency=None,
                current_availability=None,
                last_observed_at=None,
                created_at=self._now(),
                updated_at=self._now(),
            )
            if not dry_run:
                # Preview mode plans in memory only: dry-run persists NOTHING.
                self._products.add(product)

        # Listing: create or reuse by (source, external_id) — FR-046 idempotency.
        listing = self._products.get_listing(source.id, str(external_id), ctx.organization_id)
        if listing is None:
            listing = ProductListing(
                id=new_id(),
                organization_id=ctx.organization_id,
                product_id=product.id,
                source_id=source.id,
                external_id=str(external_id),
                title=record.get("listing_title") or display_name.strip(),
                listing_url=record.get("source_url"),
                listing_status="active",
                first_seen_at=self._now(),
                last_seen_at=self._now(),
                created_at=self._now(),
                updated_at=self._now(),
            )
            if not dry_run:
                self._products.add_listing(listing)

        return PlannedRow(
            row_index=row_index,
            product=product,
            listing=listing,
            price_str=price_str,
            currency_str=currency_str,
            availability=availability,
        )

    def _require_source(
        self, ctx: TenantContext, source_name: str | None, source_id: uuid.UUID | None
    ) -> Source:
        """Resolve the source by explicit id (CSV import) or by name (fixtures)."""
        if source_id is not None:
            source = self._sources.get(source_id, ctx.organization_id)
            if source is None:
                raise AppError(
                    ErrorCode.NOT_FOUND,
                    "The source does not exist for this organization.",
                    status_code=404,
                    diagnostic=f"fixture import: unknown source id {source_id}",
                )
            return source
        if source_name is None:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "Either source_name or source_id must be provided.",
                status_code=422,
            )
        for candidate in self._sources.list_for_organization(ctx.organization_id):
            if candidate.name == source_name:
                return candidate
        source = Source(
            id=new_id(),
            organization_id=ctx.organization_id,
            name=source_name,
            source_type="csv",
            is_customer_owned=True,
            created_at=self._now(),
            updated_at=self._now(),
        )
        self._sources.add(source)
        return source

    @staticmethod
    def _price_str(raw: object) -> str | None:
        if raw is None:
            return None
        parsed = parse_price(raw)
        return None if parsed is None else money_text(parsed)

    @staticmethod
    def _currency_str(raw: object) -> str | None:
        return normalize_currency(raw) if raw is not None else None

    def _now(self) -> datetime:
        return datetime.now(UTC)
