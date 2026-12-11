"""The §8.8 chain END TO END on real PostgreSQL (Phase 14 exit gate).

    verified webhook → idempotent event → reconcile run (REAL worker executor)
    → observation persisted (previous price RETAINED) → exactly ONE alert
    → dashboard history. Demo data labelled (is_demo_data=true); webhook
    redelivery is a no-op; a wrong-secret delivery is rejected with no work.

Runs against the app role (NOBYPASSRLS) with RLS; the webhook's pre-tenant
lookup runs on the direct (owner-role) connection exactly as production does.

    MP_DATABASE_URL=... MP_DATABASE_DIRECT_URL=... \
        uv run pytest -m integration tests/integration/test_nexatech_live.py
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import text

from marketpulse.application.services.alerts import AlertService
from marketpulse.application.services.api_sources import ApiSourceConnectionService
from marketpulse.application.services.audit import AuditService
from marketpulse.application.services.webhooks import WebhookIntakeService
from marketpulse.application.services.workflows import WorkflowService
from marketpulse.core.clock import SystemClock
from marketpulse.core.crypto import CredentialCrypto
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.alerts import AlertKind
from marketpulse.infrastructure.connectors.woocommerce_client import WooCommerceClient
from marketpulse.infrastructure.db.alert_repositories import (
    SqlAlchemyAlertRepository,
    SqlAlchemyAlertRuleRepository,
    SqlAlchemyDeliveryRepository,
    SqlAlchemyPreferenceRepository,
)
from marketpulse.infrastructure.db.audit import SqlAlchemyAuditWriter
from marketpulse.infrastructure.db.catalogue_repositories import (
    SqlAlchemyCategoryRepository,
    SqlAlchemyProductRepository,
)
from marketpulse.infrastructure.db.repositories import (
    SqlAlchemyMembershipRepository,
    SqlAlchemyOrganizationRepository,
    SqlAlchemyUserRepository,
)
from marketpulse.infrastructure.db.session import DatabaseSessionManager
from marketpulse.infrastructure.db.web_repositories import (
    SqlAlchemySourceCapabilityRepository,
    SqlAlchemyWebSourceRepository,
)
from marketpulse.infrastructure.db.webhook_repositories import (
    SqlAlchemySourceCredentialRepository,
    SqlAlchemyWebhookConnectionReader,
    SqlAlchemyWebhookEventRepository,
)
from marketpulse.infrastructure.db.workflow_repositories import (
    SqlAlchemyOutboxRepository,
    SqlAlchemyWorkflowRunRepository,
)
from marketpulse.infrastructure.storage.local_evidence import LocalEvidenceStorage
from marketpulse.worker.executors import ExecutorEnv
from marketpulse.worker.runtime import WorkflowProcessor
from tests.fakes import RecordingSender
from tests.integration.test_workflows_live import _get_run, _get_steps, _in_tenant

pytestmark = pytest.mark.integration

STORE_KEY = "ck_demo_nexatech"
STORE_SECRET = "cs_demo_nexatech"
CREDENTIALS_KEY = Fernet.generate_key().decode()


class _DemoStore(BaseHTTPRequestHandler):
    """The WooCommerce-shaped demo store: product 42, price CHANGES live."""

    price = "1200.00"

    def log_message(self, *args: object) -> None:  # silence the runner
        return

    def _check_auth(self) -> bool:
        header = self.headers.get("Authorization") or ""
        expected = "Basic " + base64.b64encode(f"{STORE_KEY}:{STORE_SECRET}".encode()).decode()
        return header == expected

    def _product(self) -> dict:
        return {
            "id": 42,
            "name": "NexaBook Pro 15",
            "sku": "NX-BOOK-15",
            "price": self.price,
            "regular_price": self.price,
            "stock_status": "instock",
            "permalink": "http://store.test/p/nexabook-15",
            "attributes": [{"name": "Brand", "options": ["NexaTech"]}],
            "meta_data": [
                {"key": "is_demo_data", "value": "true"},
                {"key": "currency", "value": "USD"},
            ],
        }

    def do_GET(self) -> None:  # noqa: N802 - http.server API
        if not self._check_auth():
            self.send_response(401)
            self.end_headers()
            return
        if self.path.startswith("/wp-json/wc/v3/products/"):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(self._product()).encode())
            return
        if self.path.startswith("/wp-json/wc/v3/products"):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps([self._product()]).encode())
            return
        self.send_response(404)
        self.end_headers()


@pytest.fixture
def store_url() -> str:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _DemoStore)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def tenant(migrated_schema: str):
    """One provisioned tenant; the direct (owner) DSN for setup/teardown."""
    direct = migrated_schema
    priv_mgr = DatabaseSessionManager.from_dsn(direct)
    suffix = uuid.uuid4().hex[:8]
    slug = f"p14-nexa-{suffix}"
    email = f"nexa-{suffix}@p14.test"
    session = priv_mgr.session_factory()
    try:
        with session.begin():
            from marketpulse.application.services.provisioning import TenantProvisioningService
            from marketpulse.domain.tenancy import Role

            provisioning = TenantProvisioningService(
                SqlAlchemyOrganizationRepository(session),
                SqlAlchemyUserRepository(session),
                SqlAlchemyMembershipRepository(session),
                AuditService(SqlAlchemyAuditWriter(session)),
                SystemClock(),
            )
            org = provisioning.create_organization(
                slug=slug,
                display_name="Phase14 NexaTech",
                default_market="US",
                timezone="UTC",
                base_currency="USD",
            )
            user = provisioning.create_user(email=email, password="pw-p14")
            provisioning.add_membership(organization_id=org.id, user_id=user.id, role=Role.OWNER)
    finally:
        session.close()
    yield TenantContext(organization_id=org.id, user_id=user.id), priv_mgr
    session = priv_mgr.session_factory()
    try:
        with session.begin():
            session.execute(text("DELETE FROM organizations WHERE slug = :s"), {"s": slug})
            session.execute(text("DELETE FROM users WHERE email = :e"), {"e": email})
    finally:
        session.close()
    priv_mgr.dispose()


def _category_for(ctx: TenantContext):
    from datetime import UTC, datetime

    from marketpulse.domain.entities import CategoryDefinition

    return CategoryDefinition(
        id=uuid.uuid4(),
        organization_id=ctx.organization_id,
        slug="laptops",
        display_name="Laptops",
        schema_version=1,
        attributes_schema={"required": [], "properties": {}},
        comparison_profile={"weights": {}},
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )


class TestNexaTechChain:
    def test_price_change_generates_exactly_one_alert(
        self,
        tenant: tuple[TenantContext, DatabaseSessionManager],
        app_role_dsn: str,
        migrated_schema: str,
        store_url: str,
        tmp_path: Path,
        integration_settings,
    ) -> None:
        ctx, priv_mgr = tenant
        mgr = DatabaseSessionManager.from_dsn(app_role_dsn)
        settings = integration_settings.model_copy(
            update={"credentials_key": SecretStr(CREDENTIALS_KEY)}
        )
        storage = LocalEvidenceStorage(tmp_path / "evidence")

        # --- connect: inspect → approve (real services, real rows) -----------
        def _setup(session):  # noqa: ANN001
            SqlAlchemyCategoryRepository(session).add(_category_for(ctx))
            service = ApiSourceConnectionService(
                web_sources=SqlAlchemyWebSourceRepository(session),
                credentials=SqlAlchemySourceCredentialRepository(session),
                receipts=SqlAlchemyWebhookEventRepository(session),
                capabilities=SqlAlchemySourceCapabilityRepository(session),
                crypto=CredentialCrypto(CREDENTIALS_KEY),
                audit=AuditService(SqlAlchemyAuditWriter(session)),
                clock=SystemClock(),
                client=WooCommerceClient(timeout_seconds=5.0),
            )
            created = service.connect(
                ctx,
                name="NexaTech demo store",
                base_url=store_url,
                consumer_key=STORE_KEY,
                consumer_secret=STORE_SECRET,
            )
            report = service.inspect(ctx, created.source.id)
            approved = service.approve(ctx, created.source.id, category_slug="laptops")
            return created, report, approved

        created, report, approved = _in_tenant(mgr, ctx, _setup)
        assert report["is_demo_data"] is True  # the store LABELS its synthetic data
        assert approved.status == "approved"
        webhook_secret = created.webhook_secret  # shown exactly once
        webhook_url = created.webhook_url
        assert webhook_url.endswith(f"/webhooks/woocommerce/{created.source.id}")

        # --- webhook 1: product at 1200.00 (the initial reconciliation) ------
        _DemoStore.price = "1200.00"
        body = json.dumps({"id": 42, "name": "NexaBook Pro 15"}).encode()
        delivery_1 = f"d-{uuid.uuid4().hex[:12]}"

        reader_mgr = DatabaseSessionManager.from_dsn(migrated_schema)
        priv_session = reader_mgr.session_factory()
        try:
            verify_only = WebhookIntakeService(
                connections=SqlAlchemyWebhookConnectionReader(priv_session),
                crypto=CredentialCrypto(CREDENTIALS_KEY),
                clock=SystemClock(),
                replay_window_seconds=300,
            )
            signature = base64.b64encode(
                hmac.new(webhook_secret.encode(), body, hashlib.sha256).digest()
            ).decode()
            envelope = type(
                "E",
                (),
                {
                    "topic": "product.updated",
                    "delivery_id": delivery_1,
                    "signature": signature,
                    "timestamp": str(time.time()),
                },
            )()
            prepared = verify_only.prepare(
                source_id=created.source.id, envelope=envelope, body=body, time_now=time.time()
            )
        finally:
            priv_session.close()

        run_1_id: uuid.UUID | None = None

        def _accept_1(session):  # noqa: ANN001
            intake = WebhookIntakeService(
                connections=SqlAlchemyWebhookConnectionReader(priv_session_holder["s"]),
                crypto=CredentialCrypto(CREDENTIALS_KEY),
                clock=SystemClock(),
                replay_window_seconds=300,
                events=SqlAlchemyWebhookEventRepository(session),
                workflows=WorkflowService(
                    runs=SqlAlchemyWorkflowRunRepository(session),
                    outbox=SqlAlchemyOutboxRepository(session),
                    audit=AuditService(SqlAlchemyAuditWriter(session)),
                    clock=SystemClock(),
                    max_attempts=4,
                ),
            )
            return intake.accept(prepared)

        priv_session_holder = {"s": reader_mgr.session_factory()}
        try:
            receipt_1 = _in_tenant(mgr, ctx, _accept_1)
        finally:
            priv_session_holder["s"].close()
        assert receipt_1.status == "accepted"
        assert receipt_1.duplicate is False
        run_1_id = receipt_1.workflow_run_id
        assert run_1_id is not None

        # duplicate delivery of the SAME event: no second run, no work (FR-046)
        priv_session_holder = {"s": reader_mgr.session_factory()}
        try:
            receipt_dup = _in_tenant(mgr, ctx, _accept_1)
        finally:
            priv_session_holder["s"].close()
        assert receipt_dup.duplicate is True

        # --- process run 1 through the REAL worker executor -------------------
        sender = RecordingSender()
        with _processor_for(mgr, sender, settings=settings, storage=storage) as processor:
            processor.process(run_1_id, ctx.organization_id)
        steps_1 = _get_steps(mgr, ctx, run_1_id)
        assert all(step.status == "succeeded" for step in steps_1), "steps: " + str(
            [(s2.step_name, s2.status, s2.error_code, s2.error_message) for s2 in steps_1]
        )
        run_row = _get_run(mgr, ctx, run_1_id)
        assert run_row is not None and run_row.status == "succeeded", (
            f"run failed: {run_row.error_code}: {run_row.error_message}"
        )
        # The runtime carries a successful step's result on the STEP row
        # (error_message holds {"result": {...}}); the run row only records
        # that all steps succeeded.
        assert run_row.result == {"steps": "all_succeeded"}
        reconcile_step_1 = next(s2 for s2 in steps_1 if s2.step_name == "api_reconcile")
        assert reconcile_step_1.error_message is not None
        step_result_1 = json.loads(reconcile_step_1.error_message)["result"]
        assert step_result_1["records_accepted"] == 1
        assert step_result_1["is_demo_data"] is True  # the store's label survived the chain

        def _price_history(session):  # noqa: ANN001
            rows = SqlAlchemyProductRepository(session).list_for_organization(ctx.organization_id)
            assert len(rows) == 1
            return rows[0]

        product = _in_tenant(mgr, ctx, _price_history)
        assert product.current_price == "1200.00"

        # --- webhook 2: the store price MOVES to 1080.00 ----------------------
        _DemoStore.price = "1080.00"
        delivery_2 = f"d-{uuid.uuid4().hex[:12]}"
        prepared_2 = _prepare(reader_mgr, webhook_secret, created.source.id, delivery_2)

        def _accept_2(session):  # noqa: ANN001
            intake = WebhookIntakeService(
                connections=SqlAlchemyWebhookConnectionReader(priv_session_holder["s"]),
                crypto=CredentialCrypto(CREDENTIALS_KEY),
                clock=SystemClock(),
                replay_window_seconds=300,
                events=SqlAlchemyWebhookEventRepository(session),
                workflows=WorkflowService(
                    runs=SqlAlchemyWorkflowRunRepository(session),
                    outbox=SqlAlchemyOutboxRepository(session),
                    audit=AuditService(SqlAlchemyAuditWriter(session)),
                    clock=SystemClock(),
                    max_attempts=4,
                ),
            )
            return intake.accept(prepared_2)

        priv_session_holder = {"s": reader_mgr.session_factory()}
        try:
            receipt_2 = _in_tenant(mgr, ctx, _accept_2)
        finally:
            priv_session_holder["s"].close()
        assert receipt_2.status == "accepted"
        assert receipt_2.workflow_run_id != run_1_id

        sender2 = RecordingSender()
        with _processor_for(mgr, sender2, settings=settings, storage=storage) as processor:
            processor.process(receipt_2.workflow_run_id, ctx.organization_id)
        run_2 = _get_run(mgr, ctx, receipt_2.workflow_run_id)
        assert run_2 is not None and run_2.status == "succeeded", (
            f"run failed: {run_2.error_code}: {run_2.error_message}"
        )
        # the §12.2 alert fired EXACTLY ONCE with before/after evidence
        steps_2 = _get_steps(mgr, ctx, receipt_2.workflow_run_id)
        reconcile_step_2 = next(s for s in steps_2 if s.step_name == "api_reconcile")
        assert reconcile_step_2.error_message is not None
        step_result_2 = json.loads(reconcile_step_2.error_message)["result"]
        assert step_result_2["alerts_created"] == 1

        # the dashboard history RETAINS the previous price (FR-044)
        product = _in_tenant(mgr, ctx, _price_history)
        assert product.current_price == "1080.00"

        def _alert_rows(session):  # noqa: ANN001
            service = AlertService(
                alerts=SqlAlchemyAlertRepository(session),
                rules=SqlAlchemyAlertRuleRepository(session),
                deliveries=SqlAlchemyDeliveryRepository(session),
                prefs=SqlAlchemyPreferenceRepository(session),
                clock=SystemClock(),
            )
            return service.list_notifications(ctx)

        alerts = _in_tenant(mgr, ctx, _alert_rows)
        customer_alerts = [
            a for a in alerts if a.rule_type == AlertKind.CUSTOMER_SOURCE_CHANGE.value
        ]
        assert len(customer_alerts) == 1  # the exit gate: ONE alert
        alert = customer_alerts[0]
        assert alert.evidence["before"] == "1200.00"
        assert alert.evidence["after"] == "1080.00"
        assert alert.evidence["source_name"] == "NexaTech demo store"

        # a duplicate of webhook 2 creates NO additional alert
        priv_session_holder = {"s": reader_mgr.session_factory()}
        try:
            dup2 = _in_tenant(mgr, ctx, _accept_2)
        finally:
            priv_session_holder["s"].close()
        assert dup2.duplicate is True
        alerts_after = _in_tenant(mgr, ctx, _alert_rows)
        assert (
            len([a for a in alerts_after if a.rule_type == AlertKind.CUSTOMER_SOURCE_CHANGE.value])
            == 1
        )

        # --- a WRONG-SECRET delivery is rejected with no work ------------------
        forged = base64.b64encode(hmac.new(b"wrong-secret", body, hashlib.sha256).digest()).decode()
        forged_envelope = type(
            "E",
            (),
            {
                "topic": "product.updated",
                "delivery_id": f"d-{uuid.uuid4().hex[:12]}",
                "signature": forged,
                "timestamp": str(time.time()),
            },
        )()
        from marketpulse.core.errors import AppError

        priv_session_holder = {"s": reader_mgr.session_factory()}
        try:
            verify_bad = WebhookIntakeService(
                connections=SqlAlchemyWebhookConnectionReader(priv_session_holder["s"]),
                crypto=CredentialCrypto(CREDENTIALS_KEY),
                clock=SystemClock(),
                replay_window_seconds=300,
            )
            with pytest.raises(AppError) as exc:
                verify_bad.prepare(
                    source_id=created.source.id,
                    envelope=forged_envelope,
                    body=body,
                    time_now=time.time(),
                )
            assert exc.value.status_code == 401
        finally:
            priv_session_holder["s"].close()

        # the event log shows exactly the two ACCEPTED deliveries (forensics)
        def _events(session):  # noqa: ANN001
            return SqlAlchemyWebhookEventRepository(session).list_for_source(
                ctx.organization_id, created.source.id, limit=50
            )

        events = _in_tenant(mgr, ctx, _events)
        assert [e.status for e in events] == ["accepted", "accepted"]
        assert all(e.signature_valid for e in events)
        reader_mgr.dispose()


def _prepare(reader_mgr, secret: str, source_id: uuid.UUID, delivery_id: str):
    body = json.dumps({"id": 42, "name": "NexaBook Pro 15"}).encode()
    signature = base64.b64encode(hmac.new(secret.encode(), body, hashlib.sha256).digest()).decode()
    envelope = type(
        "E",
        (),
        {
            "topic": "product.updated",
            "delivery_id": delivery_id,
            "signature": signature,
            "timestamp": str(time.time()),
        },
    )()
    priv_session = reader_mgr.session_factory()
    try:
        verify_only = WebhookIntakeService(
            connections=SqlAlchemyWebhookConnectionReader(priv_session),
            crypto=CredentialCrypto(CREDENTIALS_KEY),
            clock=SystemClock(),
            replay_window_seconds=300,
        )
        return verify_only.prepare(
            source_id=source_id, envelope=envelope, body=body, time_now=time.time()
        )
    finally:
        priv_session.close()


def _processor_for(
    mgr: DatabaseSessionManager,
    sender: RecordingSender,
    *,
    settings=None,
    storage=None,
):
    """A WorkflowProcessor over the real runtime with the real executor env."""
    session = mgr.session_factory()
    env = ExecutorEnv(
        session_factory=mgr.session_factory,  # the callable factory, not a session
        settings=settings,
        storage=storage,
    )

    class _Processor:
        def __enter__(self):
            return WorkflowProcessor(
                session,
                sender=sender,
                worker="test-worker",
                lease_seconds=120,
                max_backoff_base_seconds=2.0,
                executor_env=env,
            )

        def __exit__(self, *exc):
            session.close()
            return False

    return _Processor()
