# Phase 14 Operator Guide — NexaTech demo store integration

## PowerShell (each step, from the repo root after extracting the zip)
```powershell
# 0) prerequisites once: Python 3.12 + uv (`pip install uv`) + Node 22.22.2+
#    Neon Postgres URL + a Redis URL (Redis Cloud, or Docker: docker run -p 6379:6379 redis:7)
cd marketpulse-ai

# 1) backend environment + doctor
cd backend
uv sync --frozen
uv run python scripts/check_setup.py

# 2) migrate (adds source_credentials + webhook_events, RLS + grants + unique indexes)
uv run alembic upgrade head

# 3) backend gates
uv run pytest
uv run ruff check src tests scripts
uv run mypy src
uv run pytest -m integration     # live suite (Neon + Redis URL in .env)

# 4) frontend gates
cd ..\frontend
npm ci
npm run test -- --run
npx tsc -b
npm run lint

# 5) demo store: install + test + run (separate codebase, own venv)
cd ..\nexatech-store
uv sync
uv run pytest
uv run uvicorn nexatech_store.main:app --port 8901

# 6) run the platform (three terminals, from backend\)
uv run uvicorn marketpulse.main:create_app --factory --reload --port 8000
uv run dramatiq marketpulse.worker.app --processes 1 --threads 4
# frontend (from frontend\)
npm run dev
```

## New environment variables (backend/.env)
- `MP_CREDENTIALS_KEY` — a Fernet key (generate once:
  `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`).
  Required to connect an API store; keep it STABLE (changing it makes stored credentials
  unreadable). Refuses honestly when unset.
- `MP_WEBHOOK_REPLAY_WINDOW_SECONDS=300` — rejects webhooks whose timestamp header is older
  than this (0 disables).

## Using Phase 14 (the exit-gate walkthrough)
The full click-by-click localhost walkthrough with all five processes is
**`docs/LIVE_DEMO_GUIDE.md`**. Short version:
1. Sources → **Connect an API store**: name, `http://localhost:8901`, `ck_nexatech_demo` /
   `cs_nexatech_demo` → the ONE-TIME webhook secret appears (copy it now; it is never shown
   again).
2. **Inspect store** → the Demo badge ("demo data labelled") + price coverage.
3. Approve with a category (create one under Catalogue first if needed).
4. In the store's admin (`http://localhost:8901/admin`) → register the webhook: delivery URL
   `http://localhost:8000/api/v1/webhooks/woocommerce/<source_id>` + the one-time secret.
5. In the store admin, change a price (e.g. NexaBook Pro 15 → 1080.00) → the store delivers a
   signed `product.updated` webhook → MarketPulse verifies it, re-fetches the product through
   the authorized API, stores the observation (previous price RETAINED), and fires exactly ONE
   "customer source data changed" alert with before/after evidence.
6. See it: Notifications (the alert), Price intelligence (history + the change), Monitoring
   (the `api.reconcile` run succeeded), Sources → API store card (webhook delivery receipts),
   and the store admin's delivery log.
7. Re-deliver/duplicate the same webhook (or repeat the same price) → NO second run, NO second
   alert; a wrong secret in the store admin → the receiver rejects it 401 and the event log
   records it.
