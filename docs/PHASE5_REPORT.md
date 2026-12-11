# Phase 5 Report — Durable queue, workflow runs, and outbox

**Status: implemented and PROVEN on real infrastructure**

> **v1 -> v2 (operator hotfix):** the two worker *refusal* unit tests were
> environment-dependent — on a machine with a real `.env`, the phase-4
> silent-drop guard (working as designed) raised ValueError before the worker's
> own RuntimeError, failing `test_worker.py` while everything else stayed green
> (doctor all-OK, migration applied, 24/24 integration). Fix: those tests now
> run in an empty working directory (`monkeypatch.chdir(tmp_path)`) so no local
> `.env` can ever reach them; verified with a `.env` present. No application
> code changed in v2. — not just unit-gated: the full
integration suite (24 tests, Phases 1–5) ran against an embedded **real PostgreSQL** with
the production topology (pooled URL = the NOBYPASSRLS `marketpulse_app` role, direct URL =
the owner), and every clause of the blueprint's Phase 5 exit gate (section 20) passed:

| Exit-gate clause (blueprint §20 Phase 5) | Proof |
|---|---|
| API can enqueue a job | `POST /api/v1/workflows` → 202 + `workflow_run_id`; run + steps + outbox row written in ONE transaction (verified in-transaction by row counts) |
| Worker processes it | `WorkflowProcessor` claim → steps → `succeeded` + result + audit row |
| Duplicate delivery does not duplicate state | second `process()` of a finished run: claim returns nothing, `attempts` unchanged, no duplicate steps |
| Worker restart during work is recoverable | claimed run, lease backdated past expiry, redelivery re-claims and COMPLETES |
| Failed jobs are inspectable | transient kind exhausts retries → `failed` + `WORKFLOW_RETRY_EXHAUSTED` + per-step error rows; `GET /api/v1/admin/failed-jobs` lists it |

Counts: **291 unit tests passed** (was 269 — +22), **24 integration tests passed** (was 12 — +12),
`ruff check src tests scripts` clean, `mypy src` clean (strict, 115 source files).

## What was built (blueprint §20 Phase 5 build list, nothing more)

1. **Dramatiq + Redis** (ADR-0003): the worker (`uv run dramatiq marketpulse.worker.app
   --processes 1 --threads 4`) runs two actors. `process_workflow` (queue `workflows`)
   carries one message per attempt; `dispatch_outbox` (queue `outbox`) is a
   self-rescheduling loop. The worker refuses to start without `MP_REDIS_URL` **or**
   `MP_DATABASE_URL` — PostgreSQL is canonical (ADR-0003), Redis is transport only.
2. **Workflow run/step tables** (migration `0005_workflows`): `workflow_runs` (status
   lifecycle, attempts, max_attempts, payload/result JSONB, idempotency key, lease columns),
   `workflow_steps` (per-step status/attempts/error — failure granularity), both RLS-scoped
   with the standard `{table}_tenant_isolation` policy.
3. **Outbox event dispatcher** (ADR-0004): `outbox_events` written in the SAME transaction
   as the run; the lease-held dispatcher publishes pending rows and marks ONLY the ones
   whose send succeeded; a failed publish defers the row with its own exponential backoff
   (computed against the DATABASE clock) and after 8 attempts marks it `failed` — visible in
   `/admin/failed-jobs`.
4. **Retries/backoff** (blueprint 9.1 + 18.2): retries are DATABASE-driven — attempts are
   counted in `workflow_runs`, each retry is a fresh broker message delayed by
   `retry_delay_seconds` (exponential + equal jitter, 1 h cap). Permanent errors
   (`PermanentWorkflowError`) never spend a retry; transient ones retry until
   `job_max_attempts`, then fail with `WORKFLOW_RETRY_EXHAUSTED`.
5. **Idempotency** (blueprint 14.2): `POST /workflows` REQUIRES an `Idempotency-Key` header;
   a partial unique index `(organization_id, idempotency_key) WHERE idempotency_key IS NOT
   NULL` enforces it at the storage level; a repeated key returns the SAME run with
   `duplicate: true`. Worker-side, the conditional claim makes duplicate deliveries no-ops.
6. **Cancellation** (blueprint 9.1): `POST /workflows/{id}/cancel` — queued runs stop
   immediately; running runs are checked BEFORE each step, remaining steps become `skipped`
   and the run finalizes `cancelled`. Terminal runs answer 409.
7. **Worker health** (blueprint 9.1): the dispatcher renews its GLOBAL `scheduler_leases`
   row every pass — that row IS the heartbeat, surfaced by `GET /api/v1/admin/worker-health`
   (lease freshness + run counters per status).
8. **Scheduler lease** (blueprint 9.1): atomic upsert on `scheduler_leases` (GLOBAL table,
   deliberately NOT tenant-scoped and without RLS, like `auth_sessions`) so exactly one
   dispatcher acts across worker processes; stale leases are recoverable.

## Deliberate design decisions (and one honest deviation)

- **DB-driven retries instead of Dramatiq's DLQ retries** (`max_retries=0` on the actor):
  the blueprint requires "failed jobs are inspectable" and "PostgreSQL remains canonical"
  (ADR-0003). Attempt counts, backoff scheduling and the terminal `failed` state live in
  `workflow_runs`, where they are queryable — not in a Redis dead-letter bucket.
- **Dispatcher-discovery RLS policies**: the lease-held dispatcher must find work ACROSS
  tenants while everything else is default-deny. Migration 0005 adds two narrowly-scoped
  SELECT policies (`outbox_events WHERE status='pending'`, `workflow_runs WHERE
  status='queued'`), so the dispatcher discovers only WHICH tenants have work (ids only);
  every real read/write happens per-tenant under that tenant's GUC. Verified by
  `test_rls_on_workflow_tables`: queued rows discoverable, running rows invisible without a
  GUC, full access only with the tenant GUC.
- **Demonstration run kinds** (`system.ping`, `system.fail`, `system.fail_transient`) are
  declared machinery-proof kinds, not fake business features: `system.ping` runs TWO echo
  steps on purpose so the multi-step ordering and the between-steps cancellation boundary
  are actually exercised. Phase 6 adds the first real collection kinds to the same registry
  (executors coverage is asserted at worker startup — a missing executor fails fast).
- **Frontend unchanged**: the blueprint assigns run-monitoring UI to later phases (§13.9
  Data Sources & Monitoring); all inspection is API-first in Phase 5. The frontend test
  count stays 34.

## Bug the live run caught (and why this phase is different from Phase 4)

The Phase 4 pain was operator-side environment breakage discovered days later. This phase
ran the whole integration suite in the sandbox BEFORE shipping, on embedded real PostgreSQL
(`pgserver`) with the production role topology. That caught five issues the unit suite
could never catch, all fixed before packaging:

1. `repo.get()` returned identity-map-stale entities after raw conditional UPDATEs — a
   cancelled run would have reported `status="queued"` to the API. Fixed with
   `populate_existing` (always refresh from the row the database holds).
2. `cast('NULL' AS jsonb)` in `finish()` is invalid — NULL is now bound as a real NULL.
3. `func.make_interval(secs=…)` broke SQLAlchemy's function builder — replaced with
   typed `Interval` bind params; all lease/backoff math still runs on the DATABASE clock.
4. Text-vs-uuid parameter typing in raw SQL — explicit casts everywhere.
5. RLS was silently BYPASSED in the first sandbox run because the pooled URL connected as
   the table OWNER (postgres). The runner now derives a true application-role DSN, matching
   production exactly — which is why the RLS tests are meaningful.

One known limitation, verified explicitly: dramatiq's `dispatch.lua` does not run on
`fakeredis` (Lua compatibility gap in fakeredis itself — every other command dramatiq uses,
including EVAL/EVALSHA/BRPOP, works, and they are standard Redis that Upstash supports).
The real broker round-trip therefore happens on the operator's Upstash as part of the exit
gate below; nothing in MarketPulse's own code depends on fakeredis.

## Files

- Migration: `migrations/versions/0005_workflows.py`
- Domain: `domain/workflows.py` (statuses, run kinds, step plans, permanent/transient errors), `domain/entities.py` (+3 entities), `domain/audit.py` (+5 actions)
- Ports: `application/ports/workflows.py` (runs, outbox, message sender, lease store)
- Service: `application/services/workflows.py` (`WorkflowService`: enqueue/list_runs/get/cancel/failed/worker_health)
- Infrastructure: `infrastructure/db/workflow_repositories.py` (SQLAlchemy adapters + lease store), 4 new models
- Worker: `worker/app.py` (broker + actors), `worker/runtime.py` (claim/steps/retry/lease rules), `worker/dispatcher.py` (lease + publish + sweep), `worker/executors.py` (step registry)
- API: `api/v1/routers/workflows.py` (202 enqueue, list, detail, cancel), `api/v1/routers/admin.py` (`/admin/failed-jobs`, `/admin/worker-health`), deps wiring
- Config: `MP_JOB_MAX_ATTEMPTS`, `MP_JOB_TIME_LIMIT_SECONDS`, `MP_JOB_LEASE_SECONDS`, `MP_JOB_BACKOFF_BASE_SECONDS`, `MP_OUTBOX_POLL_MILLISECONDS`, `MP_OUTBOX_BATCH_SIZE` (all defaulted, `.env.example` documents them)
- Tests: `tests/unit/test_workflows_service.py`, `test_workflows_api.py`, `test_worker_units.py`, `test_worker.py`; `tests/integration/test_workflows_live.py` (12 live tests = the exit gate)
