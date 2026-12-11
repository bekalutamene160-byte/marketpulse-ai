"""check_env — ONE command that tests every external dependency for real.

The owner asked "tell me if there is something I should do that you can't do".
This script IS that answer machine-checked: it runs from the OWNER'S machine
(where the real network, the real keys and the real ISP live) and prints a
PASS/FAIL line with the exact next action for everything the authoring sandbox
cannot verify:

    cd backend
    uv run python scripts/check_env.py

Sections: config -> LLM provider (Groq) -> PostgreSQL (owner + app roles) ->
Redis -> discovery engines (ddgs + each free API) -> page scraping (plain +
Playwright). Every check is bounded and never raises; the exit code is 0 when
the CORE (DB + Redis) is healthy, 1 otherwise — discovery/LLM checks are
advisory so a missing optional key still exits 0 with clear advice.
"""

from __future__ import annotations

import json
import socket
import sys
import time

sys.path.insert(0, "src")

from marketpulse.config import Settings  # noqa: E402
from marketpulse.infrastructure.discovery.base import USER_AGENT  # noqa: E402

RESULTS: list[tuple[str, str, str]] = []  # (check, verdict, detail)


def record(check: str, ok: bool, detail: str, *, core: bool = False) -> None:
    verdict = "PASS" if ok else ("FAIL" if core else "WARN")
    RESULTS.append((check, verdict, detail))
    print(f"[{verdict}] {check}: {detail}")


def _http_json(
    url: str, *, headers: dict[str, str] | None = None, timeout: float = 12.0
) -> tuple[int, str]:
    """Probes run on httpx — the SAME client family the app uses (the OpenAI
    SDK and pydantic-ai are httpx-based). The previous urllib-based probe got
    Cloudflare error 1010 (client-signature ban) from Groq even when the app
    itself connected fine, i.e. the probe reported a failure the app does not
    have. httpx never raises for HTTP status codes — callers handle them."""
    import httpx

    merged = {"User-Agent": USER_AGENT, "Accept": "*/*"}
    if headers:
        merged.update(headers)
    with httpx.Client(timeout=timeout, headers=merged, follow_redirects=True) as client:
        response = client.get(url)
        return response.status_code, response.text


def check_config(settings: Settings) -> None:
    print("\n== configuration ==")
    record(
        "LLM provider",
        settings.llm_provider != "stub",
        (
            f"provider={settings.llm_provider} model={settings.llm_model}"
            + (
                ""
                if settings.llm_api_key
                else " (NO KEY — the Analyst runs the deterministic fallback)"
            )
        ),
    )
    if settings.database_url is not None:
        dsn_value = settings.database_url.get_secret_value()
        host = dsn_value.split("@")[1].split("/")[0] if "@" in dsn_value else "?"
        record("PostgreSQL URL", True, f"host={host}")
    else:
        record("PostgreSQL URL", False, "MP_DATABASE_URL is not set", core=True)
    record("Redis URL", settings.redis_url is not None, "set" if settings.redis_url else "not set")


def check_llm(settings: Settings) -> None:
    print("\n== LLM provider (Groq) ==")
    if settings.llm_provider != "openai_compatible" or not settings.llm_api_key:
        record(
            "Groq reachability",
            True,
            "skipped: provider is not openai_compatible or key missing (deterministic analyst is active, honestly labeled)",
        )
        return
    headers = {
        "Authorization": f"Bearer {settings.llm_api_key}",
        "Content-Type": "application/json",
    }
    base = (settings.llm_base_url or "https://api.groq.com/openai/v1").rstrip("/")
    try:
        status, body = _http_json(f"{base}/models", headers=headers)
        if status == 200:
            models = [m.get("id") for m in json.loads(body).get("data", [])][:6]
            record("Groq auth + models list", True, f"HTTP 200, models: {models}")
        else:
            hint = " — check the key"
            if "1010" in body:
                hint = " — Cloudflare blocked the client's signature; if this persists, update httpx (uv lock --upgrade) and retry from a normal home network"
            record("Groq auth + models list", False, f"HTTP {status}: {body[:200]}{hint}")
    except Exception as exc:  # noqa: BLE001
        record(
            "Groq reachability",
            False,
            f"{type(exc).__name__}: {str(exc)[:140]} — check DNS/VPN/firewall",
        )
        return
    # the EXACT payload shape the app sends (tool calling + strict JSON), so a
    # 400 here reproduces the Analyst failure with the provider's own body.
    payload = {
        "model": settings.llm_model,
        "messages": [
            {"role": "system", "content": "You are a test agent. Reply with JSON."},
            {"role": "user", "content": 'Reply with {"answer": "ok"}'},
        ],
        "tools": [
            {
                "type": "function",
                "function": {
                    "name": "search_web",
                    "description": "Read-only lookup: search_web (args: query)",
                    "parameters": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {"query": {"default": "", "type": "string"}},
                    },
                },
            }
        ],
        "tool_choice": "auto",
        "response_format": {"type": "json_object"},
        "max_completion_tokens": 200,
    }
    try:
        import httpx

        with httpx.Client(timeout=30, headers=headers) as client:
            response = client.post(f"{base}/chat/completions", json=payload)
        if response.status_code == 200:
            record(
                "Groq chat + tools + JSON mode", True, "HTTP 200 — the Analyst payload shape works"
            )
        elif response.status_code == 429:
            record(
                "Groq chat + tools + JSON mode",
                False,
                f"HTTP 429 (free-tier limit): {response.text[:300]} — wait a minute, or reduce concurrent analyst tabs",
            )
        else:
            record(
                "Groq chat + tools + JSON mode",
                False,
                f"HTTP {response.status_code}: {response.text[:300]}",
            )
    except Exception as exc:  # noqa: BLE001
        record("Groq chat + tools + JSON mode", False, f"{type(exc).__name__}: {str(exc)[:140]}")


def check_database(settings: Settings) -> None:
    print("\n== PostgreSQL ==")
    for label, secret in (
        ("owner role (MP_DATABASE_URL)", settings.database_url),
        ("direct (MP_DATABASE_DIRECT_URL)", settings.database_direct_url or settings.database_url),
    ):
        dsn = secret.get_secret_value() if secret is not None else None
        if not dsn:
            record(label, False, "not set", core=True)
            continue
        host = dsn.split("@")[1].split("/")[0] if "@" in dsn else "?"
        started = time.monotonic()
        try:
            import psycopg

            with psycopg.connect(dsn, connect_timeout=10) as conn:
                conn.execute("SELECT 1")
            record(
                label, True, f"connected to {host} in {(time.monotonic() - started) * 1000:.0f} ms"
            )
        except Exception as exc:  # noqa: BLE001
            detail = f"{type(exc).__name__}: {str(exc)[:150]}"
            try:
                infos = socket.getaddrinfo(
                    host.split("-pooler")[0] if "-pooler" in host else host, 5432
                )
                families = {i[0] for i in infos}
                detail += f" | DNS resolves families: {sorted(families)}"
            except Exception:  # noqa: BLE001
                detail += " | DNS resolution FAILED (check the network / try another DNS)"
            record(label, False, detail, core=True)


def check_redis(settings: Settings) -> None:
    print("\n== Redis (Upstash) ==")
    if not settings.redis_url:
        record("Redis", False, "MP_REDIS_URL not set", core=True)
        return
    started = time.monotonic()
    try:
        import redis

        client = redis.Redis.from_url(
            settings.redis_url.get_secret_value(), socket_connect_timeout=8
        )
        assert client.ping() is True
        record("Redis ping", True, f"up in {(time.monotonic() - started) * 1000:.0f} ms")
    except Exception as exc:  # noqa: BLE001
        record("Redis ping", False, f"{type(exc).__name__}: {str(exc)[:150]}", core=True)


def check_discovery(settings: Settings) -> None:
    print("\n== discovery engines ==")
    try:
        from ddgs import DDGS

        engines = settings.discovery_ddgs_engines
        started = time.monotonic()
        results = DDGS().text(
            "laptop price monitor", max_results=4, backend=engines, region=settings.discovery_region
        )
        record(
            f"ddgs web engines ({engines})",
            len(results) > 0,
            f"{len(results)} result(s) in {(time.monotonic() - started) * 1000:.0f} ms; first: {str(results[0].get('href'))[:70] if results else '-'}",
        )
    except Exception as exc:  # noqa: BLE001
        record(
            "ddgs web search",
            False,
            f"{type(exc).__name__}: {str(exc)[:140]} — try other engines via MP_DISCOVERY_DDGS_ENGINES (working engines in ddgs 9.16.1: yahoo, brave, duckduckgo, mojeek, startpage — google/bing/yandex ship disabled upstream)",
        )
    probes = {
        "Google News RSS": "https://news.google.com/rss/search?q=laptop&hl=en-US&gl=US&ceid=US:en",
        "Reddit search": "https://www.reddit.com/search.json?q=laptop&limit=3&sort=relevance",
        "Hacker News (Algolia)": "https://hn.algolia.com/api/v1/search?query=laptop&tags=comment&hitsPerPage=3",
        "GDELT": "https://api.gdeltproject.org/api/v2/doc/doc?query=laptop&mode=timelinevol&timespan=1m&format=json&maxrecords=10",
    }
    for name, url in probes.items():
        started = time.monotonic()
        try:
            status, _ = _http_json(url, timeout=10)
            note = ""
            if status in (403, 429):
                note = " — datacenter/VPN IPs are frequently blocked; from a home network this usually passes"
            elif status != 200:
                note = " — check the network"
            record(
                f"{name}",
                status == 200,
                f"HTTP {status} in {(time.monotonic() - started) * 1000:.0f} ms{note}",
            )
        except Exception as exc:  # noqa: BLE001
            record(f"{name}", False, f"{type(exc).__name__}: {str(exc)[:120]}")


def check_scraping(settings: Settings) -> None:
    print("\n== real-page scraping ==")
    from marketpulse.infrastructure.discovery.scraper import fetch_page_smart

    renderer = settings.discovery_renderer
    try:
        import playwright  # noqa: F401

        record("Playwright package", True, "installed (JS-rendered pages available)")
    except ImportError:
        record(
            "Playwright package",
            False,
            "not installed — enable with: uv sync --extra scraper && uv run playwright install chromium",
        )
    started = time.monotonic()
    snapshot = fetch_page_smart("https://books.toscrape.com/", renderer=renderer)
    record(
        "Plain-page scrape (control)",
        snapshot.error is None and bool(snapshot.title),
        f"renderer={snapshot.renderer}, title='{snapshot.title[:50]}', prices={list(snapshot.prices)[:2]}",
    )
    started = time.monotonic()
    jiji = fetch_page_smart(
        "https://jiji.com.et/addis-ababa/mobile-phones", renderer=renderer, timeout_seconds=20
    )
    blocked = (
        jiji.error is not None
        or "cloudflare" in jiji.title.lower()
        or "blocked" in jiji.excerpt.lower()
        or "attention required" in jiji.title.lower()
    )
    if blocked:
        detail = jiji.error or f"fetched a block page ('{jiji.title[:40]}')"
        record(
            "Marketplace scrape (Jiji Ethiopia)",
            False,
            f"{detail[:120]} — if this is Cloudflare: it blocks datacenter/VPN IPs; from a normal home network the browser fetch usually passes. Search-snippet data always works regardless.",
        )
    else:
        record(
            "Marketplace scrape (Jiji Ethiopia)",
            bool(jiji.title),
            f"renderer={jiji.renderer} in {(time.monotonic() - started) * 1000:.0f} ms, title='{jiji.title[:50]}', prices={list(jiji.prices)[:3]}",
        )


def main() -> int:
    settings = Settings(_env_file=".env", environment="local")
    check_config(settings)
    check_llm(settings)
    check_database(settings)
    check_redis(settings)
    check_discovery(settings)
    check_scraping(settings)
    print("\n== summary ==")
    core_failed = [r for r in RESULTS if r[1] == "FAIL"]
    if core_failed:
        print(f"CORE FAILURES ({len(core_failed)}): " + "; ".join(f"{r[0]}" for r in core_failed))
        print("The app will run degraded until the FAIL lines above are fixed.")
        return 1
    print(
        "Core systems (DB + Redis) healthy. WARN lines above are advisory with their own next actions."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
