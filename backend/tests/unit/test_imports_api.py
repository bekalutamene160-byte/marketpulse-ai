"""Unit tests for the CSV import API contracts (Phase 4, FR-013).

Same shape as the catalogue API tests: real FastAPI routing, real tenant-context
resolution and role enforcement, in-memory doubles behind the dependency
overrides. The four-phase flow (upload → preview → commit → history) is driven
over HTTP exactly as the UI will drive it.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from fastapi.testclient import TestClient

from marketpulse.api.deps import (
    get_catalogue_service,
    get_import_service,
    get_membership_repository,
)
from marketpulse.application.services.audit import AuditService
from marketpulse.application.services.catalogue import CatalogueService
from marketpulse.application.services.fixtures import FixtureImportService
from marketpulse.application.services.imports import ImportService
from marketpulse.config import Settings
from marketpulse.core.tenancy import TenantContext
from marketpulse.main import create_app
from tests.fakes import (
    FakeCategoryRepository,
    FakeClock,
    FakeCollectionRunRepository,
    FakeEvidenceRepository,
    FakeEvidenceStorage,
    FakeMembershipRepositoryWithUsers,
    FakeProductRepository,
    FakeSourceRepository,
    RecordingAuditWriter,
    make_membership,
)
from tests.fixtures_config import LAPTOP_CONFIG

NOW = datetime(2026, 11, 22, 12, 0, 0, tzinfo=UTC)
OWNER_ID = uuid.uuid4()
VIEWER_ID = uuid.uuid4()
ORG = uuid.uuid4()

MAPPING = {
    "display_name": "Product Name",
    "brand": "Brand",
    "external_id": "SKU",
    "price": "Price",
    "currency": "Currency",
    "availability": "Availability",
    "attributes.ram_gb": "RAM (GB)",
    "attributes.storage_gb": "Storage (GB)",
}

LAPTOP_CSV = (
    "Product Name,Brand,SKU,Price,Currency,Availability,RAM (GB),Storage (GB)\n"
    "NexaBook Pro 15,Nexa,NB-PRO-15,1299.99,USD,in_stock,16,512\n"
    "Aero Slim 14,Aero,AERO-14,899.50,EUR,out_of_stock,8,256\n"
)


class _FixedResolver:
    def __init__(self, ctx: TenantContext) -> None:
        self._ctx = ctx

    def resolve(self, headers: object) -> TenantContext | None:
        return self._ctx


def _app(role: str, *, max_upload_mb: int = 5) -> tuple[TestClient, dict]:
    ctx = TenantContext(organization_id=ORG, user_id=OWNER_ID if role == "owner" else VIEWER_ID)
    memberships = FakeMembershipRepositoryWithUsers()
    memberships.add(make_membership(organization_id=ORG, user_id=OWNER_ID, role="owner"))
    memberships.add(make_membership(organization_id=ORG, user_id=VIEWER_ID, role="viewer"))
    categories = FakeCategoryRepository()
    sources = FakeSourceRepository()
    products = FakeProductRepository()
    clock = FakeClock(NOW)
    storage = FakeEvidenceStorage()
    settings = Settings(
        _env_file=None,
        environment="test",
        log_level="WARNING",
        database_url=None,
        redis_url=None,
        import_max_upload_mb=max_upload_mb,
    )
    app = create_app(settings, tenant_resolver=_FixedResolver(ctx), evidence_storage=storage)
    catalogue = CatalogueService(
        categories=categories,
        sources=sources,
        products=products,
        audit=AuditService(RecordingAuditWriter()),
        clock=clock,
    )
    imports = ImportService(
        evidence=FakeEvidenceRepository(),
        runs=FakeCollectionRunRepository(),
        storage=storage,
        fixtures=FixtureImportService(categories=categories, sources=sources, products=products),
        sources=sources,
        categories=categories,
        audit=AuditService(RecordingAuditWriter()),
        clock=clock,
        max_upload_bytes=settings.max_upload_bytes,
        max_rows=settings.import_max_rows,
    )
    app.dependency_overrides[get_catalogue_service] = lambda: catalogue
    app.dependency_overrides[get_import_service] = lambda: imports
    # The role guard (WriteRoleDep) reads memberships through this dependency:
    # override it too, or the role check would hit the unconfigured database.
    app.dependency_overrides[get_membership_repository] = lambda: memberships
    return TestClient(app), {"storage": storage, "catalogue": catalogue}


def _seed_category(client: TestClient) -> None:
    body = {
        "slug": LAPTOP_CONFIG["slug"],
        "display_name": LAPTOP_CONFIG["display_name"],
        "attributes_schema": LAPTOP_CONFIG["attributes_schema"],
        "required": LAPTOP_CONFIG["required"],
    }
    assert client.post("/api/v1/categories", json=body).status_code == 201


def _seed_source(client: TestClient) -> str:
    r = client.post("/api/v1/sources", json={"name": "Feed CSV", "source_type": "csv"})
    assert r.status_code == 201
    return r.json()["id"]


def _upload(client: TestClient, source_id: str, *, filename: str = "feed.csv") -> dict:
    r = client.post(
        f"/api/v1/sources/{source_id}/import/upload",
        params={"filename": filename},
        content=LAPTOP_CSV.encode(),
        headers={"Content-Type": "application/octet-stream"},
    )
    return {"status": r.status_code, "body": r.json()}


def test_the_full_upload_preview_commit_flow_over_http() -> None:
    client, _ = _app("owner")
    _seed_category(client)
    source_id = _seed_source(client)

    uploaded = _upload(client, source_id)
    assert uploaded["status"] == 201
    assert uploaded["body"]["row_count"] == 2
    assert uploaded["body"]["columns"][0] == "Product Name"
    evidence_id = uploaded["body"]["evidence_id"]

    preview = client.post(
        f"/api/v1/sources/{source_id}/import/preview",
        json={"evidence_id": evidence_id, "category_slug": "laptops", "mapping": MAPPING},
    )
    assert preview.status_code == 200
    assert preview.json()["accepted"] == 2

    commit = client.post(
        f"/api/v1/sources/{source_id}/import/commit",
        json={"evidence_id": evidence_id, "category_slug": "laptops", "mapping": MAPPING},
    )
    assert commit.status_code == 200
    assert commit.json()["status"] == "committed"
    assert commit.json()["accepted"] == 2
    run_id = commit.json()["run_id"]

    # Re-committing the same upload + mapping is IDEMPOTENT (blueprint 8.4).
    again = client.post(
        f"/api/v1/sources/{source_id}/import/commit",
        json={"evidence_id": evidence_id, "category_slug": "laptops", "mapping": MAPPING},
    )
    assert again.status_code == 200
    assert again.json()["status"] == "duplicate"
    assert again.json()["run_id"] == run_id

    history = client.get("/api/v1/imports")
    assert history.status_code == 200
    assert [run["id"] for run in history.json()] == [run_id]

    detail = client.get(f"/api/v1/imports/{run_id}")
    assert detail.status_code == 200
    body = detail.json()
    assert body["run"]["status"] == "completed"
    assert len(body["items"]) == 2
    assert all(item["status"] == "accepted" for item in body["items"])

    rejected_only = client.get(f"/api/v1/imports/{run_id}", params={"item_status": "rejected"})
    assert rejected_only.status_code == 200
    assert rejected_only.json()["items"] == []


def test_viewer_role_cannot_upload_preview_or_commit() -> None:
    client, _ = _app("viewer")
    # The role guard runs BEFORE any existence/shape check, so random ids are fine:
    # a viewer gets 403 even though the source does not exist.
    upload = client.post(
        f"/api/v1/sources/{uuid.uuid4()}/import/upload",
        params={"filename": "feed.csv"},
        content=b"name,price\nA,1.00\n",
        headers={"Content-Type": "application/octet-stream"},
    )
    assert upload.status_code == 403  # server-enforced roles (FR-003), not hidden UI
    evidence_id = uuid.uuid4()
    for path in ("preview", "commit"):
        r = client.post(
            f"/api/v1/sources/{uuid.uuid4()}/import/{path}",
            json={"evidence_id": str(evidence_id), "category_slug": "laptops", "mapping": MAPPING},
        )
        assert r.status_code == 403


def test_upload_rejects_non_csv_names_and_oversize_files() -> None:
    client, _ = _app("owner")
    source_id = _seed_source(client)
    r = client.post(
        f"/api/v1/sources/{source_id}/import/upload",
        params={"filename": "prices.xlsx"},
        content=b"PK\x03\x04",
        headers={"Content-Type": "application/octet-stream"},
    )
    assert r.status_code == 422
    assert "csv" in r.json()["error"]["message"].lower()

    big_client, _ = _app("owner", max_upload_mb=1)
    big_source = _seed_source(big_client)
    r = big_client.post(
        f"/api/v1/sources/{big_source}/import/upload",
        params={"filename": "big.csv"},
        content=b"x" * (1024 * 1024 + 1),
        headers={"Content-Type": "application/octet-stream"},
    )
    assert r.status_code == 413  # blueprint 8.4: size limit enforced at the boundary


def test_bad_mapping_is_a_422_with_all_problems() -> None:
    client, _ = _app("owner")
    _seed_category(client)
    source_id = _seed_source(client)
    upload = _upload(client, source_id)
    evidence_id = upload["body"]["evidence_id"]
    bad = {**MAPPING, "attributes.gpu": "RAM (GB)", "brand": "No Such Column"}
    del bad["display_name"]
    r = client.post(
        f"/api/v1/sources/{source_id}/import/preview",
        json={"evidence_id": evidence_id, "category_slug": "laptops", "mapping": bad},
    )
    assert r.status_code == 422
    message = r.json()["error"]["message"]
    assert "gpu" in message and "No Such Column" in message and "display_name" in message


def test_unknown_source_and_run_are_404() -> None:
    client, _ = _app("owner")
    missing = uuid.uuid4()
    r = client.post(
        f"/api/v1/sources/{missing}/import/upload",
        params={"filename": "feed.csv"},
        content=LAPTOP_CSV.encode(),
    )
    assert r.status_code == 404
    r = client.get(f"/api/v1/imports/{missing}")
    assert r.status_code == 404
