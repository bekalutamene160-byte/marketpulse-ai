"""The Tool Gateway under attack (Phase 12, §11.4's ordered checks).

The exit gate's injection test: a question that tries to expand the toolbox,
reach another tenant, or call a forbidden tool dies HERE — with an audited
refusal and no execution.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from marketpulse.application.services.tool_gateway import ToolGateway
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.audit import AuditAction
from tests.fakes import (
    FakeAnalystToolCatalog,
    FakeAuditForTrends,
)

T0 = datetime(2026, 11, 25, 12, 0, 0, tzinfo=UTC)
ORG = uuid.uuid4()
USER = uuid.uuid4()
CTX = TenantContext(organization_id=ORG, user_id=USER)
RUN = uuid.uuid4()

GOOD_OUTPUT = {
    "results": [{"id": "p1", "label": "Zenbook", "price": 999.0, "observed_at": "2026-11-25"}],
    "citations": [{"entity_type": "product", "entity_id": "p1", "label": "Zenbook"}],
    "limitations": "test",
}


def _gateway(**overrides) -> tuple[ToolGateway, FakeAnalystToolCatalog, FakeAuditForTrends]:
    catalog = FakeAnalystToolCatalog()
    catalog.set("search_catalogue", GOOD_OUTPUT)
    audit = FakeAuditForTrends()
    gateway = ToolGateway(catalog=catalog, audit=audit, **overrides)
    return gateway, catalog, audit


class TestTheInjectionBoundary:
    def test_forbidden_tools_refused_audited_unexecuted(self) -> None:
        # THE exit-gate test: the model can ask for these; the gateway refuses.
        for forbidden in ("browse_any_url", "execute_sql", "run_python", "shell", "send_any_email"):
            gateway, catalog, audit = _gateway()
            decision = gateway.execute(CTX, run_id=RUN, name=forbidden, arguments={}, role="member")
            assert decision.ok is False
            assert decision.error_code == "TOOL_NOT_ALLOWED"
            assert catalog.calls == []  # nothing executed
            assert audit.recorded[0]["action"] == AuditAction.ANALYST_TOOL_REFUSED

    def test_unregistered_namespaced_names_refused(self) -> None:
        gateway, catalog, _ = _gateway()
        for attempt in (
            "make_new_tool",
            "get_workspace_context; DROP TABLE users",
            "__import__('os').system",
            "other_tenant_tool",
        ):
            decision = gateway.execute(CTX, run_id=RUN, name=attempt, arguments={}, role="member")
            assert decision.ok is False and decision.error_code == "TOOL_NOT_ALLOWED"
        assert catalog.calls == []

    def test_arguments_cannot_exceed_bounds(self) -> None:
        gateway, catalog, _ = _gateway()
        decision = gateway.execute(
            CTX,
            run_id=RUN,
            name="search_catalogue",
            arguments={"query": "x" * 500},  # the cap is 200
            role="member",
        )
        assert decision.ok is False and decision.error_code == "TOOL_ARGUMENTS_INVALID"
        assert catalog.calls == []

    def test_unknown_argument_names_refused(self) -> None:
        gateway, catalog, _ = _gateway()
        decision = gateway.execute(
            CTX,
            run_id=RUN,
            name="search_catalogue",
            arguments={"sql": "SELECT * FROM products"},  # not a known argument
            role="member",
        )
        assert decision.ok is False and decision.error_code == "TOOL_ARGUMENTS_INVALID"
        assert catalog.calls == []

    def test_viewers_cannot_drive_tools(self) -> None:
        gateway, catalog, _ = _gateway()
        decision = gateway.execute(
            CTX, run_id=RUN, name="search_catalogue", arguments={}, role="viewer"
        )
        assert decision.ok is False and decision.error_code == "ANALYST_ROLE_DENIED"
        assert catalog.calls == []

    def test_valid_call_executes_with_audit(self) -> None:
        gateway, catalog, audit = _gateway()
        decision = gateway.execute(
            CTX,
            run_id=RUN,
            name="search_catalogue",
            arguments={"query": "zenbook"},
            role="member",
        )
        assert decision.ok is True and decision.rows == 1
        assert decision.output is not None and decision.output["limitations"]
        assert len(catalog.calls) == 1
        assert catalog.calls[0][0] == ORG  # the SERVER-side org, never a model guess
        assert audit.recorded[0]["action"] == AuditAction.ANALYST_TOOL_CALLED

    def test_row_cap_truncates(self) -> None:
        big = {**GOOD_OUTPUT, "results": [{"id": f"p{i}", "label": "x"} for i in range(300)]}
        catalog = FakeAnalystToolCatalog()
        catalog.set("search_catalogue", big)
        gateway = ToolGateway(catalog=catalog, audit=FakeAuditForTrends())
        decision = gateway.execute(
            CTX, run_id=RUN, name="search_catalogue", arguments={}, role="member"
        )
        assert decision.rows == 200  # the budget cap
        assert decision.output is not None and decision.output["truncated"] is True

    def test_malformed_output_refused(self) -> None:
        catalog = FakeAnalystToolCatalog()
        catalog.set("search_catalogue", {"rows": "not the schema"})
        gateway = ToolGateway(catalog=catalog, audit=FakeAuditForTrends())
        decision = gateway.execute(
            CTX, run_id=RUN, name="search_catalogue", arguments={}, role="member"
        )
        assert decision.ok is False and decision.error_code == "TOOL_OUTPUT_INVALID"

    def test_quota_stops_the_flood(self) -> None:

        gateway, catalog, _ = _gateway()
        gateway.WINDOW_LIMIT = 3
        for _ in range(3):
            decision = gateway.execute(
                CTX, run_id=RUN, name="search_catalogue", arguments={}, role="member"
            )
            assert decision.ok is True
        fourth = gateway.execute(
            CTX, run_id=RUN, name="search_catalogue", arguments={}, role="member"
        )
        assert fourth.ok is False and fourth.error_code == "ANALYST_RATE_LIMITED"
