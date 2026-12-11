"""Canonical least-privilege grant map for the application database role (ADR-0023).

Single source of truth for what the application role may do. It MIRRORS the
per-table GRANTs that migrations 0001-0014 apply when each table is created:
migrations stay the source of truth at creation time, and
``scripts/db/bootstrap_app_role.py`` re-asserts the same envelope idempotently
at any later time (fresh database, role created before/after the migrations,
role renamed via ``MP_DB_APP_ROLE``, or accidental drift).

The re-assertion is REVOKE-ALL-then-GRANT-exactly per table, so an accidental
over-grant (e.g. UPDATE on an append-only table) is stripped, not just patched.
Tables absent from the map - notably ``alembic_version`` - deliberately end up
with NO privileges for the application role (the app never reads migration
bookkeeping; the setup doctor asserts this).

When a migration adds a table, add its GRANT here as well. The live integration
suite guards the security-critical subset (append-only enforcement, default-deny
without tenant context).
"""

from __future__ import annotations

from psycopg import Connection, sql

# table -> privileges the application role receives (mirror of migrations
# 0001 initial_schema, 0002 auth_sessions, 0003 catalogue, 0004 imports,
# 0005 workflows, 0006 web_sources, 0007 competitors_discovery,
# 0008 product_matches, 0009 alerts, 0010 trends_feedback, 0011 opportunities,
# 0012 analyst, 0013 reports, 0014 webhooks).
APP_ROLE_GRANTS: dict[str, str] = {
    "organizations": "SELECT",
    "memberships": "SELECT",
    "users": "SELECT",
    "workspaces": "SELECT, INSERT, UPDATE",
    "audit_events": "SELECT, INSERT",
    "auth_sessions": "SELECT, INSERT, UPDATE, DELETE",
    "category_definitions": "SELECT, INSERT, UPDATE",
    "sources": "SELECT, INSERT, UPDATE",
    "products": "SELECT, INSERT, UPDATE",
    "product_variants": "SELECT, INSERT, UPDATE",
    "product_listings": "SELECT, INSERT, UPDATE",
    "product_observations": "SELECT, INSERT",
    "evidence_items": "SELECT, INSERT",
    "collection_run_items": "SELECT, INSERT",
    "collection_runs": "SELECT, INSERT, UPDATE",
    "workflow_runs": "SELECT, INSERT, UPDATE",
    "workflow_steps": "SELECT, INSERT, UPDATE",
    "outbox_events": "SELECT, INSERT, UPDATE",
    "scheduler_leases": "SELECT, INSERT, UPDATE",
    "source_capabilities": "SELECT, INSERT, DELETE",
    "competitors": "SELECT, INSERT, UPDATE, DELETE",
    "competitor_category_coverage": "SELECT, INSERT, UPDATE, DELETE",
    "discovery_requests": "SELECT, INSERT, UPDATE, DELETE",
    "product_matches": "SELECT, INSERT, UPDATE, DELETE",
    "alert_rules": "SELECT, INSERT, UPDATE, DELETE",
    "alerts": "SELECT, INSERT, UPDATE, DELETE",
    "alert_deliveries": "SELECT, INSERT, UPDATE, DELETE",
    "notification_preferences": "SELECT, INSERT, UPDATE, DELETE",
    "trend_signals": "SELECT, INSERT, UPDATE, DELETE",
    "feedback_items": "SELECT, INSERT, UPDATE, DELETE",
    "feedback_themes": "SELECT, INSERT, UPDATE, DELETE",
    "opportunities": "SELECT, INSERT, UPDATE, DELETE",
    "opportunity_evidence": "SELECT, INSERT, UPDATE, DELETE",
    "opportunity_settings": "SELECT, INSERT, UPDATE, DELETE",
    "conversations": "SELECT, INSERT, UPDATE, DELETE",
    "conversation_messages": "SELECT, INSERT, UPDATE, DELETE",
    "agent_runs": "SELECT, INSERT, UPDATE, DELETE",
    "workspace_memories": "SELECT, INSERT, UPDATE, DELETE",
    "reports": "SELECT, INSERT, UPDATE, DELETE",
    "source_credentials": "SELECT, INSERT, UPDATE, DELETE",
    "webhook_events": "SELECT, INSERT, UPDATE, DELETE",
}


def apply_app_role_grants(conn: Connection, role: str) -> None:  # psycopg connection
    """Re-assert the exact application-role envelope (idempotent).

    For every table in the public schema: REVOKE ALL, then GRANT exactly the
    privileges from APP_ROLE_GRANTS. Tables absent from the map (e.g.
    alembic_version) end up with no privileges. Also grants schema USAGE.
    Statements are composed with psycopg.sql so the role name can never
    inject SQL; the privilege strings are static values from the map above.
    """
    with conn.cursor() as cur:
        cur.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY 1")
        tables = [row[0] for row in cur.fetchall()]

        cur.execute(
            sql.SQL("GRANT USAGE ON SCHEMA public TO {role}").format(role=sql.Identifier(role))
        )
        for table in tables:
            cur.execute(
                sql.SQL("REVOKE ALL PRIVILEGES ON {table} FROM {role}").format(
                    table=sql.Identifier(table), role=sql.Identifier(role)
                )
            )
            privileges = APP_ROLE_GRANTS.get(table)
            if privileges:
                cur.execute(
                    sql.SQL("GRANT {privileges} ON {table} TO {role}").format(
                        privileges=sql.SQL(privileges),  # noqa: S608 - static map above
                        table=sql.Identifier(table),
                        role=sql.Identifier(role),
                    )
                )
    conn.commit()
    print(f"re-asserted least-privilege grants on {len(tables)} table(s)")
