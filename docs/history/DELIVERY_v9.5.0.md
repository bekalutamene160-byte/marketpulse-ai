# MarketPulse AI v9.5.0 — Final Delivery

**Date:** 2026-12-03 · **Build:** v9.5.0 · **Verified:** backend 1074/1074 tests · frontend 93/93 tests · lint+typecheck clean (both stacks) · full E2E journey verified twice against the real running app (Postgres + Redis + OpenAI-compatible LLM).

## What is in this delivery

| File | Purpose |
| --- | --- |
| `MarketPulse-AI-v9.5.0.zip` | The complete project (backend + frontend + store + docs) |
| `MarketPulse-AI-v9.5.0.sha256` | Integrity checksum (`Get-FileHash` comparable) |

## The one command (from the folder you extract the zip into)

```powershell
powershell -ExecutionPolicy Bypass -File .\setup.ps1
```

or double-click **`setup.cmd`**. Setup now: derives its banner and source gate from the extracted sources themselves (the "refused its own build" incident is structurally impossible now), verifies the layout and fix markers, asks for Neon URLs + Redis + **your LLM API key** (new — paste a Groq `gsk_...` key and the AI Analyst and every page's AI summary are LLM-powered; press Enter to stay deterministic), writes `backend\.env`, then runs the whole exit-gate chain (doctor, migrations, unit tests, live-DB tests, store suite, frontend gates).

## What v9.5 fixes and adds (your three asks)

### 1. Failures — root-caused and pinned away
- **Worker crash-loop (45 CRITICAL cycles in your log):** Upstash free tier's 500k-command monthly quota exhausted; dramatiq mapped only `ConnectionError` to a graceful restart. New `ResilientRedisBroker` turns quota errors into exponential backoff (3 s → 60 s cap, one plain-language log line per step, self-recovery when the quota resets). 10 new unit tests pin it.
- **Test failure in setup:** a stray `MP_EXPOSE_SESSION_TOKEN=true` in your shell session leaked into a non-hermetic test. The production validator now reports **all** violations at once (no more fix-one-restart-meet-next), and every affected test file strips session env vars (the exact incident is a regression test, run with the leak reproduced).
- **Setup rejecting its own build:** the version gate is derived from `__init__.py` + `pyproject.toml` lock-step, never a hardcoded pattern.

### 2. AI Analyst — truly LLM-based
- New `MP_LLM_PROVIDER=auto` (the shipped default): **a pasted key is an activation**. Setup prompts for the key and writes the full `MP_LLM_*` block; no manual `.env` editing.
- `/analyst/capabilities` now exposes `mode: "llm" | "deterministic"`; the Analyst page hero banner keys off it ("LLM agent mode configured · provider / model" vs "Deterministic fallback").
- The setup doctor shows an "AI analyst mode" row; `configure_llm.py`/`make_env.py` are key-first; `stub` remains an explicit opt-out.
- Verified E2E: with a key set, capabilities report `mode=llm` with the configured provider/model.

### 3. Competitor discovery — all engines, more results, no more blocking
- Candidate cap 5 → **12** (`MP_DISCOVERY_CANDIDATES_PER_REQUEST`, max 50).
- All search engines run genuinely in parallel: per-provider rate limiters (the old global 1 req/s gate serialized everything), 8-thread provider pool, parallel page scraping (top N), parallel candidate verification (4 workers).
- **Async flow:** POST `/discovery/requests` returns **202 in ~20 ms** with a `searching` snapshot; the run executes in the background (a commit-ordering race was found and fixed live); the UI polls to `owner_review`; new `GET /discovery/requests` lists recent runs. `MP_DISCOVERY_ASYNC_REQUESTS=false` restores blocking semantics.

### 4. AI summary on every page (LLM-based)
- New `POST /api/v1/insights/summary` + `GET /api/v1/insights/capabilities` (cached, rate-limited, payload-bounded; LLM with an honestly-labeled deterministic fallback — the card never errors).
- `AISummaryCard` mounted on **all 14 pages**, with an LLM/Deterministic pill, refresh, collapse, and `aria-live` accessibility. Verified E2E: the summary contains the LLM provider's own marker (proof of the LLM path).

### 5. Render deployment ready
- `render.yaml` (API web service + worker + static frontend + Key Value Redis), `docs/DEPLOY_RENDER.md` (full env-var matrix, production guardrails, migration command, boot verification checklist).
- New `MP_EVIDENCE_LOCAL_OK_IN_PRODUCTION` documented single-instance opt-out; S3 remains recommended for multi-instance.
- Render Key Value has **no command quota** — the Upstash class of outage does not apply there.

## Verification summary (all real runs, this session)

- Backend: `1074 passed, 0 failed` (full suite, run with three leaked env vars reproduced to prove hermeticity); `ruff check` clean; `mypy` clean (206 files).
- Frontend: `tsc -b --noEmit` clean; ESLint clean; `93/93` Vitest tests; production build OK.
- E2E (twice, against the live app on embedded Postgres/Redis + an OpenAI-compatible LLM stub): health v9.5.0 · register · insights `mode=llm` · **LLM-generated summary proven by marker** · discovery 202 in 0.02 s → `owner_review` via polling · list endpoint · analyst `mode=llm`.

## Local run (after setup)

```powershell
# API (backend)
cd backend; uv run uvicorn "marketpulse.main:create_app" --factory --reload
# Worker (backend, second terminal)
uv run dramatiq marketpulse.worker.app --processes 1 --threads 4
# Frontend (frontend)
cd ..\frontend; npm run dev
```

## Deploy (Render)

See `docs/DEPLOY_RENDER.md`. Fast path: push to GitHub → Render "New → Blueprint" → point at the repo (renders `render.yaml`) → set the `sync: false` env vars (Neon URLs, Fernet key, Groq key, frontend `VITE_API_BASE_URL`) → deploy → run migrations once → verify with the checklist.
