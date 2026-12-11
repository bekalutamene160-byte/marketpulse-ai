"""Shared fixtures for integration tests.

The schema is migrated once per integration session (idempotent: ``alembic upgrade
head`` is a no-op when already at head). Every test that needs the database depends
on ``migrated_schema``; if no database URL is configured, the fixture skips and the
whole integration suite is deselected, exactly like Phase 0's connectivity tests.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config

from marketpulse.config import Settings

ROOT = Path(__file__).resolve().parents[2]
ALEMBIC_INI = ROOT / "alembic.ini"
MIGRATIONS = ROOT / "migrations"


@pytest.fixture(scope="session")
def integration_settings() -> Settings:
    return Settings()


@pytest.fixture(scope="session")
def migrated_schema(integration_settings: Settings) -> str:
    """Apply the migration head against the direct URL; yield the DSN for tests."""
    dsn = integration_settings.database_direct_dsn or integration_settings.database_dsn
    if dsn is None:
        pytest.skip("MP_DATABASE_DIRECT_URL (or MP_DATABASE_URL) is not set")
    cfg = Config(str(ALEMBIC_INI))
    cfg.set_main_option("script_location", str(MIGRATIONS))
    cfg.set_main_option("sqlalchemy.url", dsn)
    # Idempotent: a no-op when already at head.
    command.upgrade(cfg, "head")
    yield dsn
    # The schema is left in place; the owner resets the database between runs.


@pytest.fixture
def app_role_dsn(integration_settings: Settings) -> str:
    """The pooled application-role DSN; skip if not configured."""
    dsn = integration_settings.database_dsn
    if dsn is None:
        pytest.skip("MP_DATABASE_URL (application role, pooled) is not set")
    return dsn


# ---------------------------------------------------------------------------
# Transient-network resilience for the live suite (v4).
#
# The integration gate talks to real Neon/Upstash over the public internet.
# A short local network blip (Windows "getaddrinfo failed", "Network is
# unreachable", ...) used to fail exactly one test and thereby the whole
# setup gate, even though every other test reconnected fine a minute later.
# Two layers of defense:
#   1. pyproject addopts rerun transient-looking failures up to 2 times
#      (pytest-rerunfailures): a rerun re-provisions a fresh tenant and
#      reconnects, so the test gets a clean attempt.
#   2. This hook: if the test BODY passed and only TEARDOWN (row cleanup)
#      hit a transient network error, the outcome is downgraded to passed
#      with a loud warning. Leftover tenant rows are harmless in the dev
#      database (unique random slugs) and the owner can delete them.
_TRANSIENT_NET_RE = re.compile(
    r"getaddrinfo failed|Network is unreachable|connection timeout expired|"
    r"server closed the connection unexpectedly|Connection refused|"
    r"connection timed out|Could not connect to address",
    re.IGNORECASE,
)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):
    rep = yield
    if (
        rep.when == "teardown"
        and rep.outcome in ("error", "failed")
        and rep.longrepr is not None
        and _TRANSIENT_NET_RE.search(str(rep.longrepr))
    ):
        print(
            f"\n[warn] transient network error during teardown of {item.nodeid};"
            " cleanup may have left tenant rows - harmless for the dev database."
        )
        rep.outcome = "passed"
    return rep
