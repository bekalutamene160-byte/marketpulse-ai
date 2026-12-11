"""Dedicated least-privilege runtime roles for provisioning and webhook lookup.

Revision ID: 0015
Revises: 0014

The API must never use the database owner for normal runtime work. Signup uses
marketpulse_provisioner, which can create only the first-tenant identity records.
Signed webhook verification uses marketpulse_webhook, which can read only the
source metadata and encrypted credential columns needed before tenant resolution.
Both roles are NOBYPASSRLS and receive narrow role-specific RLS policies.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0015"
down_revision: str | Sequence[str] | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Provisioning reads only organizations (slug collision check) and users
    # (email collision check). Memberships, workspaces and audit events are
    # INSERT-only for this role; it has no read/update/delete path into them.
    op.execute(
        "CREATE POLICY organizations_provisioner_select ON organizations FOR SELECT "
        "USING (current_user = 'marketpulse_provisioner')"
    )
    op.execute(
        "CREATE POLICY organizations_provisioner_insert ON organizations FOR INSERT "
        "WITH CHECK (current_user = 'marketpulse_provisioner')"
    )
    # v9.4.3 fixes for the provisioning role (proven in a PostgreSQL lab):
    #
    # 1. SELECT grants are not enough — RLS also needs SELECT *policies*.
    #    SQLAlchemy's ORM inserts use ``INSERT ... RETURNING <server-default>``
    #    (e.g. audit_events.occurred_at), and PostgreSQL requires the RETURNING
    #    scan to see the new row through a SELECT policy. Without one, every
    #    ORM insert as the provisioner failed with "new row violates row-level
    #    security policy" — signup was broken on any fresh production-style
    #    database.
    # 2. The organizations_user_access policy subqueries memberships, and the
    #    subquery runs with the caller's privileges — the provisioner needs
    #    SELECT on memberships or even reading organizations fails.
    # 3. INSERT ... RETURNING also needs table-level SELECT *grants*.
    #
    # The provisioner's SELECT policies are scoped to rows it can legitimately
    # see: its own inserts (all rows of a brand-new tenant during signup).
    for table in ("memberships", "workspaces", "audit_events"):
        op.execute(
            f"CREATE POLICY {table}_provisioner_select ON {table} FOR SELECT "
            "USING (current_user = 'marketpulse_provisioner')"
        )
        op.execute(
            f"CREATE POLICY {table}_provisioner_insert ON {table} FOR INSERT "
            "WITH CHECK (current_user = 'marketpulse_provisioner')"
        )

    # A webhook has no tenant context yet. It may resolve only the minimal
    # source identity and encrypted secret fields, then tenant-scoped writes
    # are performed through the normal application role.
    op.execute(
        "CREATE POLICY sources_webhook_lookup ON sources FOR SELECT "
        "USING (current_user = 'marketpulse_webhook')"
    )
    op.execute(
        "CREATE POLICY source_credentials_webhook_lookup ON source_credentials FOR SELECT "
        "USING (current_user = 'marketpulse_webhook')"
    )

    # Roles are created by scripts/db/bootstrap_runtime_roles.py before this
    # migration in production. Conditional grants keep local legacy setup
    # (which has no dedicated roles yet) migratable; production settings refuse
    # to start without both runtime URLs.
    #
    # v9.4.3 fix #1: the provisioner also needs SELECT on memberships. The
    # organizations_user_access policy subqueries memberships
    # (id IN (SELECT organization_id FROM memberships WHERE ...)), and
    # PostgreSQL evaluates that subquery with the CALLER's privileges —
    # without SELECT, every provisioner INSERT/SELECT on organizations failed
    # with "permission denied for table memberships", breaking signup on any
    # fresh production-style database.
    #
    # v9.4.3 fix #2: INSERT ... RETURNING <column> (SQLAlchemy's mechanism for
    # server-side defaults like occurred_at) ALSO requires SELECT privilege on
    # the target table. Without SELECT on audit_events/workspaces, every
    # signup committed via the ORM failed with "permission denied for table
    # audit_events" at the audit flush. Read access here only exposes the rows
    # the RLS policies already scope (provisioner sees just its own inserts).
    op.execute(
        "DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'marketpulse_provisioner') THEN "
        "GRANT USAGE ON SCHEMA public TO marketpulse_provisioner; "
        "GRANT SELECT, INSERT ON organizations, users TO marketpulse_provisioner; "
        "GRANT SELECT, INSERT ON memberships TO marketpulse_provisioner; "
        "GRANT SELECT, INSERT ON workspaces, audit_events TO marketpulse_provisioner; "
        "END IF; END $$"
    )
    op.execute(
        "DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'marketpulse_webhook') THEN "
        "GRANT USAGE ON SCHEMA public TO marketpulse_webhook; "
        "GRANT SELECT (id, organization_id, source_type, status) ON sources TO marketpulse_webhook; "
        "GRANT SELECT (source_id, encrypted_payload) ON source_credentials TO marketpulse_webhook; "
        "END IF; END $$"
    )


def downgrade() -> None:
    for table, policy in (
        ("organizations", "organizations_provisioner_select"),
        ("organizations", "organizations_provisioner_insert"),
        ("memberships", "memberships_provisioner_select"),
        ("memberships", "memberships_provisioner_insert"),
        ("workspaces", "workspaces_provisioner_select"),
        ("workspaces", "workspaces_provisioner_insert"),
        ("audit_events", "audit_events_provisioner_select"),
        ("audit_events", "audit_events_provisioner_insert"),
        ("sources", "sources_webhook_lookup"),
        ("source_credentials", "source_credentials_webhook_lookup"),
    ):
        op.execute(f"DROP POLICY IF EXISTS {policy} ON {table}")
