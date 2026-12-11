"""Unit tests for the CSV import slice (Phase 4, FR-013 + blueprint 8.4 exit gate).

Covers the four exit-gate promises with in-memory doubles:
1. a real CSV upload changes the catalogue (upload → preview → commit);
2. re-uploading the same file + mapping is IDEMPOTENT (no duplicate observations);
3. rejected rows are inspectable (persisted per-row outcomes with reasons);
4. prior observations remain (append-only history across imports).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

import pytest

from marketpulse.application.services.audit import AuditService
from marketpulse.application.services.catalogue import CatalogueService
from marketpulse.application.services.fixtures import FixtureImportService
from marketpulse.application.services.imports import ImportService
from marketpulse.core.errors import AppError
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.csv_import import ColumnMapping
from marketpulse.infrastructure.connectors.csv_connector import CsvConnector
from tests.fakes import (
    FakeCategoryRepository,
    FakeClock,
    FakeCollectionRunRepository,
    FakeEvidenceRepository,
    FakeEvidenceStorage,
    FakeProductRepository,
    FakeSourceRepository,
    RecordingAuditWriter,
)
from tests.fixtures_config import LAPTOP_CONFIG

ORG = uuid.uuid4()
CTX = TenantContext(organization_id=ORG, user_id=uuid.uuid4())
OTHER_CTX = TenantContext(organization_id=uuid.uuid4(), user_id=uuid.uuid4())
NOW = datetime(2026, 11, 22, 12, 0, 0, tzinfo=UTC)

LAPTOP_CSV = (
    "Product Name,Brand,Model,SKU,Price,Currency,Availability,"
    "RAM (GB),Storage (GB),Screen (in),CPU\n"
    "NexaBook Pro 15,Nexa,NexaBook Pro 15,NB-PRO-15,1299.99,USD,in_stock,16,512,15.6,intel\n"
    "Aero Slim 14,Aero,Aero Slim 14,AERO-14,899.50,EUR,out_of_stock,8,256,14,amd\n"
)
MAPPING = {
    "display_name": "Product Name",
    "brand": "Brand",
    "canonical_model": "Model",
    "external_id": "SKU",
    "price": "Price",
    "currency": "Currency",
    "availability": "Availability",
    "attributes.ram_gb": "RAM (GB)",
    "attributes.storage_gb": "Storage (GB)",
    "attributes.screen_inches": "Screen (in)",
    "attributes.processor_family": "CPU",
}


def _connector() -> CsvConnector:
    return CsvConnector(ColumnMapping(fields=dict(MAPPING)))


@dataclass
class Harness:
    imports: ImportService
    catalogue: CatalogueService
    products: FakeProductRepository
    storage: FakeEvidenceStorage
    runs: FakeCollectionRunRepository
    audit: RecordingAuditWriter
    clock: FakeClock

    def create_category_and_source(self) -> uuid.UUID:
        self.catalogue.create_category(
            ctx=CTX,
            slug=LAPTOP_CONFIG["slug"],
            display_name=LAPTOP_CONFIG["display_name"],
            attributes_schema=LAPTOP_CONFIG["attributes_schema"],
            required=LAPTOP_CONFIG["required"],
        )
        source = self.catalogue.create_source(ctx=CTX, name="Feed CSV", source_type="csv")
        return source.id


def _harness(*, max_upload_bytes: int = 1024 * 1024, max_rows: int = 100) -> Harness:
    categories = FakeCategoryRepository()
    sources = FakeSourceRepository()
    products = FakeProductRepository()
    clock = FakeClock(NOW)  # ONE shared clock so tests can advance time deterministically
    catalogue = CatalogueService(
        categories=categories,
        sources=sources,
        products=products,
        audit=AuditService(RecordingAuditWriter()),
        clock=clock,
    )
    import_audit = RecordingAuditWriter()
    storage = FakeEvidenceStorage()
    runs = FakeCollectionRunRepository()
    service = ImportService(
        evidence=FakeEvidenceRepository(),
        runs=runs,
        storage=storage,
        fixtures=FixtureImportService(categories=categories, sources=sources, products=products),
        sources=sources,
        categories=categories,
        audit=AuditService(import_audit),
        clock=clock,
        max_upload_bytes=max_upload_bytes,
        max_rows=max_rows,
    )
    return Harness(service, catalogue, products, storage, runs, import_audit, clock)


def test_upload_reports_shape_and_stores_checksummed_evidence() -> None:
    h = _harness()
    source_id = h.create_category_and_source()
    report = h.imports.upload(
        CTX,
        source_id=source_id,
        filename="feed.csv",
        content_type="text/csv",
        data=LAPTOP_CSV.encode(),
    )
    assert report.columns[0] == "Product Name"
    assert report.row_count == 2
    assert report.sample_rows[0]["Product Name"] == "NexaBook Pro 15"
    assert report.checksum_sha256  # the checksum exists and is full SHA-256 hex
    assert len(report.checksum_sha256) == 64


def test_upload_enforces_name_type_size_and_source_rules() -> None:
    h = _harness(max_upload_bytes=16)
    source_id = h.create_category_and_source()
    with pytest.raises(AppError) as name_err:  # no path tricks, no non-csv names
        h.imports.upload(
            CTX,
            source_id=source_id,
            filename="../weird/XLSX",
            content_type=None,
            data=LAPTOP_CSV.encode(),
        )
    assert name_err.value.status_code == 422
    with pytest.raises(AppError) as size_err:  # blueprint 8.4: size limits enforced
        h.imports.upload(
            CTX,
            source_id=source_id,
            filename="big.csv",
            content_type=None,
            data=b"x" * 17,
        )
    assert size_err.value.status_code == 413
    with pytest.raises(AppError) as source_err:  # tenant-scoped sources only
        h.imports.upload(
            CTX,
            source_id=uuid.uuid4(),
            filename="feed.csv",
            content_type=None,
            data=LAPTOP_CSV.encode(),
        )
    assert source_err.value.status_code == 404
    with pytest.raises(AppError) as magic_err:  # xlsx/zip bytes are refused outright
        h.imports.upload(
            CTX,
            source_id=source_id,
            filename="workbook.csv",
            content_type=None,
            data=b"PK\x03\x04",
        )
    assert magic_err.value.status_code == 422


def test_preview_validates_every_row_and_persists_nothing() -> None:
    h = _harness()
    source_id = h.create_category_and_source()
    upload = h.imports.upload(
        CTX,
        source_id=source_id,
        filename="feed.csv",
        content_type=None,
        data=LAPTOP_CSV.encode(),
    )
    preview = h.imports.preview(
        CTX,
        source_id=source_id,
        evidence_id=upload.evidence_id,
        category_slug="laptops",
        mapping=ColumnMapping(fields=dict(MAPPING)),
        connector=_connector(),
    )
    assert preview.accepted == 2
    assert preview.total_rows == 2
    assert preview.samples[0].price == "1299.99"  # canonical money text (7.7)
    assert preview.samples[1].external_id == "AERO-14"
    assert preview.samples[0].currency == "USD"
    assert h.products.count_for_organization(ORG) == 0  # NOTHING persisted
    assert h.runs.list_for_organization(ORG) == []


def test_preview_rejects_bad_rows_and_bad_mappings_with_reasons() -> None:
    h = _harness()
    source_id = h.create_category_and_source()
    upload = h.imports.upload(
        CTX,
        source_id=source_id,
        filename="feed.csv",
        content_type=None,
        data=LAPTOP_CSV.encode(),
    )
    bad_mapping = {k: v for k, v in MAPPING.items() if k != "brand"}
    with pytest.raises(AppError) as map_err:
        h.imports.preview(
            CTX,
            source_id=source_id,
            evidence_id=upload.evidence_id,
            category_slug="laptops",
            mapping=ColumnMapping(fields=bad_mapping),
            connector=_connector(),
        )
    assert map_err.value.status_code == 422
    assert "brand" in map_err.value.message

    messy = LAPTOP_CSV.replace(",in_stock,", ",vanished,", 1)  # closed vocabulary
    messy = messy.replace("Aero Slim 14,Aero,", "Aero Slim 14,,", 1)  # brand missing
    upload2 = h.imports.upload(
        CTX, source_id=source_id, filename="messy.csv", content_type=None, data=messy.encode()
    )
    preview = h.imports.preview(
        CTX,
        source_id=source_id,
        evidence_id=upload2.evidence_id,
        category_slug="laptops",
        mapping=ColumnMapping(fields=dict(MAPPING)),
        connector=_connector(),
    )
    reasons = {r.row_index: r.reason for r in preview.rejected}
    assert preview.accepted == 0
    assert len(reasons) == 2
    assert "brand is required" in reasons[1]
    assert "availability" in reasons[0]


def test_commit_updates_the_catalogue_and_records_the_batch() -> None:
    h = _harness()
    source_id = h.create_category_and_source()
    upload = h.imports.upload(
        CTX,
        source_id=source_id,
        filename="feed.csv",
        content_type=None,
        data=LAPTOP_CSV.encode(),
    )
    result = h.imports.commit(
        CTX,
        source_id=source_id,
        evidence_id=upload.evidence_id,
        category_slug="laptops",
        mapping=ColumnMapping(fields=dict(MAPPING)),
        connector=_connector(),
    )
    assert result.status == "committed"
    assert result.accepted == 2
    assert h.products.count_for_organization(ORG) == 2  # a real CSV changed the catalogue
    run = h.runs.get(result.run_id, ORG)
    assert run is not None and run.status == "completed"
    assert run.records_accepted == 2 and run.records_rejected == 0
    assert run.error_classification is None
    items = h.runs.list_items(run.id, ORG)
    assert [i.status for i in items] == ["accepted", "accepted"]
    assert all(i.product_id is not None for i in items)
    assert [i.external_id for i in items] == ["NB-PRO-15", "AERO-14"]
    actions = [e["action"] for e in h.audit.events]
    assert "evidence.uploaded" in actions and "import.completed" in actions


def test_commit_is_idempotent_for_the_same_file_and_mapping() -> None:
    h = _harness()
    source_id = h.create_category_and_source()
    upload = h.imports.upload(
        CTX,
        source_id=source_id,
        filename="feed.csv",
        content_type=None,
        data=LAPTOP_CSV.encode(),
    )
    first = h.imports.commit(
        CTX,
        source_id=source_id,
        evidence_id=upload.evidence_id,
        category_slug="laptops",
        mapping=ColumnMapping(fields=dict(MAPPING)),
        connector=_connector(),
    )
    second = h.imports.commit(
        CTX,
        source_id=source_id,
        evidence_id=upload.evidence_id,
        category_slug="laptops",
        mapping=ColumnMapping(fields=dict(MAPPING)),
        connector=_connector(),
    )
    assert second.status == "duplicate"
    assert second.run_id == first.run_id
    assert h.products.count_for_organization(ORG) == 2  # no duplicate products...
    assert len(h.products.all_observations) == 2  # ...and no duplicate observations


def test_force_reimport_appends_observations_and_keeps_history() -> None:
    h = _harness()
    source_id = h.create_category_and_source()
    upload = h.imports.upload(
        CTX,
        source_id=source_id,
        filename="feed.csv",
        content_type=None,
        data=LAPTOP_CSV.encode(),
    )
    first = h.imports.commit(
        CTX,
        source_id=source_id,
        evidence_id=upload.evidence_id,
        category_slug="laptops",
        mapping=ColumnMapping(fields=dict(MAPPING)),
        connector=_connector(),
    )
    second = h.imports.commit(
        CTX,
        source_id=source_id,
        evidence_id=upload.evidence_id,
        category_slug="laptops",
        mapping=ColumnMapping(fields=dict(MAPPING)),
        connector=_connector(),
        force_reimport=True,
    )
    assert second.status == "committed" and second.run_id != first.run_id
    assert len(h.products.all_observations) == 4  # 2 products x 2 imports, append-only
    product_id = first.product_ids[0]
    history = h.catalogue.list_history(CTX, product_id)
    assert len(history) == 2  # prior observations remain (exit gate)
    assert history[0].price == "1299.99" and history[1].price == "1299.99"


def test_a_changed_file_creates_a_new_batch_and_new_observations() -> None:
    h = _harness()
    source_id = h.create_category_and_source()
    upload = h.imports.upload(
        CTX,
        source_id=source_id,
        filename="feed.csv",
        content_type=None,
        data=LAPTOP_CSV.encode(),
    )
    first = h.imports.commit(
        CTX,
        source_id=source_id,
        evidence_id=upload.evidence_id,
        category_slug="laptops",
        mapping=ColumnMapping(fields=dict(MAPPING)),
        connector=_connector(),
    )
    changed = LAPTOP_CSV.replace("1299.99", "1249.00")  # a price moved
    h.clock._fixed = datetime(2026, 11, 22, 13, 0, 0, tzinfo=UTC)  # noqa: SLF001 - test clock
    upload2 = h.imports.upload(
        CTX, source_id=source_id, filename="feed.csv", content_type=None, data=changed.encode()
    )
    second = h.imports.commit(
        CTX,
        source_id=source_id,
        evidence_id=upload2.evidence_id,
        category_slug="laptops",
        mapping=ColumnMapping(fields=dict(MAPPING)),
        connector=_connector(),
    )
    assert second.status == "committed" and second.run_id != first.run_id
    assert len(h.products.all_observations) == 4  # new observations for the new file
    history = h.catalogue.list_history(CTX, first.product_ids[0])
    assert [o.price for o in history] == ["1249.00", "1299.99"]  # newest first, old kept


def test_rejected_rows_are_persisted_and_inspectable() -> None:
    h = _harness()
    source_id = h.create_category_and_source()
    messy = LAPTOP_CSV.replace(",in_stock,", ",vanished,", 1)
    upload = h.imports.upload(
        CTX, source_id=source_id, filename="messy.csv", content_type=None, data=messy.encode()
    )
    result = h.imports.commit(
        CTX,
        source_id=source_id,
        evidence_id=upload.evidence_id,
        category_slug="laptops",
        mapping=ColumnMapping(fields=dict(MAPPING)),
        connector=_connector(),
    )
    assert result.status == "committed"
    assert result.accepted == 1 and len(result.rejected) == 1
    run = h.runs.get(result.run_id, ORG)
    assert run is not None and run.records_rejected == 1
    assert run.error_classification == "row_validation"
    rejected = h.runs.list_items(run.id, ORG, status="rejected")
    assert len(rejected) == 1
    assert rejected[0].row_index == 0
    assert "availability" in (rejected[0].error_reason or "")


def test_run_reads_are_tenant_scoped() -> None:
    h = _harness()
    source_id = h.create_category_and_source()
    upload = h.imports.upload(
        CTX,
        source_id=source_id,
        filename="feed.csv",
        content_type=None,
        data=LAPTOP_CSV.encode(),
    )
    result = h.imports.commit(
        CTX,
        source_id=source_id,
        evidence_id=upload.evidence_id,
        category_slug="laptops",
        mapping=ColumnMapping(fields=dict(MAPPING)),
        connector=_connector(),
    )
    with pytest.raises(AppError) as err:
        h.imports.get_run(OTHER_CTX, result.run_id)
    assert err.value.status_code == 404  # another tenant cannot even see the batch
    assert h.imports.list_runs(OTHER_CTX) == []
