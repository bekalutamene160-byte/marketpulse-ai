"""Cookie and CSRF constants shared by the API layer and the session resolver.

Pure constants and helpers with no framework imports, so both ``infrastructure``
(the resolver that READS the cookie) and ``api`` (the routers that SET and CLEAR it)
can depend on them without importing each other (blueprint 5.4 dependency direction).

The session cookie value is an opaque random token; only its SHA-256 hex digest is
stored in ``auth_sessions`` (migration 0002). The CSRF token uses the same shape and
is bound to the session row via ``csrf_token_hash``; the browser holds it in a
readable cookie so the single-page app can echo it back in the ``X-CSRF-Token``
header on every authenticated state change (blueprint 15.1).
"""

from __future__ import annotations

import hashlib
import hmac

SESSION_COOKIE = "mp_session"
CSRF_COOKIE = "mp_csrf"
CSRF_HEADER = "X-CSRF-Token"

#: SHA-256 produces 64 hex characters; the column is VARCHAR(64) to match exactly.
TOKEN_HASH_LENGTH = 64


def hash_token(token: str) -> str:
    """SHA-256 hex digest of a token. Deterministic so lookups can use the hash."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def token_hashes_match(presented_token: str, stored_hash: str) -> bool:
    """Constant-time comparison of sha256(presented) against the stored digest.

    A plain ``==`` on digests would leak timing information about the stored value;
    ``hmac.compare_digest`` is the standard constant-time string comparison.
    """
    return hmac.compare_digest(hash_token(presented_token), stored_hash)


def parse_cookie_header(cookie_header: str) -> dict[str, str]:
    """Parse a raw ``Cookie: a=b; c=d`` header into a plain dict.

    Hand-rolled instead of ``http.cookies.SimpleCookie`` on purpose. The stdlib
    parser is all-or-nothing per chunk: the FIRST pair it cannot digest makes it
    stop, silently dropping every cookie AFTER it. A single malformed leftover in
    the browser's jar (e.g. ``weird=[object Object]`` or a bare ``fragment`` with
    no ``=``) therefore hides the session cookie too, and every authenticated
    endpoint starts answering 401 while the user is actually logged in (observed
    live: ``/auth/me`` 401 in ~3 ms with zero database access). Splitting
    manually keeps every well-formed pair and skips only the broken ones.
    """
    cookies: dict[str, str] = {}
    for pair in cookie_header.split(";"):
        pair = pair.strip()
        if not pair:
            continue  # empty chunk (e.g. trailing or doubled ';')
        name, sep, value = pair.partition("=")
        name = name.strip()
        if not sep or not name:
            continue  # no '=' or an empty name: malformed, skip it, keep the rest
        value = value.strip()
        if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
            value = value[1:-1]  # browsers quote values sometimes; unwrap them
        cookies[name] = value
    return cookies


__all__ = [
    "CSRF_COOKIE",
    "CSRF_HEADER",
    "SESSION_COOKIE",
    "TOKEN_HASH_LENGTH",
    "hash_token",
    "parse_cookie_header",
    "token_hashes_match",
]
