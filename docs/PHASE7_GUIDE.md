# Phase 7 Guide — competitors: records, discovery, approval (upgrade from phase6-v1 to phase7-v1)

Everything below is single-line PowerShell, paste-safe (no multi-line blocks). Your `.env`
survives unpacking and needs **NO changes**: Phase 7 adds no new settings — discovery
reuses the web-inspection budgets and ships with the honest "no search provider"
default, so manual competitor setup always works.

```powershell
# 1) Unpack the new code over your folder and enter the backend
Expand-Archive "$env:USERPROFILE\Downloads\marketpulse-ai-phase7-v1.zip" "$env:USERPROFILE\Desktop\marketpulse-ai-p4" -Force
cd "$env:USERPROFILE\Desktop\marketpulse-ai-p4\marketpulse-ai\backend"

# 2) Verify the environment (the same doctor; it now expects migration head 0007)
uv run python scripts/check_setup.py

# 3) Apply the new migration (0006 -> 0007: competitors, coverage, discovery, monitoring link)
uv run alembic upgrade head
uv run python scripts/check_setup.py

# 4) The full unit suite (expect 488 passed, 24 deselected)
uv run pytest

# 5) The live suite against YOUR Neon + Upstash (expect 28 passed)
uv run pytest -m integration
```

## First competitor (the UI path)

1. Open the app → **Competitors**. Add one manually (name + website + market): it starts
   **verified** (your own assertion is the evidence) and is never monitored by itself.
2. Or run **discovery**: type a question like "Find more smartphone retailers in Addis
   Ababa", optionally pick a category. Without a search provider configured the request
   completes honestly with `DISCOVERY_PROVIDER_UNCONFIGURED` — manual setup keeps working.
   With a provider (later, config-gated), candidates land in the **approval queue** as
   `candidate — needs verification` and are NEVER monitored until you decide.
3. **Verify** a candidate: a bounded, polite inspection of its website (the same
   SSRF/robots-checked machinery as the Sources page) records what was actually seen.
   Forbidden destinations block approval permanently; network failures change nothing.
4. **Approve** (optionally with a category for monitoring + a cadence): the candidate
   becomes approved/monitored and — only then — a web source is created under the hood,
   customer-unowned, carrying the verification report. Collection reuses the Phase 6
   worker machinery; the Sources page shows the same health/freshness display.
5. **Coverage** is per category and stored on the record once: one competitor can cover
   laptops AND smartphones without duplicate business records. **Reject** stops a
   candidate forever (its URL never re-enters discovery); **Remove** deletes the record
   while pausing and unlinking its source.

## What changed since phase6-v1 (headline only)

- `backend/migrations/versions/0007_competitors_discovery.py` (new migration).
- `backend/src/marketpulse/domain/competitors.py` (new domain module);
  `domain/audit.py` (+12 actions); `domain/competitors.py`'s URL canonicalization
  matches `web_collection.validate_public_url`.
- `backend/src/marketpulse/application/ports/competitors.py` (new);
  `ports/web_collection.py` (+`competitor_id` on `SourceSnapshot`).
- `backend/src/marketpulse/application/services/competitors.py` + `discovery.py` (new);
  `web_sources.py` (+`register_monitored`, `update_cadence`).
- `backend/src/marketpulse/infrastructure/db/models/competitor.py` (new);
  `models/source.py` (+`competitor_id`); `competitor_repositories.py` (new);
  `web_repositories.py` (+link insert/read).
- `backend/src/marketpulse/api/v1/routers/competitors.py` (new) + `deps.py` (three new
  dependencies) + `v1/router.py` registration.
- `backend/tests/` — 60 new tests (service 30, discovery 15, API 15) + the live vertical.
- `frontend/src/` — `features/competitors/CompetitorsPage.tsx` (+ tests), `lib/api.ts`
  additions, route + nav entry.
- `docs/PHASE7_REPORT.md` / `PHASE7_GUIDE.md` / `PROJECT_STATE.md` updated.

## Rollback

The migration is additive (new tables + one nullable column, no destructive change):
`uv run alembic downgrade 0006` returns the schema to Phase 6; the Phase 7 code paths
simply never trigger.
