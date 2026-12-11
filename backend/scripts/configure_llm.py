"""Safely configure the optional OpenAI-compatible AI Analyst provider.

Run from backend/: uv run python scripts/configure_llm.py
Only MP_LLM_* entries are replaced; database, Redis, auth and encryption settings
are preserved. The API key is read without echo and is never printed.

v9.5: the flow is key-first. A pasted key activates the LLM path (provider
"auto" upgrades to openai_compatible automatically at boot); leaving every
prompt empty returns to deterministic mode. "stub" remains available as an
explicit opt-out for a keyless LLM-free deployment.
"""

from __future__ import annotations

import getpass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENV = ROOT / ".env"
KEYS = {"MP_LLM_PROVIDER", "MP_LLM_MODEL", "MP_LLM_BASE_URL", "MP_LLM_API_KEY"}


def main() -> int:
    if not ENV.is_file():
        print(f"No .env found at {ENV}. Create it first using the project setup guide.")
        return 1
    raw = ENV.read_text(encoding="utf-8-sig")
    print("AI Analyst LLM (v9.5: paste a key and the analyst is LLM-powered).")
    key = getpass.getpass("API key (hidden; Enter for none / to clear): ").strip()
    if not key:
        values = {
            "MP_LLM_PROVIDER": "auto",
            "MP_LLM_MODEL": "openai/gpt-oss-120b",
            "MP_LLM_BASE_URL": "https://api.groq.com/openai/v1",
            "MP_LLM_API_KEY": "",
        }
        print("No key entered: the analyst stays in deterministic mode (honestly labeled).")
    else:
        model = input("Model [openai/gpt-oss-120b]: ").strip() or "openai/gpt-oss-120b"
        base = (
            input("Base URL [https://api.groq.com/openai/v1]: ").strip()
            or "https://api.groq.com/openai/v1"
        )
        if not base.startswith("https://"):
            print("Base URL must use HTTPS. File was not changed.")
            return 1
        values = {
            "MP_LLM_PROVIDER": "auto",
            "MP_LLM_MODEL": model,
            "MP_LLM_BASE_URL": base.rstrip("/"),
            "MP_LLM_API_KEY": key,
        }
    kept = [
        line
        for line in raw.splitlines()
        if not any(line.lstrip().startswith(k + "=") for k in KEYS)
    ]
    kept.extend(
        ["", "# AI Analyst provider configuration"] + [f"{k}={v}" for k, v in values.items()]
    )
    ENV.write_text("\n".join(kept).rstrip() + "\n", encoding="utf-8", newline="\n")
    print(f"Updated only MP_LLM_* settings in {ENV}. Other settings were preserved.")
    print("Restart the API and worker after configuration. Never share this .env file.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
