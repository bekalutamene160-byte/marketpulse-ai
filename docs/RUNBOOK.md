# Runbook — MarketPulse AI operations

Quick, safe procedures for the operator (Windows/PowerShell primary; the project's own scripts are cross-platform).

## 0. Doctor first

```powershell
cd backend
uv run python scripts/check_setup.py     # environment, DB/Redis reachability, roles
```

Fix everything it reports before anything else.

## 1. Fresh setup / migration

```powershell
cd backend
# one-time: bootstrap least-privilege roles (idempotent)
$env:MP_DATABASE_DIRECT_URL = "<owner URL from Neon>"
$env:MP_DATABASE_PROVISION_URL = "postgresql://marketpulse_provisioner:<pw>@<host>/<db>?sslmode=require"
$env:MP_DATABASE_WEBHOOK_URL = "postgresql://marketpulse_webhook:<pw>@<host>/<db>?sslmode=require"
$env:MP_DB_APP_PASSWORD = "<app role password>"
uv run python scripts/db/bootstrap_runtime_roles.py
uv run python scripts/db/bootstrap_app_role.py
uv run alembic upgrade head
```

## 2. Configure the LLM (optional — deterministic fallback needs nothing)

```powershell
cd backend
uv run python scripts/configure_llm.py
# choose openai_compatible, enter model + base URL, paste the API key (hidden)
```

Restart API and worker afterwards. A *configured* provider is only considered live after the first successful run — the UI says exactly that.

## 3. Daily start (demo/local)

`start_demo.cmd` (or `start_demo.ps1`) launches API, worker, and the NexaTech demo store. Ports: API 8000, Vite 5173, store 8901.

## 4. Health checks

- `GET /api/v1/health/ready` — platform readiness (DB + config).
- Monitoring page — worker heartbeat (scheduler lease), outbox backlog, failed runs, **Research provider health**.
- Overview page — business counts + data freshness per surface.

## 5. Common incidents

### A source stopped collecting
1. Monitoring → failed runs: read the error category (timeout / blocked / policy).
2. The system already backed off; do not force-sync repeatedly.
3. If the site now requires JS: install the scraper extra (`uv sync --extra scraper && uv run playwright install chromium`) and retry once.
4. Still failing after the backoff window? Pause the source, fix or replace it; observations are never fabricated.

### Outbox backlog grows
- Check the worker is running (Monitoring → Worker: Live) and Redis is reachable.
- The dispatcher self-heals; if rows stay `failed`, read `last_error` on the outbox row and fix the cause, then replay via the Workflows page (REPLAY is audited).

### A workflow is stuck `running`
- A run whose lease expired is recoverable: the next delivery claims it. If none is scheduled, use Workflows → Replay (idempotent: the claim guard prevents duplicate side effects).

### Analyst answers without citations
- This should never happen; report it. Check the run's tool calls on the Analyst page (Execution history → Details) and the eval suite:
  `uv run python scripts/evals/run_analyst_evals.py --api http://127.0.0.1:8000 --email <user> --password <pw>`
- 109/109 pass on the deterministic provider; a real-LLM deployment must be gated by the same suite.

### Redis down
- API stays up (reads, auth, catalogue). New background work pauses (outbox rows stay pending); delivery resumes automatically when Redis returns. Do not run two workers against one queue during recovery.

### Database migration failed halfway
- Alembic runs in a transaction for PostgreSQL DDL: the failed migration rolled back. Fix the cause (usually a role/permission), re-run `uv run alembic upgrade head`.

### Evidence disk/bucket filling
- Local: set `MP_EVIDENCE_RETENTION_DAYS` (worker prunes payload blobs; audit journal and DB rows are never pruned).
- S3: configure a bucket lifecycle rule (the worker logs this honestly; it does not delete S3 objects).

## 6. Backups

- **Neon Postgres:** point-in-time restore is on by Neon; verify the retention window matches your plan.
- **Evidence storage:** local dir or the S3 bucket — include it in your snapshots if you must reproduce raw evidence.
- **Secrets:** never in backups of the repo; `.env` is git-ignored and 0 `.env` files exist in git history.

## 7. Rotating secrets

- LLM key: re-run `scripts/configure_llm.py` with the new key, restart API + worker.
- DB passwords: rotate at the provider, update `backend/.env`, then re-run the two bootstrap scripts (they re-assert grants), restart.
- App encryption key (`MP_ENCRYPTION_KEY`): rotating invalidates stored connector credentials — customers must re-enter them. Plan this as a maintenance window.

## 8. Escalation data to collect

`scripts/evals/last_report.json`, Monitoring page screenshots, the failing run id(s), and the API logs around the request id (structured logs carry it) — enough to reconstruct any failure end to end.
