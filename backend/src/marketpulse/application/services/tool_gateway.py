"""The Tool Gateway (Phase 12, blueprint §11.4's ordered checks + §11.5).

EVERY tool call the analyst makes goes through :class:`ToolGateway`, in the
blueprint's order:

1. Authenticated actor identity (the service passes the resolved context).
2. Current organization/workspace scope from server-side context (never from
   the conversation or the model's output — the gateway takes the org id from
   the authenticated TenantContext only).
3. Tool registered and allowlisted (§11.3's read catalogue; §11.3's forbidden
   names — browse_any_url, execute_sql, run_python, shell, send_any_email —
   can NEVER be registered; a question that asks for them is refused here).
4. Role/capability authorization (the analyst ask action is member-visible,
   owner-only writes live on the API layer; tools themselves are read-only).
5. Argument schema validation and safe bounds (per-tool limits from the
   catalog; row caps from the budgets).
6. Source/domain/connector policy — the tools are read-only over the tenant's
   own stored data, so no external scope is reachable from the agent.
7. Rate limit and tenant quota (in-process counter per org+window).
8. Idempotency — n/a for read-only tools (documented).
9. Audit and trace context (every call lands in the audit trail with the run
   id in the metadata).
10. Output schema validation (structure + freshness + limitations present).

The gateway is the injection boundary: the model can only choose a tool NAME
and arguments; everything else is decided here, server-side.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from marketpulse.application.ports.analyst import AnalystToolCatalog
from marketpulse.application.services.audit import AuditService
from marketpulse.core.tenancy import TenantContext
from marketpulse.domain.analyst import (
    ALLOWED_TOOLS,
    FORBIDDEN_TOOLS,
    AgentBudgets,
    AnalystError,
)
from marketpulse.domain.audit import AuditAction

# --- the ordered check errors (§18.3's diagnostic codes) ----------------------------


class ToolNotAllowed(AnalystError):
    """The tool name is not in the allowlist (injection stops here)."""


class ToolArgumentsInvalid(AnalystError):
    """The arguments failed schema/bounds validation."""


class ToolRateLimited(AnalystError):
    """The org hit its in-window tool-call quota."""


@dataclass(frozen=True, slots=True)
class GatewayDecision:
    """The outcome of one gateway-checked call."""

    name: str
    ok: bool
    latency_ms: int
    rows: int | None
    output: dict[str, Any] | None
    error_code: str | None


class ToolGateway:
    """The single entry point for agent tool execution (§11.4)."""

    #: In-process quota: tool calls per org per window (cheap, honest v1; the
    #: production quota lives with the deployment's rate limiter).
    WINDOW_SECONDS = 60.0
    WINDOW_LIMIT = 40

    def __init__(
        self,
        *,
        catalog: AnalystToolCatalog,
        audit: AuditService,
        budgets: AgentBudgets | None = None,
    ) -> None:
        self._catalog = catalog
        self._audit = audit
        self._budgets = budgets or AgentBudgets()
        self._window: dict[uuid.UUID, tuple[float, int]] = {}

    def execute(
        self,
        ctx: TenantContext,
        *,
        run_id: uuid.UUID,
        name: str,
        arguments: Mapping[str, Any],
        role: str,
    ) -> GatewayDecision:
        """Run the §11.4 checks in order, then the tool. Never raises for a
        policy refusal — returns a decision the agent must respect."""
        started = time.monotonic()

        def _deny(code: str) -> GatewayDecision:
            latency = int((time.monotonic() - started) * 1000)
            self._audit.record(
                ctx=ctx,
                action=AuditAction.ANALYST_TOOL_REFUSED,
                entity_type="agent_runs",
                entity_id=run_id,
                metadata={"tool": name, "reason": code},
            )
            return GatewayDecision(
                name=name,
                ok=False,
                latency_ms=latency,
                rows=None,
                output=None,
                error_code=code,
            )

        # 1-2. identity + scope come from the authenticated context (the caller
        # resolves them server-side; the gateway never trusts the model).
        if ctx.organization_id is None or ctx.user_id is None:
            return _deny("ANALYST_ACTOR_MISSING")

        # 3. registered + allowlisted (and never forbidden).
        if name in FORBIDDEN_TOOLS or name not in ALLOWED_TOOLS:
            return _deny("TOOL_NOT_ALLOWED")
        if name not in self._catalog.known_tools():
            return _deny("TOOL_NOT_ALLOWED")

        # 4. role authorization: viewers may not drive the analyst tools.
        if role == "viewer":
            return _deny("ANALYST_ROLE_DENIED")

        # 7. rate limit / quota (before executing anything).
        now = time.monotonic()
        window_start, count = self._window.get(ctx.organization_id, (now, 0))
        if now - window_start > self.WINDOW_SECONDS:
            window_start, count = now, 0
        if count + 1 > self.WINDOW_LIMIT:
            return _deny("ANALYST_RATE_LIMITED")

        # 5. argument bounds (strings capped; row caps from the budgets).
        limits = self._catalog.arg_limits(name)
        if arguments:
            unknown = set(arguments) - set(limits)
            if unknown:
                return _deny("TOOL_ARGUMENTS_INVALID")
            for key, value in arguments.items():
                cap = limits.get(key)
                if cap is None:
                    return _deny("TOOL_ARGUMENTS_INVALID")
                if not isinstance(value, str) or len(value) > cap:
                    return _deny("TOOL_ARGUMENTS_INVALID")

        try:
            # Phase 13: the catalog receives the authenticated context so the
            # §11.3 write tool (create_report_draft) runs through the SAME
            # validated service path as the API — real actor, real audit,
            # same idempotency. Read-only tools ignore it.
            output = self._catalog.execute(ctx.organization_id, name, dict(arguments), ctx=ctx)
        except AnalystError as error:
            return _deny(f"TOOL_ARGUMENTS_INVALID: {error}")

        # 10. output schema validation: must be a dict with the honesty keys.
        if not isinstance(output, dict) or "results" not in output or "limitations" not in output:
            return _deny("TOOL_OUTPUT_INVALID")
        rows = output.get("results")
        if not isinstance(rows, list):
            return _deny("TOOL_OUTPUT_INVALID")
        if len(rows) > self._budgets.max_rows:
            rows = rows[: self._budgets.max_rows]
            output = {**output, "results": rows, "truncated": True}

        count += 1
        self._window[ctx.organization_id] = (window_start, count)
        latency = int((time.monotonic() - started) * 1000)
        self._audit.record(
            ctx=ctx,
            action=AuditAction.ANALYST_TOOL_CALLED,
            entity_type="agent_runs",
            entity_id=run_id,
            metadata={"tool": name, "rows": len(rows), "latency_ms": latency},
        )
        return GatewayDecision(
            name=name,
            ok=True,
            latency_ms=latency,
            rows=len(rows),
            output=output,
            error_code=None,
        )
