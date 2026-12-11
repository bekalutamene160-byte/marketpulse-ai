# Phase 10 Guide — global trends + customer voice (upgrade from phase9-v1 to phase10-v1)

Everything below is single-line PowerShell, paste-safe (no multi-line blocks). Your
`.env` survives unpacking and needs **NO changes**: Phase 10 adds no new settings —
the external trend/feedback connectors are intentionally unconfigured (the ingestion
endpoints and their normalized payloads are the seam; the owner feeds data through
the UI until a connector is configured).

```powershell
# 1) Unpack the new code over your folder and enter the backend
Expand-Archive "$env:USERPROFILE\Downloads\marketpulse-ai-phase10-v1.zip" "$env:USERPROFILE\Desktop\marketpulse-ai-p4" -Force
cd "$env:USERPROFILE\Desktop\marketpulse-ai-p4\marketpulse-ai\backend"

# 2) Verify the environment (the same doctor; it now expects migration head 0010)
uv run python scripts/check_setup.py

# 3) Apply the new migration (0009 -> 0010: trends, feedback items, themes)
uv run alembic upgrade head
uv run python scripts/check_setup.py

# 4) The full unit suite (expect 632 passed, 25 deselected)
uv run pytest

# 5) The live suite against YOUR Neon + Upstash (expect 33 passed)
uv run pytest -m integration
```

## First look (the UI path)

1. **Global Trends** (new nav entry): the amber banner states the rule — *relative
   search interest — not sales data*. Every signal row shows topic, geography,
   period, source, the relative 0–100 value with its unit, and a small-sample badge
   when the source's own metadata is small; click the title for methodology,
   limitations, and the sample note ("not published by the source" when absent).
2. **Customer Voice** (new nav entry): **Themes (derived)** and **Evidence
   (observed)** are separate sections — the themes carry stance, sample size, method
   + version, confidence, and their limitations; the evidence rows show provenance
   and the sanitized text only where the source permits reuse.
3. Try it: add a feedback item (e.g. "battery drains fast but the screen is great") —
   text is sanitized before storage — then click **Re-derive themes**; the same items
   always produce the same themes, linked back to their items.
4. On **Global Trends**, ingest a signal with a topic, value 0–100, and the required
   methodology/limitations — re-ingesting the same topic+geography+period+source is a
   counted duplicate, never a second row.
5. All ingestion is owner/admin only; viewers read everything but cannot write.

## What changed since phase9-v1 (headline only)

- `backend/migrations/versions/0010_trends_feedback.py` (new migration, three tables).
- `backend/src/marketpulse/domain/trends.py` + `domain/feedback.py` (new).
- `backend/src/marketpulse/application/ports/trends.py` (new).
- `backend/src/marketpulse/application/services/trends.py` (TrendsService +
  FeedbackService).
- `backend/src/marketpulse/infrastructure/db/models/trends.py` +
  `trends_repositories.py` (new); `models/__init__.py` registration.
- `backend/src/marketpulse/api/v1/routers/trends.py` (new) + deps + registration.
- `backend/tests/` — 44 new unit tests + the live vertical (`test_trends_live.py`).
- `frontend/src/` — `features/trends/TrendsPage.tsx`,
  `features/voice/CustomerVoicePage.tsx` (+ tests), `lib/api.ts` additions, routes +
  nav entries.
- `docs/PHASE10_REPORT.md` / `PHASE10_GUIDE.md` / `PROJECT_STATE.md` updated.

## Rollback

The migration is additive (three new tables, no changes to existing tables):
`uv run alembic downgrade 0009` returns the schema to Phase 9; the Phase 10 code
paths simply never trigger.
