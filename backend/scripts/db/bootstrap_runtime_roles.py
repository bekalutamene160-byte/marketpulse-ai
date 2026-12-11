"""Create the narrow API runtime roles using the migration/owner connection.

Required configuration (never put the owner URL in the API service environment):
  MP_DATABASE_DIRECT_URL       owner connection, migration job only
  MP_DATABASE_PROVISION_URL    marketpulse_provisioner URL with its password
  MP_DATABASE_WEBHOOK_URL      marketpulse_webhook URL with its password

Run before ``alembic upgrade head`` so migration 0015 can grant the roles their
least-privilege access. Safe to rerun; it reasserts NOBYPASSRLS and role passwords.
"""

from __future__ import annotations

import sys

import psycopg
from psycopg import sql
from sqlalchemy.engine import make_url

from marketpulse.config import Settings

EXPECTED = {
    "provision": "marketpulse_provisioner",
    "webhook": "marketpulse_webhook",
}


def _role_credentials(
    raw_url: str | None, expected_role: str, setting_name: str
) -> tuple[str, str]:
    if not raw_url:
        raise ValueError(f"{setting_name} is required")
    parsed = make_url(raw_url)
    if parsed.username != expected_role or not parsed.password:
        raise ValueError(f"runtime URL must authenticate as {expected_role}")
    return parsed.username, parsed.password


def main() -> int:
    settings = Settings()
    owner_dsn = settings.database_direct_dsn
    if owner_dsn is None:
        print("ERROR: MP_DATABASE_DIRECT_URL is required for role bootstrap.", file=sys.stderr)
        return 2
    try:
        credentials = (
            _role_credentials(
                settings.database_provision_dsn, EXPECTED["provision"], "MP_DATABASE_PROVISION_URL"
            ),
            _role_credentials(
                settings.database_webhook_dsn, EXPECTED["webhook"], "MP_DATABASE_WEBHOOK_URL"
            ),
        )
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    with psycopg.connect(owner_dsn) as conn:
        with conn.cursor() as cur:
            for role, password in credentials:
                cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,))
                exists = cur.fetchone() is not None
                statement = sql.SQL(
                    "{action} ROLE {role} WITH LOGIN NOSUPERUSER NOCREATEDB "
                    "NOCREATEROLE NOINHERIT NOBYPASSRLS PASSWORD {password}"
                ).format(
                    action=sql.SQL("ALTER" if exists else "CREATE"),
                    role=sql.Identifier(role),
                    password=sql.Literal(password),
                )
                cur.execute(statement)
                # A runtime login must not inherit or SET ROLE into any broader
                # database role. These two service roles have no memberships.
                cur.execute(
                    "SELECT parent.rolname FROM pg_auth_members AS membership "
                    "JOIN pg_roles AS parent ON parent.oid = membership.roleid "
                    "JOIN pg_roles AS member ON member.oid = membership.member "
                    "WHERE member.rolname = %s",
                    (role,),
                )
                for (parent_role,) in cur.fetchall():
                    cur.execute(
                        sql.SQL("REVOKE {} FROM {}").format(
                            sql.Identifier(parent_role), sql.Identifier(role)
                        )
                    )
                print(
                    f"OK: {'updated' if exists else 'created'} {role} (NOBYPASSRLS, no memberships)"
                )
        conn.commit()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
