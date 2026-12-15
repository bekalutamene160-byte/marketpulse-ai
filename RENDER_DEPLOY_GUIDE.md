# MarketPulse AI — Render Deployment Guide (with every key explained)

Companion to `FIX_REPORT.md`. This covers: applying the fixes, creating
`backend\.env` on Windows, pushing to GitHub, and filling every Render key —
with the exact place each value comes from.

---

## 0. What you need before starting

| Where | What you get | Used for |
| --- | --- | --- |
| Supabase dashboard → **Project Settings → Database → Connection string → Session pooler** | project reference (`abcdefghij`), pooler host (`aws-0-<region>.pooler.supabase.com`), your DB password | the four `MP_DATABASE_*` URLs |
| Supabase **SQL Editor** | run one `CREATE ROLE` block once | the three runtime roles |
| `make_env.ps1` (included) | generates role passwords, the SQL block, the Fernet key, `backend\.env` | everything local + the Render paste sheet |
| **console.groq.com → API Keys** (free) | `gsk_...` key | `MP_LLM_API_KEY` (optional — without it the AI analyst runs deterministic) |
| **dash.cloudflare.com → R2 → Manage API tokens** (optional) | bucket, endpoint, access keys | durable evidence storage (optional) |

> **Important:** MarketPulse does **not** use Supabase's "anon" / "service_role"
> API keys at all. It connects to the PostgreSQL database directly with four
> database roles. The Supabase keys on the "API Keys" page are not needed.

---

## 1. Apply the four fixes to your local repo

The CI failure screenshot was `test_url_checks_name_the_missing_required_urls`
failing with `['fail', 'ok'] == ['fail', 'fail']`. Three deeper bugs were found
behind it — see `FIX_REPORT.md` for the full story.

**Option A (recommended) — copy the fixed files over your repo:**

```powershell
# From your Downloads folder, with your repo checked out at C:\code\marketpulse-ai
Expand-Archive -Path .\marketpulse_fixed_files.zip -DestinationPath C:\code\marketpulse-ai -Force
```

**Option B — apply the patch:**

```powershell
cd C:\code\marketpulse-ai
git apply --check .\marketpulse_fixes.patch   # dry-run: prints nothing when clean
git apply .\marketpulse_fixes.patch
```

The four files changed:

| File | Why |
| --- | --- |
| `backend/tests/unit/test_check_setup.py` | the unit test leaked CI's job-level `MP_DATABASE_DIRECT_URL` env var into `Settings`; it now pins every URL field → hermetic |
| `backend/src/marketpulse/worker/app.py` | broker-mode worker never assigned `_sender` (NameError killed the dispatcher loop) + retry sends used the dramatiq 1.x `send_with_options` signature (kwargs landed in message options → TypeError on every delayed delivery) |
| `frontend/src/app/AppShell.tsx` | v10 `AnimatePresence mode="wait"` double-mounted lazy pages when queries settled mid-enter, wiping typed form data |
| `frontend/e2e/walkthrough.spec.ts` | two stale assertions/races fixed (wait for the /import page h1; catalogue price is rendered "USD 999.00" in v10) |

---

## 2. Create `backend\.env` with PowerShell

```powershell
cd C:\code\marketpulse-ai
powershell -ExecutionPolicy Bypass -File .\make_env.ps1
```

The script asks for:

1. **Supabase project reference** — from the pooler username `postgres.<project-ref>`.
2. **Session pooler host** — like `aws-0-eu-central-1.pooler.supabase.com`.
3. **Supabase database password** — the one you set when creating the project.
4. **(Optional) Groq API key** — Enter to skip; the analyst then runs deterministic.

It then prints a `CREATE ROLE` block — **paste it once into Supabase → SQL Editor → Run**:

```sql
CREATE ROLE marketpulse_app         LOGIN NOINHERIT NOBYPASSRLS PASSWORD '<generated>';
CREATE ROLE marketpulse_provisioner LOGIN NOINHERIT NOBYPASSRLS PASSWORD '<generated>';
CREATE ROLE marketpulse_webhook     LOGIN NOINHERIT NOBYPASSRLS PASSWORD '<generated>';
```

Files written:

- `backend\.env` — UTF-8 **no BOM**, LF endings (the format python-dotenv reads reliably).
- `marketpulse-render-values.private.txt` — the values to paste into Render (auto-added to `.gitignore`).

### Every key in your new `.env`

| Key | Value / source |
| --- | --- |
| `MP_ENVIRONMENT` | `local` locally; Render sets `production` (blueprint) |
| `MP_LOG_LEVEL` / `MP_LOG_JSON` | `INFO` / `false` (Render uses JSON logs via blueprint default) |
| `MP_DATABASE_URL` | Session-pooler URL as `marketpulse_app.<project-ref>` — the API's pooled connection |
| `MP_DATABASE_PROVISION_URL` | Session-pooler URL as `marketpulse_provisioner.<project-ref>` — first-account creation only |
| `MP_DATABASE_WEBHOOK_URL` | Session-pooler URL as `marketpulse_webhook.<project-ref>` — signed-webhook lookups only |
| `MP_DATABASE_DIRECT_URL` | Session-pooler URL as `postgres.<project-ref>` — migrations/role bootstrap only |
| `MP_DB_APP_ROLE` / `MP_DB_APP_PASSWORD` | the app role name + generated password |
| `MP_REDIS_URL` | leave **empty** (thread mode needs no broker) |
| `MP_ENABLE_DEV_TENANT_HEADER` | `false` (mandatory outside local tooling) |
| `MP_EXPOSE_SESSION_TOKEN` | `true` locally only — **forbidden in production** |
| `MP_CORS_ORIGINS` | JSON array — local: `["http://localhost:5173","http://127.0.0.1:5173"]` |
| `MP_CREDENTIALS_KEY` | generated Fernet key (same value on Render) |
| `MP_LLM_PROVIDER` / `MP_LLM_MODEL` / `MP_LLM_BASE_URL` | `auto` / `openai/gpt-oss-120b` / `https://api.groq.com/openai/v1` (blueprint defaults) |
| `MP_LLM_API_KEY` | Groq `gsk_...` or empty |
| `MP_EVIDENCE_DIR` | `data/evidence` locally; `/tmp/evidence` on Render (blueprint) |
| `MP_IMPORT_MAX_UPLOAD_MB` / `MP_IMPORT_MAX_ROWS` | `5` / `5000` |

### Verify locally before pushing

```powershell
cd C:\code\marketpulse-ai\backend
uv run python scripts/check_setup.py      # must end with: All required checks passed
uv run alembic upgrade head               # creates the schema in Supabase (once)
uv run pytest                             # 1165 passed, 46 deselected
uv run pytest -m integration              # exercises the real database
```

---

## 3. Push to GitHub

```powershell
cd C:\code\marketpulse-ai
git status                                # confirm only the 4 fixed files changed
git add backend/tests/unit/test_check_setup.py backend/src/marketpulse/worker/app.py frontend/src/app/AppShell.tsx frontend/e2e/walkthrough.spec.ts
git commit -m "Fix CI unit-test hermeticity, worker broker mode, page remounts, e2e walkthrough"
git push origin main
```

CI then runs: ruff → format → mypy → unit pytest → app-role bootstrap →
migration → integration tests → pip-audit → frontend (lint/typecheck/test/build/audit)
→ e2e browser walkthrough. All gates were run locally against the same shapes
(1165 unit / 45 integration / e2e passed twice) — see `FIX_REPORT.md`.

---

## 4. Render — every key and where it comes from

Render → **New → Blueprint** → pick your repo `bekalutamene160-byte/marketpulse-ai`,
branch `main`. Render reads `render.yaml` and shows the two services. The
**"Specified configurations"** form lists every env var — the `sync: false` ones
are the ones you fill. Do it in this order:

### 4.1 `marketpulse-api` (web service) — fill these

| Key | Where the value comes from |
| --- | --- |
| `MP_DATABASE_URL` | `marketpulse-render-values.private.txt` — the `marketpulse_app.<project-ref>` Session-pooler URL |
| `MP_DATABASE_PROVISION_URL` | same file — `marketpulse_provisioner.<project-ref>` URL |
| `MP_DATABASE_WEBHOOK_URL` | same file — `marketpulse_webhook.<project-ref>` URL |
| `MP_DATABASE_DIRECT_URL` | same file — `postgres.<project-ref>` URL (owner; used by the boot migration) |
| `MP_CREDENTIALS_KEY` | same file — the Fernet key (`make_env.ps1` generated it; keep it identical to local) |
| `MP_LLM_API_KEY` | console.groq.com → API Keys → `gsk_...` (or leave empty → deterministic analyst) |
| `MP_EVIDENCE_S3_BUCKET` / `MP_EVIDENCE_S3_ENDPOINT_URL` / `MP_EVIDENCE_S3_ACCESS_KEY_ID` / `MP_EVIDENCE_S3_SECRET_ACCESS_KEY` | optional — Cloudflare R2 (dash.cloudflare.com → R2 → Manage API tokens). Leave empty on the free tier; `MP_EVIDENCE_LOCAL_OK_IN_PRODUCTION=true` is already set |
| `MP_CORS_ORIGINS` | **JSON array**, exact frontend origin, no trailing slash: `["https://marketpulse-frontend.onrender.com"]` — adjust to the URL Render actually assigns |
| `MP_PUBLIC_BASE_URL` | the API's own URL: `https://marketpulse-api.onrender.com` |

Already set by the blueprint (no action): `MP_ENVIRONMENT=production`,
`MP_AUTO_MIGRATE=true`, `MP_WORKER_INPROCESS=true`, `MP_THREAD_CONSUMERS=1`,
`MP_LLM_PROVIDER=auto`, `MP_LLM_MODEL=openai/gpt-oss-120b`,
`MP_LLM_BASE_URL=https://api.groq.com/openai/v1`, `MP_EVIDENCE_DIR=/tmp/evidence`,
`MP_EVIDENCE_LOCAL_OK_IN_PRODUCTION=true`, `MP_DB_KEEPALIVE_SECONDS=60`.

### 4.2 `marketpulse-frontend` (static site) — fill this

| Key | Value |
| --- | --- |
| `VITE_API_BASE_URL` | `https://marketpulse-api.onrender.com` (no trailing slash) |

### 4.3 Order matters (two-step fill)

1. First deploy with `MP_CORS_ORIGINS` as a guess and leave `MP_PUBLIC_BASE_URL` /
   `VITE_API_BASE_URL` pointing at Render's **default** service names
   (`https://marketpulse-api.onrender.com` / `https://marketpulse-frontend.onrender.com`).
2. After the first deploy, open each service's **Settings → Instances** and copy
   the exact `onrender.com` URL Render assigned.
3. Edit the env vars to the exact URLs → **Save** → both services redeploy
   automatically.

> `MP_CORS_ORIGINS` MUST be valid JSON: `["https://..."]`. A bare URL fails
> Settings validation at boot (`error parsing value for field "cors_origins"`).

### 4.4 Verify the deployment

```powershell
# API health (after the deploy goes green; first boot may take a minute)
curl.exe -s https://marketpulse-api.onrender.com/api/v1/health/live
curl.exe -s https://marketpulse-api.onrender.com/api/v1/health/ready

# Frontend
start https://marketpulse-frontend.onrender.com
```

Then in the browser: register the owner account → create a category → connect
the demo store or import a CSV → check Monitoring. The API log should show the
Alembic boot migration (`MP_AUTO_MIGRATE=true`) followed by
`Application startup complete`.

### 4.5 Free-tier behaviour (from the blueprint)

- The worker runs **inside** the web service (`MP_WORKER_INPROCESS=true`) — no
  Redis service needed; PostgreSQL outbox drives it.
- Render Free sleeps after inactivity; the first visitor pays a cold start.
- Evidence bytes live on the ephemeral filesystem unless you set the R2 keys.
- `MP_DATABASE_DIRECT_URL` uses the **Session pooler** too — Supabase's direct
  endpoint can require IPv6, which Render Free may not provide.

---

## 5. Daily-driver PowerShell reference

```powershell
# --- one-time tooling (if not installed yet) ---
winget install Astral-sh.Uv            # uv
winget install OpenJS.NodeJS.LTS       # Node 22+
git --version                          # Git

# --- environment ---
cd C:\code\marketpulse-ai\backend
uv sync --locked                       # install locked dependencies
Copy-Item ..\make_env.ps1 .            # (if you keep the script outside the repo)
powershell -ExecutionPolicy Bypass -File .\make_env.ps1   # or run from repo root
uv run python scripts/check_setup.py   # the setup doctor

# --- local run (four processes; or use the shipped launcher) ---
cd C:\code\marketpulse-ai
powershell -ExecutionPolicy Bypass -File .\start_demo.ps1
# opens API :8000 + worker + demo store :8901 + Vite :5173, then follow
# docs\LIVE_DEMO_GUIDE.md; store admin password lands in nexatech-store\.env

# --- tests ---
cd C:\code\marketpulse-ai\backend
uv run pytest                          # unit (integration deselected)
uv run pytest -m integration           # real-database gate
uv run ruff check .                    # lint
uv run ruff format --check .           # formatting
uv run mypy                            # types
uv run pip-audit --skip-editable       # dependency audit

# --- frontend ---
cd C:\code\marketpulse-ai\frontend
npm ci; npm run lint; npm run typecheck; npm test; npm run build

# --- ship ---
cd C:\code\marketpulse-ai
git add -A; git commit -m "..."; git push origin main
```
