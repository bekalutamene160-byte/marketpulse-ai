"""Probe whether a Postgres URL's role can create tables in the target database.

Prints ONE JSON line on stdout:
  {"ok": true}                        - the role can create tables here
  {"ok": false, "switch_to": "<db>"}  - not writable here, but a candidate db works
  {"ok": false, "reason": "..."}      - not writable anywhere probed

Usage:
    uv run python scripts/db/probe_schema.py <direct-url> [candidate-db ...]

Candidates reuse the URL's userinfo/host/query and change only the database.
Neon databases created through the console dashboard can be owned by Neon's
internal 'authenticator' role - the connection strings succeed but every CREATE
fails, and nothing can repair that from the client side. setup.ps1 uses this
probe to switch both URLs to the branch's default database automatically.
"""

from __future__ import annotations

import json
import re
import sys

import psycopg

# postgresql://user:password@host/db?query  ->  (head, db, query)
_URL_RE = re.compile(r"^(postgresql://[^/@]+@[^/]+/)([^?/\s]+)(\?.*)?$")


def probe(url: str) -> str | None:
    """None = the role can create tables; otherwise a one-line error string."""
    try:
        with psycopg.connect(url, connect_timeout=15) as conn:
            conn.execute("DROP TABLE IF EXISTS __mp_setup_probe__")
            conn.execute("CREATE TABLE __mp_setup_probe__ (id int)")
            conn.execute("DROP TABLE __mp_setup_probe__")
            conn.commit()
    except Exception as exc:  # noqa: BLE001 - the first line is the useful part
        return str(exc).splitlines()[0]
    return None


def main() -> int:
    if len(sys.argv) < 2:
        print(json.dumps({"ok": False, "reason": "usage: probe_schema.py <url> [candidates...]"}))
        return 2
    match = _URL_RE.match(sys.argv[1])
    if not match:
        print(
            json.dumps(
                {"ok": False, "reason": "URL does not parse as postgresql://user:pw@host/db"}
            )
        )
        return 2
    head, _db, tail = match.groups()

    err = probe(sys.argv[1])
    if err is None:
        print(json.dumps({"ok": True}))
        return 0

    for candidate in sys.argv[2:]:
        if probe(f"{head}{candidate}{tail}") is None:
            print(json.dumps({"ok": False, "switch_to": candidate}))
            return 0

    print(json.dumps({"ok": False, "reason": err}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
