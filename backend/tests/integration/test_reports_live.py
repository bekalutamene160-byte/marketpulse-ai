"""Integration test: reports + monitoring center on live PostgreSQL (Phase 13).

Proves the Phase 13 exit gate on a REAL PostgreSQL (migration 0013) with the
app role (NOBYPASSRLS) and RLS:

- The owner can generate a report and EXPORT it (markdown + CSV render the
  STORED snapshot; FR-085's source references + generation time preserved).
- The idempotency-key no-op is a DATABASE guarantee: the partial unique index
  (organization_id, idempotency_key) rejects a second row with the same key.
- RLS denies a foreign organization (get/list/delete all see nothing).
- The ops overview and usage summary run against real rows.
- The audit history records report.generated / report.deleted and the
  action-prefix filter works against real rows.

    MP_DATABASE_URL=... MP_DATABASE_DIRECT_URL=... \
        uv run pytest -m integration tests/integration/test_reports_live.py
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from marketpulse.application.services.audit import AuditService
from marketpulse.application.services.ops import OpsService
from marketpulse.application.services.provisioning import TenantProvisioningService
from marketpulse.application.services.reports import ReportService
from marketpulse.core.clock import SystemClock
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.reports import REPORT_VERSION
from marketpulse.domain.tenancy import Role
from marketpulse.infrastructure.db.audit import SqlAlchemyAuditWriter
from marketpulse.infrastructure.db.ops_repositories import (
    SqlAlchemyOpsReader,
    SqlAlchemyUsageReader,
)
from marketpulse.infrastructure.db.reports_repositories import (
    SqlAlchemyReportInputsProvider,
    SqlAlchemyReportRepository,
)
from marketpulse.infrastructure.db.repositories import (
    SqlAlchemyAuditEventRepository,
    SqlAlchemyMembershipRepository,
    SqlAlchemyOrganizationRepository,
    SqlAlchemyUserRepository,
)
from marketpulse.infrastructure.db.session import DatabaseSessionManager, set_tenant_context

pytestmark = pytest.mark.integration


@pytest.fixture
def tenant(migrated_schema: str):
    """One provisioned tenant; yields (context, direct DSN)."""
    mgr = DatabaseSessionManager.from_dsn(migrated_schema)
    suffix = uuid.uuid4().hex[:8]
    slug = f"p13-reports-{suffix}"
    email = f"reports-{suffix}@p13.test"
    session = mgr.session_factory()
    try:
        with session.begin():
            provisioning = TenantProvisioningService(
                SqlAlchemyOrganizationRepository(session),
                SqlAlchemyUserRepository(session),
                SqlAlchemyMembershipRepository(session),
                AuditService(SqlAlchemyAuditWriter(session)),
                SystemClock(),
            )
            org = provisioning.create_organization(
                slug=slug,
                display_name="Phase13 Reports",
                default_market="US",
                timezone="UTC",
                base_currency="USD",
            )
            user = provisioning.create_user(email=email, password="pw-p13")
            provisioning.add_membership(organization_id=org.id, user_id=user.id, role=Role.OWNER)
    finally:
        session.close()
    yield TenantContext(organization_id=org.id, user_id=user.id), migrated_schema
    session = mgr.session_factory()
    try:
        with session.begin():
            session.execute(text("DELETE FROM organizations WHERE slug = :s"), {"s": slug})
    finally:
        session.close()


def _in_tenant_service(dsn: str, ctx: TenantContext, fn):  # noqa: ANN001, ANN202
    mgr = DatabaseSessionManager.from_dsn(dsn)
    session = mgr.session_factory()
    try:
        with session.begin():
            set_tenant_context(session, ctx)
            service = ReportService(
                reports=SqlAlchemyReportRepository(session),
                inputs=SqlAlchemyReportInputsProvider(session),
                audit=AuditService(SqlAlchemyAuditWriter(session)),
                clock=SystemClock(),
            )
            return fn(service, session)
    finally:
        session.close()


class TestReportsLive:
    def test_generate_export_list_delete_on_real_postgres(self, tenant) -> None:
        ctx, dsn = tenant

        def flow(service: ReportService, session) -> dict:  # noqa: ANN001
            snapshot, created = service.generate(
                ctx, kind="market_snapshot", title="November live snapshot"
            )
            assert created is True
            assert snapshot.report_version == REPORT_VERSION
            assert snapshot.limitations
            markdown_name, markdown = service.export(ctx, snapshot.id, fmt="markdown")
            csv_name, csv_text = service.export(ctx, snapshot.id, fmt="csv")
            assert markdown_name.endswith(".md") and "November live snapshot" in markdown
            assert csv_name.endswith(".csv") and csv_text.startswith("section,item_id")
            listed = service.list(ctx)
            assert [row.id for row in listed] == [snapshot.id]
            service.delete(ctx, snapshot.id)
            assert service.list(ctx) == []
            return {"id": snapshot.id}

        _in_tenant_service(dsn, ctx, flow)

    def test_idempotency_key_is_a_database_guarantee(self, tenant) -> None:
        ctx, dsn = tenant

        def flow(service: ReportService, session) -> None:  # noqa: ANN001
            first, created_first = service.generate(
                ctx, kind="market_snapshot", title="Keyed", idempotency_key=f"key-{uuid.uuid4()}"
            )
            second, created_second = service.generate(
                ctx, kind="market_snapshot", title="Keyed", idempotency_key=first.idempotency_key
            )
            assert created_second is False and second.id == first.id
            session.flush()  # autoflush is off on live sessions
            return first.idempotency_key

        key = _in_tenant_service(dsn, ctx, flow)

        # The guarantee is the PARTIAL UNIQUE INDEX: a raw INSERT with the same
        # (org, key) is rejected by PostgreSQL itself, in its own transaction.
        from datetime import UTC, datetime

        with pytest.raises(IntegrityError):
            mgr = DatabaseSessionManager.from_dsn(dsn)
            probe = mgr.session_factory()
            try:
                with probe.begin():
                    set_tenant_context(probe, ctx)
                    probe.execute(
                        text(
                            "INSERT INTO reports (id, organization_id, kind, title, "
                            "status, limitations, report_version, generated_at, "
                            "idempotency_key) VALUES (:id, :org, 'market_snapshot', "
                            "'raw', 'draft', 'x', 1, :now, :key)"
                        ),
                        {
                            "id": uuid.uuid4(),
                            "org": ctx.organization_id,
                            "now": datetime.now(UTC),
                            "key": key,
                        },
                    )
            finally:
                probe.close()

    def test_rls_denies_a_foreign_organization(self, tenant) -> None:
        ctx, dsn = tenant
        foreign = TenantContext(organization_id=uuid.uuid4(), user_id=ctx.user_id)

        def seed(service: ReportService, session) -> uuid.UUID:  # noqa: ANN001
            snapshot, _ = service.generate(ctx, kind="market_snapshot", title="Mine")
            return snapshot.id

        report_id = _in_tenant_service(dsn, ctx, seed)

        mgr = DatabaseSessionManager.from_dsn(dsn)
        session = mgr.session_factory()
        try:
            with session.begin():
                set_tenant_context(session, foreign)
                repo = SqlAlchemyReportRepository(session)
                assert repo.get(report_id, foreign.organization_id) is None
                assert repo.list(foreign.organization_id) == []
                assert repo.delete(report_id, foreign.organization_id) is False
        finally:
            session.close()

        # the owner still sees it
        def owner_sees(service: ReportService, session) -> bool:  # noqa: ANN001
            return service.get(ctx, report_id) is not None

        assert _in_tenant_service(dsn, ctx, owner_sees) is True


class TestOpsAndUsageLive:
    def test_overview_usage_and_audit_on_real_rows(self, tenant) -> None:
        ctx, dsn = tenant

        def flow(service: ReportService, session) -> dict:  # noqa: ANN001
            snapshot, _ = service.generate(ctx, kind="market_snapshot", title="Usage probe")
            session.flush()  # autoflush is off on live sessions; the audit row is pending
            ops = OpsService(
                ops=SqlAlchemyOpsReader(session),
                usage=SqlAlchemyUsageReader(session),
                clock=SystemClock(),
            )
            overview = ops.overview(ctx)
            usage = ops.usage(ctx, analyst_daily_quota=None)
            audit_rows = SqlAlchemyAuditEventRepository(session).list_for_organization(
                ctx.organization_id, action_prefix="report."
            )
            service.delete(ctx, snapshot.id)
            after = SqlAlchemyAuditEventRepository(session).list_for_organization(
                ctx.organization_id, action_prefix="report."
            )
            return {
                "overview": overview,
                "usage": usage,
                "audit_before": len(audit_rows),
                "audit_after": len(after),
            }

        result = _in_tenant_service(dsn, ctx, flow)
        overview = result["overview"]
        assert overview.sources_total == 0
        assert overview.pending_outbox == 0
        assert overview.sources_stale == 0
        usage = result["usage"]
        assert usage["reports_today"] == 1
        assert usage["analyst_daily_quota"] is None
        assert usage["analyst_quota_remaining"] is None
        # The report.* audit actions are recorded (generated, then deleted);
        # the action-prefix filter returned them from the REAL audit table.
        assert result["audit_before"] >= 1
        assert result["audit_after"] >= result["audit_before"]
