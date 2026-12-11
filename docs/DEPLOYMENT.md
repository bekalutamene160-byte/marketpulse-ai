# Running MarketPulse AI in development (cloud database and Redis)

## Troubleshooting: bounced back to /login right after registering or signing in

Symptom: the register/login POST succeeds in the API log (201/200), but the app lands back
on the login screen. Cause: the browser refused or dropped the `Set-Cookie` headers —
almost always a privacy extension (ad blockers, shields) or a hardened cookie setting.
Check: DevTools -> Application -> Cookies -> http://localhost:5173 must list `mp_session`
(HttpOnly) and `mp_csrf` after a successful register. The register flow now detects this
and shows an explanation on the login page instead of a silent bounce.

## 0c. Phase 5 upgrade notes (4 -> 5)

Phase 5 ADDS the durable worker machinery; nothing is removed and the .env needs NO changes
(all new settings have defaults). New migration `0005_workflows` creates workflow_runs,
workflow_steps, outbox_events and scheduler_leases. The system now runs TWO processes:

```powershell
cd backend
uv sync
uv run python scripts/check_setup.py   # must end with: All required checks passed
uv run alembic upgrade head            # expect: Running upgrade 0004 -> 0005
uv run pytest                          # expect: 291 passed, 24 deselected
uv run pytest -m integration           # expect: 24 passed (was 12)
```

Terminal 1 (unchanged): `uv run uvicorn marketpulse.main:create_app --factory --reload`
Terminal 2 (NEW):        `uv run dramatiq marketpulse.worker.app --processes 1 --threads 4`

Since v9.6 the worker does NOT require Redis: with no MP_REDIS_URL it runs in thread mode (in-process dispatcher + consumers; PostgreSQL carries all durable state). It does refuse to start without MP_DATABASE_URL
(durable state, ADR-0003). See docs/PHASE5_GUIDE.md for the end-to-end walkthrough and the
troubleshooting table (stale lease = no live worker, etc.).

## 0b. Phase 3 upgrade notes (2 -> 3)

Phase 3 ADDS tables; it removes no files, so no manual cleanup is needed this time.
The catalogue lives behind new migration `0003_catalogue` (categories, sources,
products, variants, listings, observations - all RLS-scoped; observations are
append-only at the GRANT level). Gate commands and expected results:

```powershell
cd backend
uv sync
uv run alembic upgrade head        # expect: Running upgrade 0002 -> 0003
uv run pytest                      # expect: 211 passed, 11 deselected
uv run pytest -m integration       # expect: 11 passed (live Neon + RLS + append-only proof)
cd ..\frontend
npm ci
npm run lint ; npm run typecheck   # clean
npm test                           # expect: Test Files 6 passed, Tests 30 passed
npm run build
```

Then, with backend + frontend running: sign in, open **Catalogue** in the sidebar,
create a product (the attribute fields come from the category schema), open its
detail page, add a manual source once, and record an observation - the history
table grows, newest first, and the current price/availability move to the latest
accepted value while earlier rows stay untouched.

## 0. Upgrading over an existing extract (read before every new phase zip)

`Expand-Archive -Force` OVERWRITES files present in the new archive but never DELETES files that a
new phase removed. Leftover sources are picked up by test runners and break the gate with errors
that look like product bugs. Before extracting a new phase zip, either extract into a FRESH folder
or delete the replaced sources explicitly. Phase 2 removed exactly:
`frontend/src/App.tsx` and `frontend/src/App.test.tsx` (the Phase 0 standalone health page — its
role moved to the shell's System status route).

```powershell
Remove-Item .\frontend\src\App.tsx, .\frontend\src\App.test.tsx   # once, when upgrading 1 -> 2
```

Context: ADR-0019 and ADR-0020. Your laptop does not run Docker, so PostgreSQL and Redis come from
free cloud services. Console screens change over time; if a label below differs, follow the intent.


## Current v9.3.1 runtime database roles (read before production configuration)

The API no longer uses the database owner for normal signup or webhook verification.
Production/staging settings require three distinct runtime URLs:

| Environment variable | Required database role | Purpose |
|---|---|---|
| `MP_DATABASE_URL` | `marketpulse_app` | Normal tenant-scoped API and worker operations |
| `MP_DATABASE_PROVISION_URL` | `marketpulse_provisioner` | First-account/organization provisioning only |
| `MP_DATABASE_WEBHOOK_URL` | `marketpulse_webhook` | Pre-tenant webhook lookup; column-level SELECT only |

All three URLs must use TLS and distinct role names. The direct owner URL is for the
migration/bootstrap job only; do not inject it into the deployed API service. The
repository includes `backend/scripts/db/bootstrap_runtime_roles.py` and migration
`0015_runtime_roles.py` for the two restricted roles. Configure both runtime URLs with
those exact role names and run the role bootstrap script before `alembic upgrade head`:

```powershell
cd backend
# Supply MP_DATABASE_DIRECT_URL, MP_DATABASE_PROVISION_URL and
# MP_DATABASE_WEBHOOK_URL to this migration/bootstrap shell only.
uv run python scripts/db/bootstrap_runtime_roles.py
uv run alembic upgrade head
```

Then deploy the API/worker with `MP_DATABASE_URL`, `MP_DATABASE_PROVISION_URL`, and
`MP_DATABASE_WEBHOOK_URL`; do not provide `MP_DATABASE_DIRECT_URL` to those services.
The local `setup.ps1` workflow remains compatible with the previous owner URL so the
local portfolio demo is not silently broken; that fallback is explicitly forbidden in
staging/production by settings validation.

The NexaTech demo store's admin is disabled by default. `start_demo.ps1` creates a
random local-only admin password in `nexatech-store/.env` (git-ignored), enables the
admin only for the local store process, and limits webhook destinations to loopback.
Public portfolio demos should leave the admin disabled and use read-only catalogue API
access. The demo store is not a generic webhook relay.

## 1. PostgreSQL on Neon

1. Create an account at neon.com and create a project. Pick the region closest to you.
2. Open the project's **Connect** dialog. You will see two connection strings:
   - **Pooled** (host contains `-pooler`): used by the application at runtime.
   - **Direct** (no `-pooler`): used for migrations and the app-role bootstrap from Phase 1 onward.
3. Put the **pooled** string in `backend/.env` as `MP_DATABASE_URL=...` and the **direct** string as
   `MP_DATABASE_DIRECT_URL=...`. Both already contain `sslmode=require`; keep it. Never commit this file.

For local development, the pooled URL uses `marketpulse_app` and the existing setup may
fall back to the direct owner URL for signup/webhook lookup to preserve the one-command
portfolio workflow. This fallback is local/test only. For staging/production, use the
three runtime roles described in **Current v9.3.1 runtime database roles** above; the
owner/direct URL belongs only to a migration/bootstrap job and must not be present in
the API or worker environment.

Know before you rely on it:
- The free plan scales the database to zero after 5 minutes idle. The first connection afterward can
  take a few seconds. This is normal, and why the readiness timeout is 10 seconds.
- Free plan limits at the time of writing: 1 GB storage and 100 compute hours per project per month.
  Do not leave a script polling `/health/ready` in a loop: it keeps the database awake and burns hours.

## 2. Redis — OPTIONAL since v9.6 (thread mode needs none)

The worker's default is **thread mode**: no Redis at all. The dispatcher and
consumer threads run inside the worker process against PostgreSQL (outbox,
claims, leases and retries are all database-driven), so there is no broker
to poll and no command quota to exhaust. Start it with:

```
uv run python -m marketpulse.worker.app
```

Use Redis only when you need multi-process scale-out (dramatiq):

1. Create an account at redis.io (Redis Cloud) or Upstash and create a **free** database.
2. Copy the endpoint and password, and build the URL: `rediss://default:<password>@<host>:<port>`.
   Use `rediss://` (two s) if the service offers TLS on that port. Use `redis://` only if it does not.
3. Put it in `backend/.env` as `MP_REDIS_URL=...` and start the worker with
   `uv run dramatiq marketpulse.worker.app --processes 1 --threads 4`.
4. **Quota warning (ADR-0020, observed in the v9.4.3/v9.5 outages):** Upstash's
   free tier allows 500,000 commands/month and an idle dramatiq worker's
   long-poll burns ~250,000/day. The v9.5+ worker degrades gracefully when
   the quota runs out, but free-tier Redis is unusable for a 24/7 worker —
   prefer thread mode (no Redis) or a quota-free provider.

## 3. Backend setup (Windows PowerShell)

Install once: Python 3.12+, `uv` (`winget install astral-sh.uv` or `pip install uv`), Node 22+, Git.

```powershell
cd marketpulse-ai\backend
uv sync                          # creates .venv and installs the locked dependencies
copy .env.example .env           # then edit .env and paste your URLs + app role password

# Phase 1 one-time database setup (run once per database, before the first migration):
uv run python scripts\db\bootstrap_app_role.py   # creates marketpulse_app with NOBYPASSRLS
uv run alembic upgrade head                      # creates tables, indexes, RLS policies, grants

uv run pytest                    # unit tests, need no network or services
uv run pytest -m integration     # proves Neon/Redis connectivity + Phase 1 RLS & tenant isolation
uv run uvicorn marketpulse.main:create_app --factory --reload
```

The `bootstrap_app_role.py` script reads `MP_DATABASE_DIRECT_URL` (owner) and `MP_DB_APP_PASSWORD`,
creates the `marketpulse_app` role idempotently with `NOBYPASSRLS`, and re-asserts
`rolbypassrls = false`. The migration then GRANTs it least-privilege privileges. After bootstrap,
edit `MP_DATABASE_URL` to point at the **pooled** string using the `marketpulse_app` user and the
password you set (e.g. `postgresql://marketpulse_app:<pw>@ep-...-pooler.<region>.aws.neon.tech/db?sslmode=require`).

Open http://127.0.0.1:8000/docs and try `GET /api/v1/health/live` and `GET /api/v1/health/ready`.
`ready` returns 503 until `MP_DATABASE_URL` is valid. That is the correct behavior, not a bug.

Phase 2 authentication (ADR-0025) — the normal way to use the app locally:
```powershell
# terminal 1: the API (needs the migration from section 3 first: alembic upgrade head)
uv run uvicorn marketpulse.main:create_app --factory --reload

# terminal 2: the frontend (Vite proxies /api to 127.0.0.1:8000, so cookies just work)
cd ..\frontend
npm ci
npm run dev                      # http://localhost:5173
```
Open http://localhost:5173/register, create an account (email, password of 12+ characters, an
organization name). You land in the shell with your real organization, a General workspace, and the
member list — all served by the session-authenticated, RLS-secured endpoints. Sign out and sign in
from the sidebar.

Phase 1 tenant endpoints also work WITHOUT a browser via the dev header (local/test only,
ADR-0024, set MP_ENABLE_DEV_TENANT_HEADER=true):
```
GET  /api/v1/organizations/current     header: X-MP-Organization: <uuid>
GET  /api/v1/workspaces                header: X-MP-Organization: <uuid>
POST /api/v1/workspaces                {"name": "..."}
GET  /api/v1/audit-events              header: X-MP-Organization: <uuid>
```
Without a session or header these return 401 UNAUTHORIZED. That is intentional and is also what a
production deployment does — there, ONLY the session cookie works.

## 4. Worker (second terminal)

```powershell
cd marketpulse-ai\backend
uv run dramatiq marketpulse.worker.app --processes 1 --threads 2
```

Keep concurrency low on your laptop (blueprint 19.1). The worker refuses to start without `MP_REDIS_URL`.
Windows is the least-tested platform for Dramatiq. If it fails to start, copy the full error to me
before changing anything.

## 5. Frontend

```powershell
cd marketpulse-ai\frontend
copy .env.example .env.local
npm ci
npm run dev                      # http://localhost:5173
```

## 6. The checks (run these before every commit)

```powershell
# backend
uv run ruff check . ; uv run ruff format --check . ; uv run mypy ; uv run pytest
# frontend
npm run lint ; npm run typecheck ; npm test ; npm run build
```

## 7. Optional: local infrastructure with Docker Compose

Only on a machine that can run Docker. Starts PostgreSQL and Redis with a throwaway password:

```
docker compose up -d
# then in backend/.env:
# MP_DATABASE_URL=postgresql://marketpulse:devpassword@127.0.0.1:5432/marketpulse
# MP_REDIS_URL=redis://127.0.0.1:6379/0
```

Note: the local PostgreSQL user is a superuser, which bypasses row-level security. Phase 1 creates a
separate non-superuser application role before any RLS test is trusted.

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `/health/ready` returns 503, database `failed` | wrong or missing `MP_DATABASE_URL`, or the database is waking up; retry once |
| `/health/ready` database `not_configured` | `MP_DATABASE_URL` is empty |
| Worker exits: `MP_DATABASE_URL is not set` | add the database URL to `backend/.env` (PostgreSQL is mandatory; Redis is optional since v9.6) |
| `ValidationError` on startup | a setting is invalid; the message names the field but never shows secret values |
| `uv: command not found` | install uv, reopen PowerShell |
| Port 8000 busy | add `--port 8001` |

## Phase 15 additions (v8): the real LLM, evals, and pre-launch gates

### AI analyst provider (Groq)

```env
MP_LLM_PROVIDER=openai_compatible
MP_LLM_MODEL=openai/gpt-oss-120b
MP_LLM_BASE_URL=https://api.groq.com/openai/v1
MP_LLM_API_KEY=gsk_...
MP_ANALYST_DAILY_RUN_QUOTA=200
```

Groq deprecated its Llama models (shutdown 2026-08-16) and names
`openai/gpt-oss-120b` as the 70B replacement; it supports the JSON mode and
tool calling the analyst requires. The key lives only in `backend/.env`
(git-ignored). Without a key the deterministic analyst serves every route
(ADR-018) — the product never hard-depends on the provider. Setup, verification
and model alternatives: `docs/PHASE15_GUIDE.md`.

### Release-gate commands (run in this order before going public)

```powershell
cd backend
uv run pytest -q                                    # 886 unit tests
uv run pytest -m integration -q                     # 41 live tests (real Neon + Upstash)
uv run python scripts/evals/run_analyst_evals.py --api http://127.0.0.1:8000 `
    --email <owner> --password <pw> --report scripts/evals/last_report.json   # 9/9
cd ..\frontend
npm test && npm run typecheck && npm run lint       # 89 tests, clean gates
```

### Backups and restore (rehearsed procedure)

```powershell
# nightly (Task Scheduler):
pg_dump "$env:MP_DATABASE_DIRECT_URL" -F c -f "backups\mp_$(Get-Date -Format yyyyMMdd).dump"
# rehearsed restore into an empty database:
#   createdb mp_restore  ->  pg_restore -d mp_restore backups\mp_yyyyMMdd.dump
#   -> point MP_DATABASE_URL/MP_DATABASE_DIRECT_URL at it, start API, run the live suite
```

Demo and customer tenants are separate organizations (RLS); the restore drill
must reproduce the tenant count in `organizations` and a successful login for
one owner account per tenant.
