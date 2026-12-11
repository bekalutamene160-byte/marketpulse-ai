"""Reports domain (Phase 13, blueprint FR-085 + §20 Phase 13 + §11.3).

The rules of the house, stated once:

- **Deterministic composition** (ADR-009): a report is assembled from rows that
  already exist in the database by pure Python functions — same inputs, same
  bytes, every time. ``REPORT_VERSION`` stamps the composition logic; a changed
  composer ships as a new version, never a silent rewrite.
- **Evidence before explanation** (§1.2.2): every section row carries the
  entity reference and the ``observed_at`` timestamp it came from; the report
  carries ``limitations`` stating what the data CANNOT say (FR-085: source
  references and generation time are preserved).
- **No fabricated certainty**: an empty section is an empty section ("no data
  yet"), never a filler row. No margin, cost, stock, or sales data exists in
  the system, so no report claims profitability (the Phase 11 honesty rule).
- **Reversible internal writes** (§11.3): reports are draft rows that an owner
  can delete; they never touch observations, products, or history.
- **Exports are deterministic renders** of the stored snapshot (FR-085: "export
  a report" exit gate). Markdown keeps the human-readable tables; CSV is a
  lossless long-format export (one row per item field) so spreadsheets and
  downstream tools can consume every value. PDF is deliberately NOT in v1 —
  FR-085 itself schedules CSV/PDF export for later; Markdown + CSV satisfy the
  Phase 13 exit gate without a heavy rendering dependency.

This module is PURE: no I/O, no frameworks. The infrastructure provider gathers
the input dataclasses; the service persists the snapshot; this module owns the
vocabulary, the composition, the validation, and the rendering.
"""

from __future__ import annotations

import csv
import io
import uuid
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from statistics import median

REPORT_VERSION = 1

TITLE_MAX = 200
IDEMPOTENCY_KEY_MAX = 120
CATEGORY_SLUG_MAX = 64

EXPORT_FORMATS: tuple[str, ...] = ("markdown", "csv")


class ReportKind(StrEnum):
    """The four deterministic composers shipped in v1 (§20 Phase 13)."""

    MARKET_SNAPSHOT = "market_snapshot"
    PRICE_POSITION = "price_position"
    COMPETITOR_OVERVIEW = "competitor_overview"
    OPPORTUNITY_REVIEW = "opportunity_review"


REPORT_KINDS: frozenset[str] = frozenset(kind.value for kind in ReportKind)

#: v1 ships drafts only: rows are reversible internal writes (§11.3), deleted
#: by their owner; there is no publish/approval workflow to model honestly yet.
REPORT_STATUS_DRAFT = "draft"

_LIMITATIONS: dict[str, str] = {
    ReportKind.MARKET_SNAPSHOT.value: (
        "Counts and health are as stored at generation time. Freshness is each "
        "source's own last successful sync, not a live check. No sales, stock, "
        "or profitability data exists in the system."
    ),
    ReportKind.PRICE_POSITION.value: (
        "Prices are the latest accepted observations from confirmed matches "
        "only; comparability is per currency and variant bucket. Missing "
        "competitor prices reduce coverage and are shown as missing. No margin "
        "or cost data exists, so no profitability is implied."
    ),
    ReportKind.COMPETITOR_OVERVIEW.value: (
        "Competitor records reflect the owner-approved monitoring state. "
        "Category coverage is the owner's verified assessment, not a live "
        "catalogue crawl. No sales, stock, or profitability data exists in "
        "the system."
    ),
    ReportKind.OPPORTUNITY_REVIEW.value: (
        "Scores and confidences are the stored deterministic engine output "
        "(version stamped on each row). No profitability is claimed anywhere."
    ),
}


def limitations_for(kind: str) -> str:
    """The honest limitations text carried on every report of this kind."""
    return _LIMITATIONS[kind]


# --- stored shapes -------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ReportSection:
    """One titled block of rows (display-ready values; None = honestly missing)."""

    title: str
    rows: tuple[dict[str, object], ...]
    notes: str | None = None


@dataclass(frozen=True, slots=True)
class ReportSnapshot:
    """One ``reports`` row (read shape)."""

    id: uuid.UUID
    organization_id: uuid.UUID
    created_by: uuid.UUID | None
    kind: str
    title: str
    status: str
    params: dict[str, object]
    sections: tuple[ReportSection, ...]
    citations: tuple[dict[str, object], ...]
    limitations: str
    report_version: int
    generated_at: datetime
    generation_ms: int | None
    idempotency_key: str | None
    created_at: datetime


# --- provider inputs (gathered by infrastructure, consumed by composers) --------------


@dataclass(frozen=True, slots=True)
class CategoryCount:
    id: uuid.UUID
    slug: str
    display_name: str
    product_count: int


@dataclass(frozen=True, slots=True)
class SourceHealthRow:
    id: uuid.UUID
    name: str
    source_type: str
    is_customer_owned: bool
    status: str
    last_sync_ok_at: datetime | None
    next_sync_at: datetime | None
    failure_streak: int
    source_url: str | None = None


@dataclass(frozen=True, slots=True)
class CompetitorRow:
    id: uuid.UUID
    name: str
    lifecycle: str
    classification: str
    origin: str
    coverage_slugs: tuple[str, ...]
    updated_at: datetime
    canonical_url: str | None = None


@dataclass(frozen=True, slots=True)
class OpenAlertRow:
    id: uuid.UUID
    title: str
    severity: str
    status: str
    created_at: datetime
    source_url: str | None = None


@dataclass(frozen=True, slots=True)
class PriceComparable:
    """One customer product with its comparable competitor prices (same bucket).

    The provider is responsible for bucket safety (Phase 8's currency/variant
    rule): only prices in the SAME currency and variant bucket as the product's
    own are included. The domain computes the statistics from these raw facts.
    """

    product_id: uuid.UUID
    product_name: str
    category_slug: str
    currency: str
    our_price: Decimal | None
    competitor_prices: tuple[Decimal, ...]
    last_observed_at: datetime | None
    canonical_url: str | None = None


@dataclass(frozen=True, slots=True)
class OpportunityFact:
    id: uuid.UUID
    category_slug: str
    display_name: str
    score: Decimal
    confidence: Decimal
    status: str
    score_version: int
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class SnapshotInputs:
    generated_at: datetime
    categories: tuple[CategoryCount, ...]
    sources: tuple[SourceHealthRow, ...]
    competitors: tuple[CompetitorRow, ...]
    open_alerts: tuple[OpenAlertRow, ...]


@dataclass(frozen=True, slots=True)
class PriceInputs:
    generated_at: datetime
    category_slug: str | None
    products: tuple[PriceComparable, ...]


@dataclass(frozen=True, slots=True)
class CompetitorInputs:
    generated_at: datetime
    competitors: tuple[CompetitorRow, ...]
    sources: tuple[SourceHealthRow, ...]


@dataclass(frozen=True, slots=True)
class OpportunityInputs:
    generated_at: datetime
    opportunities: tuple[OpportunityFact, ...]


# --- validation -----------------------------------------------------------------------


def validate_title(title: str) -> list[str]:
    stripped = title.strip()
    if not stripped:
        return ["the report title cannot be empty"]
    if len(stripped) > TITLE_MAX:
        return [f"the report title exceeds {TITLE_MAX} characters"]
    return []


#: The per-kind parameter vocabulary (closed; unknown keys are rejected).
_ALLOWED_PARAMS: dict[str, frozenset[str]] = {
    ReportKind.MARKET_SNAPSHOT.value: frozenset(),
    ReportKind.PRICE_POSITION.value: frozenset({"category_slug"}),
    ReportKind.COMPETITOR_OVERVIEW.value: frozenset(),
    ReportKind.OPPORTUNITY_REVIEW.value: frozenset(),
}


def validate_params(kind: str, params: dict[str, object]) -> list[str]:
    """Unknown or malformed parameters are validation errors, never ignored."""
    problems: list[str] = []
    if kind not in REPORT_KINDS:
        return [f"unknown report kind {kind!r}; allowed: {', '.join(sorted(REPORT_KINDS))}"]
    allowed = _ALLOWED_PARAMS[kind]
    for key in params:
        if key not in allowed:
            problems.append(f"unknown parameter {key!r} for kind {kind!r}")
    slug = params.get("category_slug")
    if isinstance(slug, str) and (not slug.strip() or len(slug.strip()) > CATEGORY_SLUG_MAX):
        problems.append("category_slug must be 1..64 characters")
    if slug is not None and not isinstance(slug, str):
        problems.append("category_slug must be a string")
    return problems


def validate_idempotency_key(key: str | None) -> list[str]:
    if key is None:
        return []
    if not key.strip() or len(key) > IDEMPOTENCY_KEY_MAX:
        return [f"idempotency key must be 1..{IDEMPOTENCY_KEY_MAX} characters"]
    return []


# --- the composers (deterministic; same inputs -> same rows) ---------------------------


def _row(
    *,
    item_id: uuid.UUID,
    label: str,
    observed_at: datetime | None,
    **fields: object,
) -> dict[str, object]:
    """One display row with the entity reference and its observation time."""
    return {
        "item_id": str(item_id),
        "label": label,
        "observed_at": observed_at.isoformat(timespec="seconds") if observed_at else None,
        **fields,
    }


def _citation(
    entity_type: str,
    entity_id: uuid.UUID,
    label: str,
    observed_at: datetime | None,
    url: str | None = None,
) -> dict[str, object]:
    return {
        "entity_type": entity_type,
        "entity_id": str(entity_id),
        "label": label,
        "url": url,
        "observed_at": observed_at.isoformat(timespec="seconds") if observed_at else None,
    }


def compose_market_snapshot(inputs: SnapshotInputs) -> tuple[ReportSection, ...]:
    category_rows = tuple(
        _row(
            item_id=category.id,
            label=category.display_name,
            observed_at=inputs.generated_at,
            slug=category.slug,
            tracked_products=category.product_count,
        )
        for category in inputs.categories
    )
    source_rows = tuple(
        _row(
            item_id=source.id,
            label=source.name,
            observed_at=source.last_sync_ok_at,
            source_type=source.source_type,
            owned_by="customer" if source.is_customer_owned else "competitor",
            status=source.status,
            last_sync_ok_at=(
                source.last_sync_ok_at.isoformat(timespec="seconds")
                if source.last_sync_ok_at
                else "never synced"
            ),
            next_sync_at=(
                source.next_sync_at.isoformat(timespec="seconds")
                if source.next_sync_at
                else "manual only"
            ),
            failure_streak=source.failure_streak,
        )
        for source in inputs.sources
    )
    competitor_rows = tuple(
        _row(
            item_id=competitor.id,
            label=competitor.name,
            observed_at=competitor.updated_at,
            lifecycle=competitor.lifecycle,
            classification=competitor.classification,
            categories=", ".join(competitor.coverage_slugs) or "none assessed",
        )
        for competitor in inputs.competitors
    )
    attention_rows = tuple(
        _row(
            item_id=alert.id,
            label=alert.title,
            observed_at=alert.created_at,
            severity=alert.severity,
            status=alert.status,
        )
        for alert in inputs.open_alerts
    ) + tuple(
        _row(
            item_id=source.id,
            label=f"Source failing: {source.name}",
            observed_at=source.last_sync_ok_at,
            severity="high" if source.failure_streak >= 3 else "medium",
            status=f"{source.failure_streak} consecutive failures",
        )
        for source in inputs.sources
        if source.failure_streak > 0
    )
    return (
        ReportSection(
            title="Catalogue",
            rows=category_rows,
            notes="Tracked products per category as stored."
            if category_rows
            else "No categories defined yet.",
        ),
        ReportSection(
            title="Sources and freshness",
            rows=source_rows,
            notes="Last attempted and last successful sync live on the source record (§13.9)."
            if source_rows
            else "No sources connected yet.",
        ),
        ReportSection(
            title="Competitors",
            rows=competitor_rows,
            notes="Owner-approved monitoring state only."
            if competitor_rows
            else "No competitors registered yet.",
        ),
        ReportSection(
            title="Needs attention",
            rows=attention_rows,
            notes="Open alerts plus sources with a failure streak."
            if attention_rows
            else "Nothing needs attention right now.",
        ),
    )


def _price_stats(comparable: PriceComparable) -> dict[str, object]:
    prices = sorted(comparable.competitor_prices)
    our = comparable.our_price
    stats: dict[str, object] = {
        "currency": comparable.currency,
        "our_price": str(our) if our is not None else None,
        "competitor_min": str(prices[0]) if prices else None,
        "competitor_median": str(median(prices)) if prices else None,
        "competitor_max": str(prices[-1]) if prices else None,
        "sample_count": len(prices),
        "position_vs_median": None,
    }
    if our is not None and prices:
        med = median(prices)
        if our < med:
            stats["position_vs_median"] = "below"
        elif our == med:
            stats["position_vs_median"] = "at"
        else:
            stats["position_vs_median"] = "above"
    return stats


def compose_price_position(inputs: PriceInputs) -> tuple[ReportSection, ...]:
    rows = tuple(
        _row(
            item_id=comparable.product_id,
            label=comparable.product_name,
            observed_at=comparable.last_observed_at,
            category_slug=comparable.category_slug,
            **_price_stats(comparable),
        )
        for comparable in inputs.products
    )
    return (
        ReportSection(
            title="Price position (like-for-like)",
            rows=rows,
            notes=(
                "Competitor min/median/max come from confirmed matches in the same "
                "currency and variant bucket; sample_count is the number of comparable "
                "competitor prices. Missing values mean the data does not exist."
            )
            if rows
            else "No customer products with confirmed matches yet.",
        ),
    )


def compose_competitor_overview(inputs: CompetitorInputs) -> tuple[ReportSection, ...]:
    competitor_rows = tuple(
        _row(
            item_id=competitor.id,
            label=competitor.name,
            observed_at=competitor.updated_at,
            lifecycle=competitor.lifecycle,
            classification=competitor.classification,
            origin=competitor.origin,
            categories=", ".join(competitor.coverage_slugs) or "none assessed",
        )
        for competitor in inputs.competitors
    )
    monitored = tuple(source for source in inputs.sources if not source.is_customer_owned)
    source_rows = tuple(
        _row(
            item_id=source.id,
            label=source.name,
            observed_at=source.last_sync_ok_at,
            status=source.status,
            last_sync_ok_at=(
                source.last_sync_ok_at.isoformat(timespec="seconds")
                if source.last_sync_ok_at
                else "never synced"
            ),
            failure_streak=source.failure_streak,
        )
        for source in monitored
    )
    return (
        ReportSection(
            title="Competitor records",
            rows=competitor_rows,
            notes="Lifecycle per §4.2; coverage is the owner's assessment."
            if competitor_rows
            else "No competitors registered yet.",
        ),
        ReportSection(
            title="Competitor source health",
            rows=source_rows,
            notes="Collection health for competitor-owned sources (§13.9)."
            if source_rows
            else "No competitor sources monitored yet.",
        ),
    )


def compose_opportunity_review(inputs: OpportunityInputs) -> tuple[ReportSection, ...]:
    ordered = sorted(inputs.opportunities, key=lambda fact: (-fact.score, fact.category_slug))
    rows = tuple(
        _row(
            item_id=fact.id,
            label=f"{fact.display_name} ({fact.category_slug})",
            observed_at=fact.updated_at,
            score=str(fact.score),
            confidence=str(fact.confidence),
            status=fact.status,
            score_version=fact.score_version,
        )
        for fact in ordered
    )
    return (
        ReportSection(
            title="Opportunity candidates",
            rows=rows,
            notes=(
                "Score and confidence are separate numbers (FR-062); the full factor "
                "breakdown lives on each candidate's detail view (§13.7)."
            )
            if rows
            else "No opportunity candidates stored yet — the owner runs Refresh first.",
        ),
    )


def compose_report(
    kind: str,
    inputs: SnapshotInputs | PriceInputs | CompetitorInputs | OpportunityInputs,
) -> tuple[tuple[ReportSection, ...], tuple[dict[str, object], ...]]:
    """The single composition entry point (kind dispatch is data, not magic)."""
    sections: tuple[ReportSection, ...]
    citations: list[dict[str, object]] = []
    if kind == ReportKind.MARKET_SNAPSHOT.value and isinstance(inputs, SnapshotInputs):
        sections = compose_market_snapshot(inputs)
        citations.extend(
            _citation("source", source.id, source.name, source.last_sync_ok_at, source.source_url)
            for source in inputs.sources
        )
        citations.extend(
            _citation("alert", alert.id, alert.title, alert.created_at, alert.source_url)
            for alert in inputs.open_alerts
        )
    elif kind == ReportKind.PRICE_POSITION.value and isinstance(inputs, PriceInputs):
        sections = compose_price_position(inputs)
        citations.extend(
            _citation(
                "product",
                item.product_id,
                item.product_name,
                item.last_observed_at,
                item.canonical_url,
            )
            for item in inputs.products
        )
    elif kind == ReportKind.COMPETITOR_OVERVIEW.value and isinstance(inputs, CompetitorInputs):
        sections = compose_competitor_overview(inputs)
        citations.extend(
            _citation(
                "competitor",
                competitor.id,
                competitor.name,
                competitor.updated_at,
                competitor.canonical_url,
            )
            for competitor in inputs.competitors
        )
    elif kind == ReportKind.OPPORTUNITY_REVIEW.value and isinstance(inputs, OpportunityInputs):
        sections = compose_opportunity_review(inputs)
        citations.extend(
            _citation("opportunity", fact.id, fact.display_name, fact.updated_at)
            for fact in inputs.opportunities
        )
    else:  # pragma: no cover - validate_params rejects unknown kinds first
        raise ValueError(f"unknown report kind {kind!r}")
    return sections, tuple(citations)


# --- the deterministic exporters (FR-085: web view + export) ---------------------------


def _md_cell(value: object) -> str:
    text = "" if value is None else str(value)
    return text.replace("|", "\\|").replace("\n", " ").strip()


def render_markdown(snapshot: ReportSnapshot) -> str:
    lines: list[str] = [
        f"# {snapshot.title}",
        "",
        f"- Kind: `{snapshot.kind}`",
        f"- Generated at: {snapshot.generated_at.isoformat(timespec='seconds')}",
        f"- Report version: {snapshot.report_version}",
        f"- Status: {snapshot.status}",
        "",
        f"> **Limitations.** {snapshot.limitations}",
        "",
    ]
    for section in snapshot.sections:
        lines.append(f"## {section.title}")
        lines.append("")
        if not section.rows:
            lines.append("_No data yet._")
            if section.notes:
                lines.append("")
                lines.append(section.notes)
            lines.append("")
            continue
        headers = list(section.rows[0].keys())
        lines.append("| " + " | ".join(_md_cell(header) for header in headers) + " |")
        lines.append("|" + "|".join("---" for _ in headers) + "|")
        for row in section.rows:
            lines.append("| " + " | ".join(_md_cell(row.get(header)) for header in headers) + " |")
        if section.notes:
            lines.append("")
            lines.append(section.notes)
        lines.append("")
    lines.append("## Evidence references")
    lines.append("")
    if snapshot.citations:
        for citation in snapshot.citations:
            observed = citation.get("observed_at")
            suffix = f" (observed {observed})" if observed else ""
            url = citation.get("url")
            source_link = f" — source: {url}" if isinstance(url, str) and url else ""
            lines.append(
                f"- [{citation.get('entity_type')}] {citation.get('label')} "
                f"— id {citation.get('entity_id')}{suffix}{source_link}"
            )
    else:
        lines.append("_No entity-level references for this report kind._")
    lines.append("")
    return "\n".join(lines)


_CSV_COLUMNS = ("section", "item_id", "item_label", "field", "value", "observed_at")


def render_csv(snapshot: ReportSnapshot) -> str:
    """Lossless long-format export: one CSV row per (item, field) pair."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(_CSV_COLUMNS)
    for section in snapshot.sections:
        for row in section.rows:
            item_id = str(row.get("item_id", ""))
            label = str(row.get("label", ""))
            observed = row.get("observed_at")
            observed_text = "" if observed is None else str(observed)
            for field_name, value in row.items():
                writer.writerow(
                    [
                        section.title,
                        item_id,
                        label,
                        field_name,
                        "" if value is None else str(value),
                        observed_text,
                    ]
                )
    return buffer.getvalue()


def export_filename(snapshot: ReportSnapshot, fmt: str) -> str:
    extension = "md" if fmt == "markdown" else "csv"
    return f"report-{snapshot.kind}-{str(snapshot.id)[:8]}.{extension}"
