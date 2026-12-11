# Live demo guide — the whole platform on localhost, end to end

Five processes run side by side: the API, the worker (Redis-backed), the demo store, the
frontend dev server — plus PostgreSQL. Follow the steps IN ORDER. Total setup ≈ 10 minutes.

## 0) Prerequisites

- Python 3.12+ and `pip install uv`
- Node 22.22.2+, 24.15.0+, or 26+ (required by the locked jsdom/undici toolchain)
- PostgreSQL: a Neon free database (easiest) OR local Postgres. You need TWO connection
  strings: a **pooled** URL (Neon's "Pooled connection") and a **direct** URL (Neon's "Direct
  connection"); with local Postgres use the same URL for both.
- Redis: the worker needs it. Either a free Redis Cloud URL (`rediss://…`) or local Docker:
  `docker run -d --name mp-redis -p 6379:6379 redis:7` → `redis://localhost:6379/0`
- Ports used: 8000 (API), 5173 (frontend), 8901 (demo store).

## 0b) One-command setup (recommended)

From the extracted zip root (the folder that directly contains `backend\`,
`frontend\`, `nexatech-store\`):

```powershell
.\setup.cmd        # or: powershell -ExecutionPolicy Bypass -File .\setup.ps1
```

It asks for your three connection strings, **accepts the paste shapes you
actually have** (a doubled `MP_DATABASE_URL=` prefix, a whole
`redis-cli --tls -u ...` command), generates the Fernet key, writes
`backend\.env` in the right encoding, and then runs the ENTIRE exit-gate chain —
role bootstrap, migrations, doctor, 831 unit tests, the live-database suite, the
store suite, and the frontend lint/typecheck/tests — stopping at the first
failure with a targeted hint. Press Enter at any prompt to keep a value from a
previous run. Re-running is safe.

If both pasted strings use the same role (Neon's **Connect** dialog default —
the owner role), setup creates a dedicated least-privilege app role
(`marketpulse_app`, NOBYPASSRLS) for you and rewrites the pooled URL to use it:
the app never runs as the owner, so row-level security stays enforced. Nothing
to set up manually in the Neon console.

Setup also probes that the target database actually accepts table creation —
Neon databases created through the console dashboard can be owned by Neon's
internal role, where connecting works but every `CREATE` fails. If the probe
fails, setup switches both URLs to the branch's default database (`neondb`)
automatically and says so.

If it reports `password authentication failed for user 'neondb_owner'`, your
Direct-connection password has changed: copy the "Direct connection" string
from the Neon console **Connect** dialog again and re-run `.\setup.cmd`.

Start the four demo processes afterwards with:

```powershell
.\start_demo.cmd   # opens API / worker / store / frontend in separate windows
```

## 1) Configure and bootstrap the backend (once)

```powershell
cd marketpulse-ai\backend
copy .env.example .env
# Edit .env and fill in:
#   MP_DATABASE_URL, MP_DATABASE_DIRECT_URL  (your two Postgres URLs)
#   MP_REDIS_URL                             (your Redis URL)
#   MP_CREDENTIALS_KEY                       (generate once:
#     python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())")
uv sync --frozen
uv run python scripts/db/bootstrap_app_role.py    # sets the marketpulse_app role to MP_DB_APP_PASSWORD (idempotent)
uv run python scripts/check_setup.py              # doctor: env + DB + roles
uv run alembic upgrade head                       # all migrations (001..0015)
```

`check_setup.py` must end green before you continue.

## 2) Start the five processes (five terminals)

> Instead of the four command windows below you can simply run
> `.\start_demo.cmd` from the zip root — it opens API, worker, store and
> frontend in separate windows for you.

```powershell
# Terminal 1 — API
cd marketpulse-ai\backend
uv run --no-sync uvicorn marketpulse.main:create_app --factory --reload --port 8000

# Terminal 2 — worker (runs workflow steps AND the outbox dispatcher; needs Redis)
cd marketpulse-ai\backend
uv run --no-sync dramatiq marketpulse.worker.app --processes 1 --threads 4

# Terminal 3 — demo store
cd marketpulse-ai\nexatech-store
uv sync
uv run --no-sync uvicorn nexatech_store.main:app --port 8901

# Terminal 4 — frontend
cd marketpulse-ai\frontend
npm ci
npm run dev

# (optional checks) Terminal 5:
curl http://localhost:8000/api/v1/health/live
curl http://localhost:8901/healthz
```

Open the UI at <http://localhost:5173> and register the owner account
(Register → your email + password → you become the workspace owner).

## 3) Create a category (one time)

UI → **Catalogue** → create a category named "Laptops" (slug `laptops`). The demo store's
products validate against it.

## 4) Connect the NexaTech demo store

UI → **Sources** → card **"Connect an API store (WooCommerce-shaped)"**:

- Store name: `NexaTech demo store`
- Store base URL: `http://localhost:8901`
- Consumer key: `ck_nexatech_demo`
- Consumer secret: `cs_nexatech_demo`

Click **Connect**. MarketPulse stores the credentials encrypted and shows:

- the **delivery URL** — `http://localhost:8000/api/v1/webhooks/woocommerce/<source_id>`
- the **one-time webhook secret** — copy it NOW; it is never shown again (rotate later if
  needed from the API-store card).

Click **Inspect store** → the API inspection report shows
`demo data labelled` (every probed product carries `is_demo_data=true`) plus price coverage.
Then pick the category **Laptops** and click **Approve**.

## 5) Register the webhook in the STORE's admin

Open <http://localhost:8901/admin> (Basic auth: username `admin`, password from
`nexatech-store\.env`) → **Webhooks**:

- delivery URL: the delivery URL from step 4
- secret: the one-time secret from step 4
- topic: `product.updated`

Click **Register webhook**. The store now signs every delivery with that secret
(`X-WC-Webhook-Signature = base64(HMAC-SHA256(raw body, secret))`, plus Topic / Delivery-ID /
Timestamp headers).

## 6) THE EXIT GATE — change a price

In the authenticated local store admin, find **NexaBook Pro 15** (currently $1200.00), enter `1080.00`, click
**Change price**. The store saves the price, delivers the signed `product.updated` webhook,
and shows the delivery result (HTTP 202 = accepted).

Within a second or two, MarketPulse:

1. verifies the signature (constant-time, BEFORE parsing),
2. dedupes on (source, delivery id) — a RE-delivery of the same id answers `200 duplicate`
   with no work,
3. enqueues ONE `api.reconcile` run; the worker RE-FETCHES product 42 through the authorized
   API (never trusting the webhook body), stores the raw response as evidence, imports the
   observation — the previous price $1200.00 is RETAINED in history, $1080.00 becomes current,
4. fires EXACTLY ONE "customer source data changed" alert with before/after evidence.

See it everywhere:

| Where | What you see |
| --- | --- |
| UI → **Notifications** | the alert: `1200.00 → 1080.00`, source "NexaTech demo store" |
| UI → **Price intelligence** | the product's history with both observations |
| UI → **Monitoring** | the `api.reconcile` run succeeded (workflow runs) |
| UI → **Sources** → the API store card | webhook delivery receipts (accepted, signature valid) |
| Store admin → Delivery log | the delivery with its response status |

## 7) Honesty checks (try these!)

- **Duplicate delivery**: register the SAME webhook again? No — instead repeat the SAME price
  change (1200.00 → 1080.00 is already saved; set 1080.00 again). The webhook is delivered,
  verified, deduped/enqueued, and the reconcile finds NO change — no new observation, no new
  alert. Delivering the same delivery id twice answers `duplicate:true`.
- **Wrong secret**: delete the webhook in the store admin, re-register it with a WRONG secret,
  change a price → the store logs the delivery; MarketPulse rejects it with 401 BEFORE
  parsing, no run is enqueued, and the event log (Sources → API store → receipts; or
  `GET /api/v1/sources/api/<id>/webhook-events`) records `signature_valid=false`. Fix the
  secret and it works again.
- **Worker down**: stop Terminal 2, change a price → the webhook is accepted (run queued) but
  nothing reconciles; Monitoring shows the run queued. Restart the worker and it completes.
- **Store down**: stop Terminal 3, use Sync catalogue on the API store → the run fails with a
  transient error code, retries with backoff, and the source shows failing health (never
  silently "current").

## 8) Run the automated proof

```powershell
cd marketpulse-ai\backend
uv run pytest -m integration    # the live suite incl. the §8.8 chain end to end
cd ..\nexatech-store
uv run pytest                   # the store's own suite
```

## Troubleshooting

- `credential operations refused` → `MP_CREDENTIALS_KEY` is unset in backend/.env.
- `401` in the store's delivery log → the secret in the store admin doesn't match; re-register
  with the correct one (or rotate from the API-store card in MarketPulse and re-register).
- Runs stay `queued` → the worker isn't running or `MP_REDIS_URL` is wrong.
- `relation "webhook_events" does not exist` → run `uv run alembic upgrade head`.
- `relation "users" does not exist` at login → the tables were never created; run `.\setup.cmd`
  (it now bootstraps and migrates BEFORE the doctor checks, so a brand-new database completes).
- `app role ... role has BYPASSRLS` → your URLs use the owner role for the app; run the current
  `.\setup.cmd` — it creates the dedicated `marketpulse_app` role and rewrites the pooled URL.
- `permission denied for schema public` → the database in your strings is not owned by your
  role (a Neon dashboard-created database). The current `.\setup.cmd` probes for this and
  switches both URLs to the branch's default database (`neondb`) automatically.
- The store can't reach MarketPulse → the delivery URL must be the API's origin
  (`http://localhost:8000/...`), NOT the frontend's 5173.
