# Phase 8 Guide — matching + price intelligence (upgrade from phase7-v1 to phase8-v1)

Everything below is single-line PowerShell, paste-safe (no multi-line blocks). Your
`.env` survives unpacking and needs **NO changes**: Phase 8 adds no new settings — the
match engine and the price math are configuration-only features on the existing data.

```powershell
# 1) Unpack the new code over your folder and enter the backend
Expand-Archive "$env:USERPROFILE\Downloads\marketpulse-ai-phase8-v1.zip" "$env:USERPROFILE\Desktop\marketpulse-ai-p4" -Force
cd "$env:USERPROFILE\Desktop\marketpulse-ai-p4\marketpulse-ai\backend"

# 2) Verify the environment (the same doctor; it now expects migration head 0008)
uv run python scripts/check_setup.py

# 3) Apply the new migration (0007 -> 0008: product_matches + RLS + the one-match rule)
uv run alembic upgrade head
uv run python scripts/check_setup.py

# 4) The full unit suite (expect 544 passed, 24 deselected)
uv run pytest

# 5) The live suite against YOUR Neon + Upstash (expect 30 passed)
uv run pytest -m integration
```

## First match and first comparison (the UI path)

1. Make sure you have BOTH sides: your catalogue (the Import page) and a competitor
   site collecting on a schedule (the Competitors page — an approved, monitored
   competitor; collection runs on the Phase 6 machinery).
2. **Matching runs automatically** after each successful competitor collection, and you
   can run it on demand per listing. The ladder is deterministic: equal GTIN/SKU or
   brand + normalized model auto-confirms with the method recorded; ambiguous
   candidates land in the **review queue** on the Price Intelligence page — confirm or
   reject them there (your name and the time are recorded; one confirmed match per
   listing, swapping requires rejecting first).
3. Open **Price intelligence**: the table shows your price, the comparable competitor
   range per currency+variant, the difference vs the median with sample count and
   freshness, and the match confidence. Selecting a product renders the history chart
   (your line and the competitors', ONE currency and ONE variant — the API refuses a
   mixed series) and the **changes table** with before/after, delta and confidence.
4. Honesty rules to expect: a pending (ambiguous) match's prices never enter the
   comparable set; USD and ETB prices sit in separate buckets and are never averaged;
   a failed extraction never becomes a price change; equal re-observations produce no
   change events.

## What changed since phase7-v1 (headline only)

- `backend/migrations/versions/0008_product_matches.py` (new migration).
- `backend/src/marketpulse/domain/matching.py` + `domain/price_intelligence.py` (new
  domain modules); `domain/audit.py` (+3 actions).
- `backend/src/marketpulse/application/ports/matching.py` (new).
- `backend/src/marketpulse/application/services/matching.py` +
  `services/price_intelligence.py` (new).
- `backend/src/marketpulse/infrastructure/db/models/match.py` (new);
  `matching_repositories.py` (new); `models/__init__.py` registration.
- `backend/src/marketpulse/worker/executors.py` (post-collection matching hook).
- `backend/src/marketpulse/api/v1/routers/matching.py` +
  `routers/price_intelligence.py` (new) + `deps.py` + `v1/router.py` registration.
- `backend/tests/` — 56 new unit tests + the live vertical (`test_matching_live.py`).
- `frontend/src/` — `features/price/PriceIntelligencePage.tsx` (+ tests), `lib/api.ts`
  additions, route + nav entry.
- `docs/PHASE8_REPORT.md` / `PHASE8_GUIDE.md` / `PROJECT_STATE.md` updated.

## Rollback

The migration is additive (one new table, no changes to existing tables):
`uv run alembic downgrade 0007` returns the schema to Phase 7; the Phase 8 code paths
simply never trigger.
