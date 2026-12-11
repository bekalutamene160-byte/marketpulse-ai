"""Audit event endpoints (Phase 1; Phase 13 adds filters for the monitoring center).

A thin read-through of the current tenant's audit trail. The repository runs against
the tenant-scoped session (``app.tenant_id`` is set, RLS filters), so only this
tenant's events are ever returned. ``limit`` is bounded to protect the database from
unbounded scans. Writes happen inside the use cases that cause the audited action
(``WorkspaceService.create`` etc.), not through this endpoint.

Phase 13 (§13.9's audit history, §15.1's "admin and owner actions are audit
logged"): ``action_prefix`` narrows to a family of actions using the closed
AuditAction vocabulary's dot-namespaces (``report.``, ``workflow.``,
``analyst.``, ``source.``, ...) and ``offset`` pages the history — both
additive parameters with safe defaults.
"""

from __future__ import annotations

from fastapi import APIRouter, Query

from marketpulse.api.deps import AuditEventRepositoryDep, TenantContextDep
from marketpulse.api.v1.schemas.tenancy import AuditEventResponse

router = APIRouter(prefix="/audit-events", tags=["tenancy"])


@router.get("", response_model=list[AuditEventResponse])
def list_audit_events(
    ctx: TenantContextDep,
    repo: AuditEventRepositoryDep,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    action_prefix: str | None = Query(default=None, max_length=40),
) -> list[AuditEventResponse]:
    events = repo.list_for_organization(
        ctx.organization_id, limit=limit, offset=offset, action_prefix=action_prefix
    )
    return [AuditEventResponse.model_validate(e) for e in events]
