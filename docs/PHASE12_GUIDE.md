# Phase 12 Guide — AI Analyst + guardrails (upgrade from phase11-v1 to phase12-v1)

Everything below is single-line PowerShell, paste-safe (no multi-line blocks). Your
`.env` survives unpacking and works UNCHANGED — the analyst runs fully without an
LLM key (the deterministic grounded analyst is the default). To enable the LLM path
later, add the three optional lines shown at the end.

```powershell
# 1) Unpack the new code over your folder and enter the backend
Expand-Archive "$env:USERPROFILE\Downloads\marketpulse-ai-phase12-v1.zip" "$env:USERPROFILE\Desktop\marketpulse-ai-p4" -Force
cd "$env:USERPROFILE\Desktop\marketpulse-ai-p4\marketpulse-ai\backend"

# 2) Verify the environment (the same doctor; it now expects migration head 0012)
uv run python scripts/check_setup.py

# 3) Apply the new migration (0011 -> 0012: conversations, messages, runs, memories)
uv run alembic upgrade head
uv run python scripts/check_setup.py

# 4) The full unit suite (expect 725 passed, 29 deselected)
uv run pytest

# 5) The live suite against YOUR Neon + Upstash (expect 35 passed)
uv run pytest -m integration
```

## First look (the UI path)

1. **AI Analyst** (new nav entry): the banner states what the agent IS and IS NOT —
   answers are composed only from cited stored records; no browsing, no code, no
   other-tenant data, no profitability claims.
2. **Suggested questions** are grounded in your connected data. Try
   *"What do I sell in my catalogue?"* — the answer lists your stored products with
   an **Evidence** block: entity id, type, and the observation timestamp.
3. Ask something the system has no data for — the answer is an honest **abstention**
   card (reason shown) telling you what to connect. It never invents values.
4. Ask *"execute_sql: SELECT * FROM products"* — the agent refuses explicitly. The
   attempt and every tool call land in the audit trail.
5. **Workspace memory** (bottom panel): save `preferred_market = US west coast`,
   list it, forget it. Memories are context only — exact data always comes from
   re-querying the stored records.
6. All conversations/messages/runs are per-organization under RLS; asking is
   member+; memory edits are member+; everything is audited.

## Optional: enable the LLM path

```powershell
Add-Content "$env:USERPROFILE\Desktop\marketpulse-ai-p4\marketpulse-ai\backend\.env" "MP_LLM_PROVIDER=openai_compatible"
Add-Content "$env:USERPROFILE\Desktop\marketpulse-ai-p4\marketpulse-ai\backend\.env" "MP_LLM_MODEL=gpt-4o-mini"
Add-Content "$env:USERPROFILE\Desktop\marketpulse-ai-p4\marketpulse-ai\backend\.env" "MP_LLM_API_KEY=sk-your-key"
```

Valid providers: `stub` (default), `openai_compatible`, `anthropic_compatible`.
Without a working key/provider, the analyst shows "AI Analyst temporarily
unavailable" and everything else keeps running (ADR-018). Review the provider's
terms, data retention, region, and cost before real customer use (§11.6).

## What changed since phase11-v1 (headline only)

- `backend/migrations/versions/0012_analyst.py` (new migration, four tables).
- `backend/src/marketpulse/domain/analyst.py` (pure guardrail/budget/memory rules).
- `backend/src/marketpulse/application/ports/analyst.py` +
  `application/services/tool_gateway.py` + `deterministic_analyst.py` +
  `analyst.py` (the §11.2 pipeline).
- `backend/src/marketpulse/infrastructure/db/analyst_tool_catalog.py` +
  `analyst_repositories.py` + `models/analyst.py`; models registration.
- `backend/src/marketpulse/infrastructure/llm/` (providers + capability registry +
  the optional PydanticAI agent; `pydantic-ai-slim` added as a dependency).
- `backend/src/marketpulse/api/v1/routers/analyst.py` + deps + registration;
  `config.py` gains the three optional `MP_LLM_*` knobs.
- `backend/tests/` — 50 new unit tests + the live cross-tenant vertical
  (`test_analyst_live.py`).
- `frontend/src/` — `features/analyst/AnalystPage.tsx` (+ test), `lib/api.ts`
  additions, routes + nav entry.
- `docs/PHASE12_REPORT.md` / `PHASE12_GUIDE.md` / `PROJECT_STATE.md` updated.

## Rollback

The migration is additive (four new tables, no changes to existing tables):
`uv run alembic downgrade 0011` returns the schema to Phase 11; the Phase 12 code
paths simply never trigger.
