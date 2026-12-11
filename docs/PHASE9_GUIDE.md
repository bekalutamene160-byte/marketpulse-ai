# Phase 9 Guide — alerts + notification center (upgrade from phase8-v1 to phase9-v1)

Everything below is single-line PowerShell, paste-safe (no multi-line blocks). Your
`.env` survives unpacking and needs **NO changes**: Phase 9 adds no new settings — the
email adapter is intentionally unconfigured (ADR-012: the in-app center works without a
vendor; an SMTP/transactional adapter plugs into the `EmailSender` port later).

```powershell
# 1) Unpack the new code over your folder and enter the backend
Expand-Archive "$env:USERPROFILE\Downloads\marketpulse-ai-phase9-v1.zip" "$env:USERPROFILE\Desktop\marketpulse-ai-p4" -Force
cd "$env:USERPROFILE\Desktop\marketpulse-ai-p4\marketpulse-ai\backend"

# 2) Verify the environment (the same doctor; it now expects migration head 0009)
uv run python scripts/check_setup.py

# 3) Apply the new migration (0008 -> 0009: alerts, rules, deliveries, preferences)
uv run alembic upgrade head
uv run python scripts/check_setup.py

# 4) The full unit suite (expect 588 passed, 24 deselected)
uv run pytest

# 5) The live suite against YOUR Neon + Upstash (expect 32 passed)
uv run pytest -m integration
```

## First alert (the UI path)

1. Alerts fire from things you already run: a scheduled competitor collection
   (price moves, new listings), a FAILED collection (a source-health alert — never a
   fake market change), and ambiguous matches waiting in the review queue.
2. Open **Notifications**: the badge shows the unread count; each card carries its
   severity, the kind, and the evidence — click the title to expand before/after
   values, the source, why it fired, and a next action labelled "Suggestion".
3. Actions: **Mark read**, **Acknowledge**, **Resolve** (resolve is terminal and an
   owner action; a resolved notification cannot change state again).
4. Tune on the same page: **Alert rules** (price threshold %, enable/disable per rule)
   and **Preferences** (email toggle, minimum email severity, per-kind mutes). Email is
   off by default; until a provider is configured, attempts are recorded honestly as
   skipped.
5. Re-runs cannot multiply alerts: every fact has a deterministic dedupe key — a test
   price change creates exactly one alert no matter how often evaluation repeats.

## What changed since phase8-v1 (headline only)

- `backend/migrations/versions/0009_alerts.py` (new migration, four tables).
- `backend/src/marketpulse/domain/alerts.py` (new domain module).
- `backend/src/marketpulse/application/ports/alerts.py` (new).
- `backend/src/marketpulse/application/services/alerts.py` (AlertService +
  DeliveryService).
- `backend/src/marketpulse/infrastructure/db/models/alert.py` +
  `alert_repositories.py` (new); `models/__init__.py` registration.
- `backend/src/marketpulse/domain/workflows.py` (+ `email.deliver` kind) and
  `worker/executors.py` (email_deliver executor + the collection-failure hook).
- `backend/src/marketpulse/api/v1/routers/alerts.py` (new) + deps + registration.
- `backend/tests/` — 44 new unit tests + the live vertical (`test_alerts_live.py`).
- `frontend/src/` — `features/notifications/NotificationsPage.tsx` (+ tests),
  `lib/api.ts` additions, route + nav entry.
- `docs/PHASE9_REPORT.md` / `PHASE9_GUIDE.md` / `PROJECT_STATE.md` updated.

## Rollback

The migration is additive (four new tables, no changes to existing tables):
`uv run alembic downgrade 0008` returns the schema to Phase 8; the Phase 9 code paths
simply never trigger.
