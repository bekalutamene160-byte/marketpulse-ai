"""Rebuild the backend .env from a few pasted values - one command, no editor.

This script writes a complete local .env, including optional LLM settings.
It uses getpass for API keys and writes plain UTF-8. Re-running it replaces the
file, so it prompts for every supported setting rather than silently dropping
LLM configuration.

    uv run python scripts/make_env.py

It prompts for the four values, validates their shape, strips the wrapping
quotes that clipboard copies of redis:// URLs usually carry, and writes .env
as plain UTF-8 (no BOM) with LF endings - the exact format python-dotenv
reads reliably. The app-role password is read with getpass (not echoed, not
kept in console scrollback) and no secret is ever printed back. Re-running
the command simply rebuilds the file.
"""

from __future__ import annotations

import getpass
import sys
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]  # the backend/ folder
ENV_PATH = ROOT / ".env"

_DB_PREFIXES = ("postgresql://", "postgres://")
_REDIS_PREFIXES = ("redis://", "rediss://")

TEMPLATE = """\
MP_ENVIRONMENT=local
MP_LOG_LEVEL=INFO
MP_LOG_JSON=false

MP_DB_APP_ROLE=marketpulse_app
MP_DB_APP_PASSWORD={app_pw}

MP_REDIS_URL="{redis}"

MP_PROBE_TIMEOUT_SECONDS=10
# Real session authentication for local too - the dev header resolver below is for
# the pre-database Phase 1 shape only and MUST NOT bypass auth when a DB is set.
MP_ENABLE_DEV_TENANT_HEADER=false
# v6 dual-mode: login/register also return the session token so the SPA works even
# when the browser jar cannot hold the HttpOnly cookie. Local only; the Settings
# validator refuses this flag in staging/production.
MP_EXPOSE_SESSION_TOKEN=true
MP_CORS_ORIGINS=["http://localhost:5173","http://127.0.0.1:5173"]

MP_DATABASE_DIRECT_URL={direct}
MP_DATABASE_URL={pooled}

# AI Analyst: leave provider as stub for deterministic-only mode.
MP_LLM_PROVIDER={llm_provider}
MP_LLM_MODEL={llm_model}
MP_LLM_BASE_URL={llm_base_url}
MP_LLM_API_KEY={llm_api_key}
MP_ANALYST_DAILY_RUN_QUOTA=200

MP_EVIDENCE_DIR=data/evidence
MP_IMPORT_MAX_UPLOAD_MB=5
MP_IMPORT_MAX_ROWS=5000
"""


def clean(value: str) -> str:
    """Trim whitespace and the wrapping quotes clipboard copies tend to carry."""
    return value.strip().strip('"').strip("'").strip()


def db_url_error(value: str) -> str | None:
    """Shape check for a Neon connection string; None means acceptable."""
    if not value:
        return "the URL is required - copy it from the Neon dashboard (Connection Details)"
    if not value.startswith(_DB_PREFIXES):
        return "it must start with postgresql://"
    if "@" not in value:
        return "it is missing the host part (there is no '@' in it)"
    if "sslmode=" not in value:
        return (
            "it has no sslmode= parameter - copy the FULL URL from Neon "
            "(it ends in ?sslmode=require...)"
        )
    return None


def redis_url_error(value: str) -> str | None:
    """Redis is optional until Phase 5; when given it must look like a redis URL."""
    if not value:
        return None
    if not value.startswith(_REDIS_PREFIXES):
        return "a Redis URL must start with redis:// or rediss:// (TLS)"
    return None


def build_content(
    direct: str,
    pooled: str,
    app_pw: str,
    redis: str,
    llm_provider: str = "auto",
    llm_model: str = "openai/gpt-oss-120b",
    llm_base_url: str = "https://api.groq.com/openai/v1",
    llm_api_key: str = "",
) -> str:
    """The full .env text, including the optional LLM provider configuration."""
    return TEMPLATE.format(
        direct=direct,
        pooled=pooled,
        app_pw=app_pw,
        redis=redis,
        llm_provider=llm_provider or "auto",
        llm_model=llm_model or "deterministic-stub",
        llm_base_url=llm_base_url,
        llm_api_key=llm_api_key,
    )


def write_env(
    path: Path,
    direct: str,
    pooled: str,
    app_pw: str,
    redis: str,
    llm_provider: str = "stub",
    llm_model: str = "deterministic-stub",
    llm_base_url: str = "",
    llm_api_key: str = "",
) -> Path:
    """Write plain UTF-8 (NO BOM) with LF endings - what python-dotenv reads reliably."""
    content = build_content(
        direct, pooled, app_pw, redis, llm_provider, llm_model, llm_base_url, llm_api_key
    )
    path.write_text(content, encoding="utf-8", newline="\n")
    return path


def _ask(prompt: str, validator: Callable[[str], str | None], *, secret: bool = False) -> str:
    """Prompt until the validator accepts; EOF/Ctrl+C abort without writing."""
    while True:
        try:
            raw = getpass.getpass(prompt) if secret else input(prompt)
        except EOFError:
            print("\ninput ended - nothing was written")
            raise SystemExit(1) from None
        value = clean(raw)
        problem = validator(value)
        if problem is None:
            return value
        print(f"  not accepted: {problem} - try again (Ctrl+C aborts, nothing is written)")


def main() -> int:
    print("MarketPulse AI .env builder - writes backend/.env as plain UTF-8 (no BOM)")
    print("-" * 72)
    try:
        direct = _ask(
            "Paste your DIRECT (owner) Neon URL (postgresql://neondb_owner:...): ", db_url_error
        )
        pooled = _ask(
            "Paste your POOLED (app) Neon URL (postgresql://marketpulse_app:...): ", db_url_error
        )
        app_pw = _ask(
            "App role password from the Phase 1 bootstrap (Enter to leave blank): ",
            lambda value: None,
            secret=True,
        )
        redis = _ask(
            "Upstash rediss:// URL (Enter to skip - optional until Phase 5): ", redis_url_error
        )
        print("\nAI Analyst LLM (v9.5: paste a key and the analyst is LLM-powered)")
        llm_api_key = getpass.getpass(
            "LLM API key (hidden; Enter to keep deterministic mode): "
        ).strip()
        if llm_api_key:
            llm_provider = "auto"
            llm_model = input("LLM model [openai/gpt-oss-120b]: ").strip() or "openai/gpt-oss-120b"
            llm_base_url = (
                input("OpenAI-compatible base URL [https://api.groq.com/openai/v1]: ").strip()
                or "https://api.groq.com/openai/v1"
            )
        else:
            print("  no key supplied; the analyst stays in deterministic mode")
            llm_provider, llm_model, llm_base_url = "auto", "deterministic-stub", ""
    except KeyboardInterrupt:
        print("\nAborted - nothing was written.")
        return 1
    if "-pooler." not in pooled:
        print(
            "  note: the POOLED URL does not contain '-pooler.' "
            "- did you paste the direct host by mistake?"
        )
    if "-pooler." in direct:
        print(
            "  note: the DIRECT URL contains '-pooler.' - the owner URL should use the direct host."
        )
    if app_pw and f":{app_pw}@" not in pooled:
        print(
            "  note: the app password is not the one embedded in the pooled URL "
            "- the pooled URL wins for connections."
        )
    written = write_env(
        ENV_PATH,
        direct=direct,
        pooled=pooled,
        app_pw=app_pw,
        redis=redis,
        llm_provider=llm_provider,
        llm_model=llm_model,
        llm_base_url=llm_base_url,
        llm_api_key=llm_api_key,
    )
    lines = written.read_text(encoding="utf-8").count("\n")
    print("-" * 72)
    print(f".env written: {written} ({lines} lines, UTF-8 no BOM; previous file replaced)")
    print(
        "Secrets were never echoed back. LLM provider/key values are written only to the private .env."
    )
    print("Now verify:")
    print("    uv run python scripts/check_setup.py   # must end with: All required checks passed")
    print("    uv run alembic upgrade head             # expect: Running upgrade 0003 -> 0004")
    print("    uv run pytest -m integration            # expect: 12 passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
