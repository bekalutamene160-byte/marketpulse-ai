"""Auth-backed tenant context resolver (Phase 2, replaces ADR-0024's header resolver).

Implements the SAME ``TenantContextResolver`` port as the dev header resolver, but
derives the context from the server-side session instead of trusting the client:
``Authorization: Bearer`` header OR ``mp_session`` cookie (header wins when both
are present - it can only exist when the SPA deliberately attached it) ->
``auth_sessions`` row (by token digest, expiry-checked) -> user must be active ->
``TenantContext(active_org, user)``.

The cookie is the primary transport (HttpOnly + SameSite + CSRF-bound); the Bearer
fallback exists for browsers whose jar cannot hold a session at all (v6 dual-mode;
the token reaches the SPA only where MP_EXPOSE_SESSION_TOKEN is enabled, which
staging/production refuse).

Any failure (no token, unknown token, expired, disabled user, no active
organization) resolves to ``None``, which ``TenantContextService`` turns into a
uniform 401 — the same fail-closed contract as Phase 1, now backed by real
authentication. The dev header resolver remains available for local/test tooling
behind the explicit ``MP_ENABLE_DEV_TENANT_HEADER`` flag; the composition root wires
THIS resolver whenever a database is configured and the dev flag is off.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping

from sqlalchemy.orm import Session, sessionmaker

from marketpulse.application.ports.auth import SessionStore, UserAccountReader
from marketpulse.application.services.auth import resolve_session
from marketpulse.core.clock import Clock
from marketpulse.core.cookies import SESSION_COOKIE, parse_cookie_header
from marketpulse.core.tenancy import TenantContext
from marketpulse.infrastructure.db.auth import (
    SqlAlchemySessionStore,
    SqlAlchemyUserAccountReader,
)
from marketpulse.infrastructure.db.session import DatabaseSessionManager

logger = logging.getLogger("marketpulse.tenancy")


def _cookie_header(headers: Mapping[str, str]) -> str:
    """Case-insensitive lookup of the raw Cookie header (Starlette lowercases keys)."""
    if "cookie" in headers:
        return headers["cookie"]
    if "Cookie" in headers:
        return headers["Cookie"]
    return ""


def _bearer_header(headers: Mapping[str, str]) -> str:
    """Case-insensitive lookup of ``Authorization: Bearer <token>`` (may be '')."""
    value = headers.get("authorization")
    if value is None:
        value = headers.get("Authorization", "")
    if value.lower().startswith("bearer "):
        return value[7:].strip()
    return ""


class SessionTenantContextResolver:
    """Resolves the acting tenant from the Bearer header or ``mp_session`` cookie."""

    def __init__(self, session_factory: sessionmaker[Session], clock: Clock) -> None:
        self._session_factory = session_factory
        self._clock = clock

    def resolve(self, headers: Mapping[str, str]) -> TenantContext | None:
        token = _bearer_header(headers)
        via_header = bool(token)
        if not token:
            token = parse_cookie_header(_cookie_header(headers)).get(SESSION_COOKIE, "")
        if not token:
            # Distinguishing this from "session not found" is deliberate: a request
            # with NEITHER a Bearer token NOR a session cookie fails in microseconds
            # (no database access), which is the signature of a browser-side problem
            # (blocked cookies AND a missing Authorization header) rather than a
            # bad session.
            logger.info(
                "session resolver: no session token on the request - neither an"
                " Authorization header nor a %s cookie was sent",
                SESSION_COOKIE,
            )
            return None
        # A short dedicated read: auth_sessions/users are global tables, so this
        # session deliberately sets NO tenant GUC (there is nothing to set yet).
        with self._session_factory() as session, session.begin():
            resolution = resolve_session(
                sessions=self._store(session),
                users=self._users_reader(session),
                session_token=token,
                clock=self._clock,
            )
            if resolution is None:
                logger.info(
                    "session resolver: session token not found, expired, or user"
                    " inactive - the client presented a %s the store rejects",
                    "Bearer token" if via_header else "cookie",
                )
                return None
            if resolution.session.organization_id is None:
                # No active organization (e.g. the last membership vanished): fail
                # closed rather than act tenant-less.
                return None
            return TenantContext(
                organization_id=resolution.session.organization_id,
                user_id=resolution.session.user_id,
            )

    def _store(self, session: Session) -> SessionStore:
        return SqlAlchemySessionStore(session)

    def _users_reader(self, session: Session) -> UserAccountReader:
        return SqlAlchemyUserAccountReader(session)


def build_session_resolver(
    manager: DatabaseSessionManager, clock: Clock
) -> SessionTenantContextResolver:
    """Composition-root convenience: resolver over the application-role manager."""
    return SessionTenantContextResolver(manager.session_factory, clock)
