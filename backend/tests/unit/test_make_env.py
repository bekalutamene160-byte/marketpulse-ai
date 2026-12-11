"""Unit tests for scripts/make_env.py — the one-command, paste-safe .env builder.

The builder exists because editing .env by hand destroyed it twice (wrong
encoding; a console paste crash mid-write). These tests prove the pure parts:
quote stripping, URL shape validation, and that the written file is plain
UTF-8 without BOM and parses back into exactly the keys the app reads.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

from dotenv import dotenv_values

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "make_env.py"
_spec = importlib.util.spec_from_file_location("make_env", _SCRIPT)
assert _spec is not None and _spec.loader is not None
make_env = importlib.util.module_from_spec(_spec)
sys.modules["make_env"] = make_env
_spec.loader.exec_module(make_env)


def test_clean_strips_quotes_and_whitespace_from_pasted_values() -> None:
    # The actual redis URL the operator pasted came with wrapping quotes, which
    # would have produced MP_REDIS_URL=""rediss://..."" — a parse error.
    assert (
        make_env.clean('  "rediss://default:tok@host:6379"\n') == "rediss://default:tok@host:6379"
    )
    assert make_env.clean("postgresql://a@b") == "postgresql://a@b"


def test_db_url_error_names_every_missing_part() -> None:
    assert make_env.db_url_error("") and "required" in make_env.db_url_error("")
    assert make_env.db_url_error("https://nope") and "postgresql://" in make_env.db_url_error(
        "https://nope"
    )
    assert make_env.db_url_error("postgresql://a@b") and "sslmode" in make_env.db_url_error(
        "postgresql://a@b"
    )
    assert make_env.db_url_error("postgresql://a:b@host/db?sslmode=require") is None


def test_write_env_produces_utf8_without_bom_that_dotenv_parses(tmp_path: Path) -> None:
    target = tmp_path / ".env"
    make_env.write_env(
        target,
        direct="postgresql://owner:p@d/db?sslmode=require",
        pooled="postgresql://app:p@p/db?sslmode=require",
        app_pw="p",
        redis="rediss://default:tok@host:6379",
        llm_provider="openai_compatible",
        llm_model="openai/gpt-oss-120b",
        llm_base_url="https://api.groq.com/openai/v1",
        llm_api_key="test-secret",
    )
    raw = target.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")  # a BOM would poison the first key
    values = dotenv_values(target)
    assert values["MP_DATABASE_URL"] == "postgresql://app:p@p/db?sslmode=require"
    assert values["MP_REDIS_URL"] == "rediss://default:tok@host:6379"  # exactly one pair of quotes
    assert values["MP_DATABASE_DIRECT_URL"] == "postgresql://owner:p@d/db?sslmode=require"
    assert values["MP_LLM_PROVIDER"] == "openai_compatible"
    assert values["MP_LLM_MODEL"] == "openai/gpt-oss-120b"
    assert values["MP_LLM_BASE_URL"] == "https://api.groq.com/openai/v1"
    assert values["MP_LLM_API_KEY"] == "test-secret"
