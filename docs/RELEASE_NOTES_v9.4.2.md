# MarketPulse AI v9.4.2 — AI Analyst configuration repair

## Confirmed root cause addressed

The v9.4.1 `backend/scripts/make_env.py` builder rewrote the complete `.env` file but its template omitted all `MP_LLM_*` settings. If this builder was used after entering the LLM credentials, it silently discarded the provider, model, base URL and API key. The runtime then correctly loaded its defaults (`stub` / `deterministic-stub`), making the Analyst appear not to use an LLM. The user's diagnostic independently confirmed that the active `.env` parsed to zero `MP_LLM_*` variables while PydanticAI imported successfully.

## Changes

- Added `backend/scripts/configure_llm.py`, a focused configuration utility that updates only `MP_LLM_*` keys, preserves database/Redis/auth/encryption settings, reads the API key without echoing it, validates HTTPS base URLs, and refuses to write when the key is blank.
- Extended `make_env.py` to include optional LLM settings so a full environment rebuild no longer drops the Analyst configuration.
- Added tests asserting the environment builder serializes the OpenAI-compatible provider settings and key correctly.
- Bumped the application build marker and Windows setup banner to v9.4.2.

## Operator recovery

From `backend/`, run `uv run python scripts/configure_llm.py`, choose `openai_compatible`, accept or enter the model and Groq-compatible base URL, then paste the newly rotated API key at the hidden prompt. Restart API and worker. The script preserves existing database and Redis settings.

## Verification limits

Python syntax compilation passed for both configuration scripts. The targeted pytest suite could not be executed in this build environment: the locked Python 3.12 runtime could not be downloaded because network DNS was unavailable; the system Python environment lacked the backend `psycopg` dependency. No live Groq, Neon, Redis, browser, or Windows end-to-end test was performed. This release therefore fixes the confirmed configuration-loss defect but does not certify all dashboard workflows or production readiness.
