"""One-command setup doctor: verifies the environment BEFORE anything fails.

The Phase 4 rollout showed the same three confusing moments for every new
operator: alembic failing because the .env still holds the empty template
values, integration tests "skipping" without an explanation, and a bare 404 at
"/" that looked like a broken server. This script turns all of that into ONE
diagnosis you run right after editing .env:

    uv run python scripts/check_setup.py

It checks, in order: the .env file, the two required database URLs, live
connectivity for both (pooled + direct), the application role (exists, NOBYPASSRLS),
the migration head (is the schema current?), the evidence directory (writable?),
and - optionally - Redis. Every failure carries its next-step hint. Exit code is
0 only when every REQUIRED check passed, so it can gate CI or a deploy script.

This script never mutates anything (the evidence probe writes one temporary
file and deletes it). It connects with the configured credentials only.
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]  # the backend/ folder

_OK, _FAIL, _WARN, _SKIP = "ok", "fail", "warn", "skip"
_MARKS = {_OK: "[ OK ]", _FAIL: "[FAIL]", _WARN: "[WARN]", _SKIP: "[SKIP] "}
_ASSIGNMENT = re.compile(r"^[ \t]*(?:export[ \t]+)?MP_[A-Z0-9_]+[ \t]*=")


@dataclass(frozen=True, slots=True)
class Check:
    """One diagnostic result: what was checked, how it went, what to do next."""

    label: str
    status: str
    detail: str = ""


def summarize(checks: list[Check]) -> int:
    """Exit code: 0 when nothing FAILED; warnings and skips are acceptable."""
    return 1 if any(check.status == _FAIL for check in checks) else 0


def env_file_check(backend_root: Path) -> Check:
    path = backend_root / ".env"
    if path.exists():
        return Check(".env file", _OK, str(path))
    return Check(
        ".env file",
        _WARN,
        f"not found at {path} - settings must come from real environment variables",
    )


def env_file_forensics(backend_root: Path) -> Check:
    """Byte-level sanity check of .env: catch encodings that silently yield NOTHING.

    A .env saved as UTF-16 without BOM decodes "successfully" as UTF-8 (NUL bytes
    between every character), parses to no recognizable keys, and the config layer
    would run on pure defaults with no error anywhere. This check names the exact
    problem and the exact fix, even before Settings() is constructed.
    """
    path = backend_root / ".env"
    if not path.is_file():
        return Check(".env content", _SKIP, "no .env file to inspect")
    try:
        raw = path.read_bytes()
    except OSError as exc:
        return Check(".env content", _FAIL, f"unreadable: {exc}")
    if b"\x00" in raw[:4096]:
        bom = raw[:2] in (b"\xff\xfe", b"\xfe\xff")
        flavor = "UTF-16 with BOM" if bom else "UTF-16 without BOM"
        return Check(
            ".env content",
            _FAIL,
            f"saved as {flavor} (NUL bytes detected) - re-save as plain UTF-8 "
            "(Notepad: Save as -> Encoding 'UTF-8'; VS Code: 'Save with Encoding' -> 'UTF-8'); "
            "in the current encoding EVERY value in the file is silently ignored",
        )
    try:
        raw.decode("utf-8")
    except UnicodeDecodeError:
        return Check(".env content", _FAIL, "not valid UTF-8 - re-save the file as UTF-8")
    text = raw.decode("utf-8-sig")
    assignments = [line for line in text.splitlines() if _ASSIGNMENT.match(line)]
    if not assignments:
        # Third failure mode (the one that actually ended the rollout incident):
        # the bytes decode as UTF-8, so "valid UTF-8" would be true and useless -
        # but no key/value survived (a botched encoding conversion garbled the
        # content). Refuse with the one-command rebuild instead.
        return Check(
            ".env content",
            _FAIL,
            "decodes as UTF-8 but contains NO readable MP_ assignments - the file "
            "content is corrupted (every value in it is silently ignored). Rebuild "
            "it in one command; it prompts for your URLs and writes the file "
            "safely: uv run python scripts/make_env.py",
        )
    present = [k for k in ("MP_DATABASE_URL", "MP_DATABASE_DIRECT_URL") if f"{k}=" in text]
    detail = (
        "valid UTF-8; contains: " + ", ".join(present)
        if present
        else ("valid UTF-8 (no database URLs set)")
    )
    return Check(".env content", _OK, detail)


def url_checks(settings: object) -> list[Check]:
    """Are the two required database URLs present (empty template values = missing)?"""
    pooled = getattr(settings, "database_dsn", None)
    direct = getattr(settings, "database_direct_dsn", None)
    return [
        Check(
            "MP_DATABASE_URL (pooled, application role)",
            _OK if pooled else _FAIL,
            "set" if pooled else "missing - required for the API and the integration tests",
        ),
        Check(
            "MP_DATABASE_DIRECT_URL (direct, owner role)",
            _OK if direct else _FAIL,
            "set"
            if direct
            else "missing - required for migrations (alembic) and the role bootstrap",
        ),
    ]


def auth_wiring_check(settings: object) -> Check:
    """Which tenant resolver will the composition root actually wire?

    The v6 incident: MP_ENABLE_DEV_TENANT_HEADER=true (the old .env template made
    it the default) wired the dev header resolver even with a database present,
    so every /auth/me answered 401 while login itself worked. main.py now always
    prefers the session resolver when a database exists, but this check keeps the
    configuration honest: a true flag next to a database URL is reported loudly.
    """
    dev_header = bool(getattr(settings, "enable_dev_tenant_header", False))
    has_db = getattr(settings, "database_dsn", None) is not None
    dual_mode = bool(getattr(settings, "expose_session_token_in_body", False))
    if dev_header and has_db:
        return Check(
            "auth wiring (tenant resolver)",
            _FAIL,
            "MP_ENABLE_DEV_TENANT_HEADER=true WITH a database configured - set it "
            "to false: real session authentication must back all endpoints",
        )
    resolver = "session-backed (cookie + Bearer fallback)" if has_db else "dev header"
    if not has_db and dev_header:
        resolver = "dev header (Phase 1 local tooling - no database configured)"
    extra = "; MP_EXPOSE_SESSION_TOKEN=true (dual-mode)" if dual_mode else ""
    return Check("auth wiring (tenant resolver)", _OK, resolver + extra)


def redis_check(settings: object) -> Check:
    """Redis: OPTIONAL since v9.6 (thread mode). A configured URL is pinged;
    no URL is a perfectly healthy worker in thread mode (no broker needed)."""
    import redis  # local import: only needed when a Redis URL is configured

    dsn = getattr(settings, "redis_dsn", None)
    if dsn is None:
        return Check(
            "MP_REDIS_URL (worker transport)",
            _OK,
            "not set - the worker runs in thread mode (in-process dispatcher + "
            "consumers against PostgreSQL; no broker to poll, no command quota)",
        )
    try:
        client = redis.Redis.from_url(dsn, socket_connect_timeout=5, socket_timeout=5)
        client.ping()
    except Exception as exc:  # noqa: BLE001 - report the cause, do not crash the doctor
        return Check(
            "MP_REDIS_URL (worker transport)",
            _WARN,
            f"configured but unreachable: {str(exc).splitlines()[0]}",
        )
    return Check("MP_REDIS_URL (worker transport)", _OK, "answers to PING")


def analyst_mode_check(settings: object) -> Check:
    """v9.5: which analyst mode will serve — LLM when a key is configured,
    deterministic otherwise. An explicit stub provider WITH a key is the one
    suspicious combination (the key sits idle), so it earns a warn line.
    """
    provider = getattr(settings, "llm_provider", "auto")
    key = bool((getattr(settings, "llm_api_key", "") or "").strip())
    model = getattr(settings, "llm_model", "deterministic-stub")
    if provider == "stub" and key:
        return Check(
            "AI analyst mode",
            _WARN,
            "MP_LLM_PROVIDER=stub with a key set - the key is IGNORED and the "
            "deterministic analyst serves; set MP_LLM_PROVIDER=auto to use it",
        )
    if key:
        return Check(
            "AI analyst mode",
            _OK,
            f"LLM agent active ({'auto->openai_compatible' if provider == 'auto' else provider}, {model})",
        )
    return Check(
        "AI analyst mode",
        _OK,
        "deterministic fallback (no MP_LLM_API_KEY) - paste a key in .env or run "
        "uv run python scripts/configure_llm.py to enable the LLM agent",
    )


def check_postgres(dsn: str, *, what: str) -> Check:
    """One round trip: can this URL actually connect?"""
    import psycopg

    try:
        with psycopg.connect(dsn, connect_timeout=10) as conn:
            conn.execute("SELECT 1")
    except Exception as exc:  # noqa: BLE001 - the first line is the useful part
        return Check(f"connects ({what})", _FAIL, str(exc).splitlines()[0])
    return Check(f"connects ({what})", _OK, "SELECT 1 succeeded")


def check_app_role(dsn: str, role: str) -> Check:
    """The application role must exist and must NEVER have BYPASSRLS (ADR-0022)."""
    import psycopg

    try:
        with psycopg.connect(dsn, connect_timeout=10) as conn:
            row = conn.execute(
                "SELECT rolbypassrls FROM pg_roles WHERE rolname = %s", (role,)
            ).fetchone()
    except Exception as exc:  # noqa: BLE001
        return Check(f"app role {role!r}", _FAIL, str(exc).splitlines()[0])
    if row is None:
        return Check(
            f"app role {role!r}",
            _FAIL,
            "role does not exist - run: uv run python scripts/db/bootstrap_app_role.py",
        )
    if row[0] is True:
        return Check(f"app role {role!r}", _FAIL, "role has BYPASSRLS - tenant isolation is void")
    return Check(f"app role {role!r}", _OK, "exists, NOBYPASSRLS confirmed")


def check_app_table_access(dsn: str, *, what: str) -> Check:
    """Can the APPLICATION role actually read a core table?

    check_app_schema is catalog-only (table existence via to_regclass), so a
    role with NO table grants passed the doctor while the app still failed at
    runtime with 'permission denied for table users'. This check runs a real
    SELECT as the connecting (application) role and names the fix.
    """
    import psycopg

    try:
        with psycopg.connect(dsn, connect_timeout=10) as conn:
            conn.execute("SELECT count(*) FROM public.users").fetchone()
    except psycopg.errors.InsufficientPrivilege:
        return Check(
            f"app role table access ({what})",
            _FAIL,
            "permission denied on core tables - run: "
            "uv run python scripts/db/bootstrap_app_role.py",
        )
    except Exception as exc:  # noqa: BLE001 - the first line is the useful part
        return Check(f"app role table access ({what})", _FAIL, str(exc).splitlines()[0])
    return Check(f"app role table access ({what})", _OK, "SELECT on users succeeded")


def check_app_schema(dsn: str, *, what: str) -> Check:
    """Does the APP-FACING database have the migrated schema?

    Catalog-only (to_regclass): the application role has no SELECT on
    alembic_version, but table metadata is world-readable. This catches the
    case where migrations ran against a DIFFERENT database than the pooled
    URL points at - surfacing later as 'relation "users" does not exist'.
    """
    import psycopg

    try:
        with psycopg.connect(dsn, connect_timeout=10) as conn:
            row = conn.execute(
                "SELECT to_regclass('public.alembic_version'), to_regclass('public.users')"
            ).fetchone()
    except Exception as exc:  # noqa: BLE001
        return Check(f"app-facing schema ({what})", _FAIL, str(exc).splitlines()[0])
    if row is None or row[0] is None or row[1] is None:
        return Check(
            f"app-facing schema ({what})",
            _FAIL,
            "the app-facing database has NO migrated schema - the migrations ran"
            " against a different database than MP_DATABASE_URL points at",
        )
    return Check(f"app-facing schema ({what})", _OK, "alembic_version + users present")


def check_schema_writable(dsn: str, *, what: str) -> Check:
    """Can the migration role create objects in this database's public schema?

    Neon databases created through the console dashboard can be owned by Neon's
    internal 'authenticator' role: the pasted (owner) strings connect fine but
    every CREATE fails, and nothing from our side can repair it. setup.ps1
    probes for this and switches to the branch's default database; this check
    names the problem for standalone doctor runs.
    """
    import psycopg

    try:
        with psycopg.connect(dsn, connect_timeout=10) as conn:
            conn.execute("DROP TABLE IF EXISTS __mp_doctor_probe__")
            conn.execute("CREATE TABLE __mp_doctor_probe__ (id int)")
            conn.execute("DROP TABLE __mp_doctor_probe__")
            conn.commit()
    except Exception as exc:  # noqa: BLE001
        detail = str(exc).splitlines()[0]
        if "permission denied" in detail:
            detail += (
                " - this database is not owned by your role (a Neon dashboard-created"
                " database is owned by Neon's internal role); use the branch's default"
                " database (neondb) in your connection strings"
            )
        return Check(f"public schema writable ({what})", _FAIL, detail)
    return Check(f"public schema writable ({what})", _OK, "CREATE TABLE probe succeeded")


def script_head() -> str | None:
    """The migration head the CODE expects (pure: reads the migrations folder)."""
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    return ScriptDirectory.from_config(cfg).get_current_head()


def migration_checks(dsn: str, *, what: str) -> list[Check]:
    """Is the database schema at the head the code expects? (labelled by which URL was asked)"""
    import psycopg

    head = script_head()
    if head is None:
        return [
            Check(f"applied migration ({what})", _FAIL, "no head revision found in migrations/")
        ]
    try:
        with psycopg.connect(dsn, connect_timeout=10) as conn:
            rows = conn.execute("SELECT version_num FROM alembic_version").fetchall()
    except Exception as exc:  # noqa: BLE001
        detail = str(exc).splitlines()[0]
        if "does not exist" in detail:
            return [
                Check(
                    f"applied migration ({what})",
                    _FAIL,
                    "no alembic_version table - run: uv run alembic upgrade head",
                )
            ]
        return [Check(f"applied migration ({what})", _FAIL, detail)]
    if not rows:
        return [
            Check(
                f"applied migration ({what})",
                _FAIL,
                "alembic_version is empty - run alembic upgrade head",
            )
        ]
    applied = rows[0][0]
    if len(rows) > 1:
        return [
            Check(
                f"applied migration ({what})",
                _FAIL,
                f"multiple heads in the database: {rows}",
            )
        ]
    if applied != head:
        return [
            Check(
                f"applied migration ({what})",
                _FAIL,
                f"database is at {applied}, code expects {head} - run: uv run alembic upgrade head",
            )
        ]
    return [Check(f"applied migration ({what})", _OK, f"database is at {applied} (head)")]


def evidence_dir_check(evidence_dir: str) -> Check:
    """Can the process actually write the evidence files it promises to store?"""
    try:
        path = Path(evidence_dir)
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".write_probe"
        probe.write_bytes(b"probe")
        probe.unlink()
    except Exception as exc:  # noqa: BLE001
        return Check(
            f"evidence dir ({evidence_dir!r})",
            _FAIL,
            f"not writable: {str(exc).splitlines()[0]} - check MP_EVIDENCE_DIR / permissions",
        )
    return Check(f"evidence dir ({evidence_dir!r})", _OK, "created/writable")


def run_all() -> list[Check]:
    """Build every check; connection checks only run when their URL is present."""
    from marketpulse.config import Settings

    checks: list[Check] = [env_file_check(ROOT), env_file_forensics(ROOT)]
    try:
        settings = Settings()
    except Exception as exc:  # noqa: BLE001 - a broken config IS the diagnosis
        return checks + [Check("settings load", _FAIL, str(exc).splitlines()[0])]
    checks += url_checks(settings)
    checks.append(evidence_dir_check(settings.evidence_dir))
    checks.append(auth_wiring_check(settings))

    pooled, direct = settings.database_dsn, settings.database_direct_dsn
    head = script_head()
    if head is not None:
        checks.append(Check("migration head (code expects)", _OK, head))
    else:
        checks.append(Check("migration head", _FAIL, "no head revision found in migrations/"))
    # The API talks to the POOLED url, so the POOLED database's schema is what the
    # product actually sees - verify it holds the migrated tables (catalog-only;
    # the app role has no SELECT on alembic_version). A pooled/direct pair
    # pointing at different databases must fail the doctor, not surface later as
    # a login-time 'relation "users" does not exist'.
    if pooled is not None:
        checks.append(check_postgres(pooled, what="pooled / application role"))
        checks.append(check_app_schema(pooled, what="pooled / application role"))
        checks.append(check_app_table_access(pooled, what="pooled / application role"))
    if direct is not None:
        checks.append(check_postgres(direct, what="direct / owner"))
        checks.append(check_app_role(direct, settings.db_app_role))
        checks.append(check_schema_writable(direct, what="direct / owner"))
        checks += migration_checks(direct, what="direct / owner")
    checks.append(redis_check(settings))
    checks.append(analyst_mode_check(settings))
    return checks


def main() -> int:
    print("MarketPulse AI setup doctor")
    print("-" * 72)
    checks = run_all()
    for check in checks:
        detail = f" - {check.detail}" if check.detail else ""
        print(f"{_MARKS[check.status]} {check.label}{detail}")
    print("-" * 72)
    failed = [c for c in checks if c.status == _FAIL]
    if failed:
        print(f"{len(failed)} required check(s) failed. Fix the items above and re-run:")
        print("    uv run python scripts/check_setup.py")
        return 1
    print("All required checks passed. Next: uv run alembic upgrade head (if not current),")
    print("then uv run pytest -m integration for the real-database exit gate.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
