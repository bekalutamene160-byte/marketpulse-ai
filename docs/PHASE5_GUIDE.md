# Phase 5 Guide — durable workflows (upgrade from phase4-v5 to phase5-v1)

Everything below is single-line PowerShell, paste-safe (no multi-line blocks — that is what
corrupted the .env during Phase 4). The .env you built with `make_env.py` survives unpacking
and needs NO changes: all new Phase 5 settings have defaults.

```powershell
# 1) Unpack the new code over your folder and enter the backend
Expand-Archive "$env:USERPROFILE\Downloads\marketpulse-ai-phase5-v2.zip" "$env:USERPROFILE\Desktop\marketpulse-ai-p4" -Force
cd "$env:USERPROFILE\Desktop\marketpulse-ai-p4\marketpulse-ai\backend"

# 2) Verify the environment (same doctor as before; Redis now shows as the worker transport)
uv run python scripts/check_setup.py   # must end with: All required checks passed

# 3) Apply the new migration (adds workflow_runs, workflow_steps, outbox_events, scheduler_leases)
uv run alembic upgrade head            # expect: Running upgrade 0004 -> 0005

# 4) Unit gates (no database needed)
uv run pytest                          # expect: 291 passed, 24 deselected

# 5) THE PHASE 5 EXIT GATE (live Neon + Upstash, ~8 minutes)
uv run pytest -m integration           # expect: 24 passed (12 Phase 1-4 + 12 Phase 5)
```

## Running the system: TWO processes now

Phase 5 adds the durable worker. Open a SECOND terminal for it (keep the API running in the
first as before):

```powershell
# Terminal 1 (as before):
uv run uvicorn marketpulse.main:create_app --factory --reload

# Terminal 2 (NEW in Phase 5):
uv run dramatiq marketpulse.worker.app --processes 1 --threads 4
```

The worker needs BOTH `MP_REDIS_URL` (transport) and `MP_DATABASE_URL` (durable state) and
refuses to start with a precise error message when either is missing. On startup it prints
nothing dramatic — the dispatcher loop kicks in and drains the outbox every
`MP_OUTBOX_POLL_MILLISECONDS` (default 1 s).

## See it end to end (the demo the exit gate proves)

Sign in at http://localhost:5173, then from the API docs (http://localhost:8000/docs, local
only) or any HTTP client call:

```powershell
# Enqueue (202 + workflow_run_id; Idempotency-Key is REQUIRED - blueprint 14.2).
# Easiest interactive way: the /docs "POST /api/v1/workflows" form - add the header
#   Idempotency-Key: demo-1   and the body   {"run_kind": "system.ping", "payload": {"hello": 1}}
```

Then watch it process itself: the dispatcher publishes the outbox event, the worker claims
the run and executes the two `echo` steps, and the run turns `succeeded`:

```powershell
# Inspect (owner/admin): the failed-jobs and worker-health views
uv run python -c "import requests" # (if needed) - or simply open in the browser:
#   http://localhost:8000/api/v1/workflows                  (list, newest first)
#   http://localhost:8000/api/v1/workflows/{id}             (run + per-step outcomes)
#   http://localhost:8000/api/v1/admin/worker-health        (lease freshness = worker heartbeat)
#   http://localhost:8000/api/v1/admin/failed-jobs          (failed runs + failed outbox rows)
```

Demonstration kinds available in Phase 5 (machinery proofs, not business features):
`system.ping` (succeeds, two steps), `system.fail` (permanent failure, NO retry,
inspectable), `system.fail_transient` (retries with backoff until `MP_JOB_MAX_ATTEMPTS`,
then fails with `WORKFLOW_RETRY_EXHAUSTED`). Cancel with
`POST /api/v1/workflows/{id}/cancel` — queued stops immediately, running stops at the next
step boundary.

## What changed under the hood (one paragraph each)

**Idempotency**: every enqueue carries your `Idempotency-Key`; the same key returns the same
run with `duplicate: true` and creates nothing. Inside the worker, every delivery starts
with a conditional claim (queued, or running-with-expired-lease) — a duplicate delivery
claims nothing, which is what makes redelivered messages harmless.

**Recovery**: a claimed run holds a lease (`MP_JOB_LEASE_SECONDS`, renewed between steps).
If the worker dies mid-run, the lease expires and the next delivery re-claims the run —
nothing is lost. If a broker message is lost entirely (crash between the database commit
and the send), the dispatcher's sweep re-sends messages for queued runs untouched for
twice the lease window; duplicates are no-ops.

**Failures**: permanent errors never retry; transient errors retry with exponential backoff
+ jitter, counted in PostgreSQL, and land in `/admin/failed-jobs` with their full error
context. The outbox has its own retry budget for publish failures.

## Troubleshooting

| Symptom | Meaning / fix |
|---|---|
| `MP_REDIS_URL is not set` at worker start | the worker needs the Upstash URL; `uv run python scripts/make_env.py` prompts for it |
| `MP_DATABASE_URL is not set` at worker start | the worker also needs the pooled app-role URL (durable state lives in PostgreSQL, ADR-0003) |
| Runs stay `queued` | the worker is not running, or Redis is unreachable — check `/admin/worker-health`: a STALE `outbox_dispatcher` lease means no live worker |
| `409 CONFLICT` on cancel | the run already finished (`succeeded`/`failed`/`cancelled`) — terminal runs cannot be cancelled |
| `422` with "Unknown run_kind" | the kind is not in the closed set (`system.ping`, `system.fail`, `system.fail_transient` until Phase 6) |
| Integration tests skip | `MP_DATABASE_URL` / `MP_DATABASE_DIRECT_URL` missing — re-run `uv run python scripts/make_env.py` |
| Upstash "connection limit" errors | the worker's pool is small; keep `--processes 1` locally (blueprint 19.1) |
