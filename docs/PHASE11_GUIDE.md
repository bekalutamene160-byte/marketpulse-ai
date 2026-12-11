# Phase 11 Guide — opportunity engine (upgrade from phase10-v1 to phase11-v1)

Everything below is single-line PowerShell, paste-safe (no multi-line blocks). Your
`.env` survives unpacking and needs **NO changes**: Phase 11 adds no new settings —
the engine reads your existing catalogue, customer-voice, and trend data, and the
owner tunes weights/fit in the UI.

```powershell
# 1) Unpack the new code over your folder and enter the backend
Expand-Archive "$env:USERPROFILE\Downloads\marketpulse-ai-phase11-v1.zip" "$env:USERPROFILE\Desktop\marketpulse-ai-p4" -Force
cd "$env:USERPROFILE\Desktop\marketpulse-ai-p4\marketpulse-ai\backend"

# 2) Verify the environment (the same doctor; it now expects migration head 0011)
uv run python scripts/check_setup.py

# 3) Apply the new migration (0010 -> 0011: opportunities, evidence, settings)
uv run alembic upgrade head
uv run python scripts/check_setup.py

# 4) The full unit suite (expect 675 passed, 25 deselected)
uv run pytest

# 5) The live suite against YOUR Neon + Upstash (expect 34 passed)
uv run pytest -m integration
```

## First look (the UI path)

1. **Opportunities** (new nav entry): the banner states the standing rule — the
   score is a weighted opinion over limited evidence, **no profitability is claimed
   anywhere**. That sentence travels with every candidate too.
2. **Settings panel** (bottom): add a fit category (e.g. `laptops`, fit `0.8`) and
   tune the six factor weights — weights are configuration (FR-061), applied on the
   next Refresh.
3. **Refresh opportunities**: the engine scores each fit category from your REAL
   data — own product count, customer-voice themes, trend signals — and stores every
   factor's value, weight, and availability. If Phase 10's evidence exists (feedback
   items re-derived into themes, a trend signal ingested), the feedback and trend
   factors come alive; the two factors that need availability/margin data show
   their missing reason and lower confidence instead of inventing numbers.
4. **Click a candidate**: the factor breakdown table (with weights), supporting vs
   contradicting evidence, assumptions, limitations, and the recommended next
   validation step. Score and confidence are always separate figures.
5. **Review**: move a candidate to under-review/accepted/rejected with notes.
   Refresh preserves your review state and never resurrects a rejected candidate.
6. All writes (refresh, review, settings) are owner/admin only; viewers read.

## What changed since phase10-v1 (headline only)

- `backend/migrations/versions/0011_opportunities.py` (new migration, three tables).
- `backend/src/marketpulse/domain/opportunities.py` (the pure engine).
- `backend/src/marketpulse/application/ports/opportunities.py` +
  `application/services/opportunities.py` (new).
- `backend/src/marketpulse/infrastructure/db/models/opportunities.py` +
  `opportunities_repositories.py` (incl. the inputs provider); models registration.
- `backend/src/marketpulse/api/v1/routers/opportunities.py` + deps + registration.
- `backend/tests/` — 43 new unit tests + the live vertical
  (`test_opportunities_live.py`).
- `frontend/src/` — `features/opportunities/OpportunitiesPage.tsx` (+ test),
  `lib/api.ts` additions, routes + nav entry.
- `docs/PHASE11_REPORT.md` / `PHASE11_GUIDE.md` / `PROJECT_STATE.md` updated.

## Rollback

The migration is additive (three new tables, no changes to existing tables):
`uv run alembic downgrade 0010` returns the schema to Phase 10; the Phase 11 code
paths simply never trigger.
