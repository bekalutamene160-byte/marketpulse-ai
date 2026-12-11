"""Redis URL tuning for long-lived Dramatiq worker connections.

The worker talks to managed Redis over TLS. Explicit socket timeouts and
periodic health checks prevent a stale/idle connection from surfacing only as
an opaque consumer-thread timeout after several minutes.
"""

from __future__ import annotations

from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


def with_worker_connection_options(
    url: str,
    *,
    socket_timeout: int = 30,
    socket_connect_timeout: int = 10,
    health_check_interval: int = 30,
) -> str:
    """Add redis-py connection options without overwriting explicit URL values."""
    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    query.setdefault("socket_timeout", str(socket_timeout))
    query.setdefault("socket_connect_timeout", str(socket_connect_timeout))
    query.setdefault("health_check_interval", str(health_check_interval))
    query.setdefault("socket_keepalive", "true")
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))
