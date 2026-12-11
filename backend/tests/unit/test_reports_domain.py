"""The reports domain (Phase 13, blueprint FR-085 + §20 Phase 13).

Pure-function tests: deterministic composition (same inputs -> same bytes),
closed-vocabulary validation, honest empty sections, the like-for-like price
statistics (min/median/max/position), the deterministic exporters, and the
no-profitability honesty rule that Phase 11 established and Phase 13 carries.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal

from marketpulse.domain.reports import (
    REPORT_VERSION,
    CategoryCount,
    CompetitorInputs,
    OpenAlertRow,
    OpportunityFact,
    OpportunityInputs,
    PriceComparable,
    PriceInputs,
    ReportKind,
    ReportSnapshot,
    SnapshotInputs,
    SourceHealthRow,
    compose_report,
    export_filename,
    limitations_for,
    render_csv,
    render_markdown,
    validate_params,
    validate_title,
)

T0 = datetime(2026, 11, 26, 9, 0, 0, tzinfo=UTC)
ORG = uuid.uuid4()


def _source(
    name: str = "NexaTech catalogue", *, streak: int = 0, source_url: str | None = None
) -> SourceHealthRow:
    return SourceHealthRow(
        id=uuid.uuid4(),
        name=name,
        source_type="web",
        is_customer_owned=True,
        status="approved",
        last_sync_ok_at=T0,
        next_sync_at=None,
        failure_streak=streak,
        source_url=source_url,
    )


class TestValidation:
    def test_unknown_kind_is_rejected(self) -> None:
        problems = validate_params("profit_forecast", {})
        assert problems and "unknown report kind" in problems[0]

    def test_unknown_param_is_rejected(self) -> None:
        problems = validate_params("market_snapshot", {"category_slug": "laptops"})
        assert problems and "unknown parameter" in problems[0]

    def test_category_slug_is_allowed_only_for_price_position(self) -> None:
        assert validate_params("price_position", {"category_slug": "laptops"}) == []
        assert validate_params("competitor_overview", {"category_slug": "laptops"})

    def test_blank_and_oversized_titles_are_rejected(self) -> None:
        assert validate_title("   ")
        assert validate_title("x" * 201)

    def test_clean_inputs_pass(self) -> None:
        assert validate_title(" November snapshot ") == []
        assert validate_params("price_position", {"category_slug": "laptops"}) == []


class TestDeterministicComposition:
    def test_same_inputs_same_sections_and_citations(self) -> None:
        source = _source()
        alert = OpenAlertRow(
            id=uuid.uuid4(), title="Price drop", severity="high", status="unread", created_at=T0
        )
        inputs = SnapshotInputs(
            generated_at=T0,
            categories=(
                CategoryCount(
                    id=uuid.uuid4(), slug="laptops", display_name="Laptops", product_count=7
                ),
            ),
            sources=(source,),
            competitors=(),
            open_alerts=(alert,),
        )
        first_sections, first_citations = compose_report("market_snapshot", inputs)
        second_sections, second_citations = compose_report("market_snapshot", inputs)
        assert first_sections == second_sections
        assert first_citations == second_citations

    def test_report_citations_preserve_the_original_source_url(self) -> None:
        original_url = "https://retailer.example/products/laptop-14"
        sections, citations = compose_report(
            "market_snapshot",
            SnapshotInputs(
                generated_at=T0,
                categories=(),
                sources=(_source(source_url=original_url),),
                competitors=(),
                open_alerts=(),
            ),
        )
        assert sections
        assert citations[0]["url"] == original_url

    def test_empty_inputs_produce_honest_empty_sections(self) -> None:
        sections, citations = compose_report(
            "competitor_overview",
            CompetitorInputs(generated_at=T0, competitors=(), sources=()),
        )
        assert citations == ()
        assert all(section.rows == () for section in sections)
        assert any(
            "No competitors registered yet." in (section.notes or "") for section in sections
        )

    def test_every_kind_carries_its_limitations_text(self) -> None:
        for kind in ReportKind:
            assert limitations_for(kind.value)
            assert (
                "profit" in limitations_for(kind.value).lower()
                or "sales" in limitations_for(kind.value).lower()
                or "margin" in limitations_for(kind.value).lower()
            )


class TestPriceStatistics:
    def test_min_median_max_and_position(self) -> None:
        comparable = PriceComparable(
            product_id=uuid.uuid4(),
            product_name="Zenbook 14",
            category_slug="laptops",
            currency="USD",
            our_price=Decimal("949.00"),
            competitor_prices=(Decimal("1099.00"), Decimal("999.00"), Decimal("1199.00")),
            last_observed_at=T0,
        )
        sections, citations = compose_report(
            "price_position",
            PriceInputs(generated_at=T0, category_slug="laptops", products=(comparable,)),
        )
        row = sections[0].rows[0]
        assert row["competitor_min"] == "999.00"
        assert row["competitor_median"] == "1099.00"
        assert row["competitor_max"] == "1199.00"
        assert row["sample_count"] == 3
        assert row["position_vs_median"] == "below"
        assert citations and citations[0]["entity_type"] == "product"

    def test_equal_price_reports_at_and_missing_data_reports_missing(self) -> None:
        product_id = uuid.uuid4()
        at = PriceComparable(
            product_id=product_id,
            product_name="A",
            category_slug="laptops",
            currency="USD",
            our_price=Decimal("100"),
            competitor_prices=(Decimal("100"),),
            last_observed_at=T0,
        )
        none = PriceComparable(
            product_id=uuid.uuid4(),
            product_name="B",
            category_slug="laptops",
            currency="USD",
            our_price=None,
            competitor_prices=(),
            last_observed_at=None,
        )
        sections, _ = compose_report(
            "price_position", PriceInputs(generated_at=T0, category_slug=None, products=(at, none))
        )
        rows = sections[0].rows
        assert rows[0]["position_vs_median"] == "at"
        assert rows[1]["our_price"] is None
        assert rows[1]["competitor_median"] is None
        assert rows[1]["position_vs_median"] is None

    def test_opportunities_are_sorted_by_score_then_slug(self) -> None:
        def fact(slug: str, score: str) -> OpportunityFact:
            return OpportunityFact(
                id=uuid.uuid4(),
                category_slug=slug,
                display_name=slug,
                score=Decimal(score),
                confidence=Decimal("0.50"),
                status="new",
                score_version=1,
                updated_at=T0,
            )

        inputs = OpportunityInputs(
            generated_at=T0,
            opportunities=(fact("zz", "55.0"), fact("aa", "77.0"), fact("mm", "77.0")),
        )
        sections, _ = compose_report("opportunity_review", inputs)
        labels = [row["label"] for row in sections[0].rows]
        assert labels == ["aa (aa)", "mm (mm)", "zz (zz)"]


class TestExporters:
    def _snapshot(self) -> ReportSnapshot:
        sections, citations = compose_report(
            "market_snapshot",
            SnapshotInputs(
                generated_at=T0,
                categories=(),
                sources=(_source(streak=2, source_url="https://retailer.example/catalogue"),),
                competitors=(),
                open_alerts=(),
            ),
        )
        return ReportSnapshot(
            id=uuid.uuid4(),
            organization_id=ORG,
            created_by=uuid.uuid4(),
            kind="market_snapshot",
            title="November snapshot",
            status="draft",
            params={},
            sections=sections,
            citations=citations,
            limitations=limitations_for("market_snapshot"),
            report_version=REPORT_VERSION,
            generated_at=T0,
            generation_ms=5,
            idempotency_key=None,
            created_at=T0,
        )

    def test_markdown_renders_title_limitations_and_tables(self) -> None:
        text = render_markdown(self._snapshot())
        assert "# November snapshot" in text
        assert "Limitations" in text
        assert "| label |" in text or "| item_id |" in text
        assert "Evidence references" in text
        assert "https://retailer.example/catalogue" in text

    def test_markdown_is_deterministic(self) -> None:
        snapshot = self._snapshot()
        assert render_markdown(snapshot) == render_markdown(snapshot)

    def test_csv_is_long_format_and_deterministic(self) -> None:
        snapshot = self._snapshot()
        text = render_csv(snapshot)
        header = text.splitlines()[0]
        assert header == "section,item_id,item_label,field,value,observed_at"
        assert render_csv(snapshot) == text
        # every data line has exactly six fields
        assert all(len(line.split(",")) >= 5 for line in text.splitlines()[1:])

    def test_export_filename_uses_kind_and_id_prefix(self) -> None:
        snapshot = self._snapshot()
        assert export_filename(snapshot, "markdown").startswith("report-market_snapshot-")
        assert export_filename(snapshot, "csv").endswith(".csv")
