# Phase 13 Operator Guide — Reports & Monitoring

## PowerShell (each step, from the repo root after extracting the zip)
```powershell
# 0) prerequisites once: Python 3.12 + uv + Node 22.22.2+ / 24.15.0+ / 26+; Neon Postgres + Upstash Redis
cd marketpulse-ai

# 1) backend environment + doctor
cd backend
uv sync --frozen
uv run python scripts/check_setup.py

# 2) migrate (adds the reports table, RLS, grants, indexes)
uv run alembic upgrade head

# 3) backend unit gates
uv run pytest
uv run ruff check src tests scripts
uv run mypy src

# 4) live integration suite (Neon + Upstash; sets MP_* in .env first)
uv run pytest -m integration

# 5) frontend gates
cd ../frontend
npm ci
npm run test -- --run
npx tsc -b
npm run lint

# 6) run the app
cd ../backend ; uv run uvicorn marketpulse.main:app --reload
cd ../worker (optional) ; uv run dramatiq marketpulse.worker.app  (see DEPLOYMENT.md)
cd ../frontend ; npm run dev
```

## Using Phase 13
- **Reports** (nav → Reports): pick a kind, title it, Generate draft → sections render with
  citations + a limitations banner → Export .md / .csv downloads the stored snapshot → Delete
  removes a draft (owner/admin).
- **Monitoring** (nav → Monitoring): worker heartbeat (Live/Stale), pending outbox, failed runs,
  due/never-synced/failing/stale source counts, today's usage + analyst quota remaining,
  workflow runs (expand for steps; failed runs show Replay for owner/admin), audit history
  (filter by action prefix, e.g. `report.`).
- **Sources** (nav → Sources): on an approved source, the new **Collection schedule** editor
  sets the cadence (Daily / Weekly / Manual only) via `PUT /sources/{id}/schedule`; the next
  scheduled run follows the stored value.
- **Optional quotas** (backend/.env): `MP_ANALYST_DAILY_RUN_QUOTA=100` (default: unlimited),
  `MP_ANALYST_RATE_LIMIT_ATTEMPTS=30`, `MP_ANALYST_RATE_LIMIT_WINDOW_SECONDS=60`.
- **Analyst:** answers stream into the conversation as they arrive (the server persists the
  full answer first, then the stored answer streams; any stream failure falls back to the
  normal ask). Ask "create a market snapshot report" — the analyst now writes a draft via the
  gateway tool (member+; audited).
