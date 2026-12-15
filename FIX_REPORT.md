# MarketPulse AI — Fix Report (December 13, 2026)

Scope: the GitHub CI failure you hit after pushing the extracted files, plus
every additional defect the end-to-end verification uncovered. All findings
were reproduced locally before fixing, and every gate was re-run afterwards.

---

## 1. The CI failure you saw

**Symptom** (GitHub Actions, `backend` job, step "Run uv run pytest"):

```
FAILED tests/unit/test_check_setup.py::test_url_checks_name_the_missing_required_urls
AssertionError: assert ['fail', 'ok'] == ['fail', 'fail']
1 failed, 1164 passed, 46 deselected in 51.26s
```

**Root cause — an environment-dependent unit test.** The `ci.yml` `backend` job
exports job-level env vars for its database steps:

```yaml
env:
  MP_DATABASE_DIRECT_URL: postgresql://postgres:postgres@localhost:5432/marketpulse
  MP_DATABASE_URL: postgresql://marketpulse_app:ci-app-role-pw@localhost:5432/marketpulse
```

The test builds its fixture as `Settings(_env_file=None, …, database_url=None)`,
pinning the pooled URL but NOT `database_direct_url`. pydantic-settings therefore
read `MP_DATABASE_DIRECT_URL` from the CI process environment, the doctor's
second URL check reported "ok", and the assertion `['fail', 'fail']` failed.
Locally (no such env vars) the test passed — which is why the earlier repair
session saw 1165 green tests.

**Fix** (`backend/tests/unit/test_check_setup.py`): `_test_settings()` now pins
every URL-bearing field (`database_url`, `database_direct_url`,
`database_provision_url`, `database_webhook_url`, `redis_url`) to `None`. The
doctor's pure rules are asserted exactly as before — the test just can no
longer be influenced by ambient env. Verified: the failure reproduces with the
CI env vars set, and passes after the fix under the same env.

---

## 2. Deeper bugs found while verifying end to end

The repository's own release gate — the Playwright browser walkthrough
(`frontend/e2e/walkthrough.spec.ts`, CI job `e2e`) — has **never run** on this
codebase: it needs the `backend` job to pass first, which your repo never had.
Running it locally exposed three real product bugs:

### 2.1 The worker's broker mode was dead on arrival (`_sender`)

`backend/src/marketpulse/worker/app.py` declares `_sender: WorkflowMessageSender`
at module level and fills it **only** in the thread-mode branch
(`_sender = _thread_runtime.sender`). The broker-mode branch (Redis + dramatiq —
what CI's e2e job uses, and any scaled Render deployment) never assigned it:

- The self-rescheduling `dispatch_outbox` actor crashed on its first pass with
  `NameError: name '_sender' is not defined`;
- with `max_retries=0` the message was dropped, so the loop died after one pass;
- every `workflow.enqueue` outbox event stayed `pending` with
  `dispatch_attempts=0` forever — no workflow run was ever processed.

Reproduced in the live stack: outbox rows stuck pending while Redis sat empty;
manual pass raised the NameError verbatim.

**Fix:** the broker branch now assigns `_sender = _BrokerSender()` before the
dispatcher kick.

### 2.2 Retry/delayed deliveries used the dramatiq 1.x API

After fixing 2.1, the workflow engine dispatched and processed runs — but every
**delayed** delivery (retry backoff) died. dramatiq 2.2.1 changed
`Actor.send_with_options` to take the actor's arguments explicitly
(`args=…, kwargs=…`); bare keyword arguments now land in the message's
`options`. The old call

```python
actor.send_with_options(delay=…, **kwargs)   # dramatiq 1.x shape
```

produced messages with `args: [], kwargs: {}` and the run id / organization id
stuffed into `options` — the worker then failed with
`TypeError: process_workflow() missing 2 required positional arguments`
(visible dead-lettered in Redis with exactly that shape).

**Fix:**

```python
actor.send_with_options(delay=…, kwargs=kwargs)   # dramatiq 2.x shape
```

After both worker fixes the engine processed the full pipeline live:
`api_sync completed (30 records)`, multiple `api_reconciliation completed`.

### 2.3 The v10 page cross-fade wiped typed form data

`frontend/src/app/AppShell.tsx` (v10) wraps routed pages in
`AnimatePresence mode="wait"` with a pathname key. Instrumentation showed the
routed page mounting **twice** on entry — DOM replaced ~60–100 ms after first
paint, exactly when the page's queries settle mid-enter — while the shell stayed
stable. Any fast interaction during that window lost its input: the walkthrough
filled the "Connect an API store" form and the fields emptied, leaving the
Connect button permanently disabled (the failure in your screenshots' e2e job
would have been next after the backend job went green).

**Fix:** keep the per-page entrance fade as a plain keyed `motion.div` and drop
`AnimatePresence` (the exit fade only covered a 140 ms DOM swap). Verified with
instrumentation: one mount, one insights call, all form values retained.

### 2.4 Walkthrough staleness (e2e spec)

Two gate-only issues, both fixed in `frontend/e2e/walkthrough.spec.ts`:

- the `Import` navigation raced the SPA route change: `getByLabel("Source")`
  substring-matched the *previous* page's `AI summary — Sources` section and
  `selectOption` failed instantly. The spec now waits for the destination page's
  own `h1` ("Import CSV") before resolving any control.
- the catalogue price assertion expected the backend's `999.00 USD` ordering;
  the v10 UI renders `USD 999.00` (currency code first). The spec now asserts
  each layer's own format (alert/evidence strings stay backend-composed).

---

## 3. Verification — every gate, locally, against CI-identical shapes

Environment: Python 3.12 (uv, locked deps), PostgreSQL 16.2, Redis 7 (bundled),
Node 24, Playwright chromium — the same shapes CI uses.

| Gate (CI step) | Result |
| --- | --- |
| `uv run ruff check .` | All checks passed |
| `uv run ruff format --check .` | 363 files already formatted |
| `uv run mypy` | Success: no issues found in 208 source files |
| `uv run pytest` (unit, **with CI's env vars set**) | **1165 passed, 46 deselected** |
| app-role bootstrap + `alembic upgrade head` | OK — schema at head (0016) |
| `uv run pytest -m integration` | **45 passed, 1 skipped** (the Redis-service test; CI provides Redis) |
| `uv run pip-audit --skip-editable` | No known vulnerabilities |
| `npm run lint` / `typecheck` / `test` / `build` | all exit 0 |
| `npm audit --audit-level=high` | found 0 vulnerabilities |
| **`npx playwright test`** (full browser walkthrough against API + worker + Redis + demo store + Vite) | **passed, twice** (1.8 min / 1.9 min) |

The e2e run exercises the whole product live: register → login → category →
connect the demo store → one-time webhook secret → store-admin webhook
registration → CSV import → two signed webhook price changes (1200 → 1080 →
999, −7.5%) → alerts + `api.reconcile` runs → Monitoring system status →
catalogue carrying the new price.

---

## 4. Files changed (4)

| File | Change |
| --- | --- |
| `backend/tests/unit/test_check_setup.py` | hermetic `_test_settings()` (pins all URL fields to `None`) |
| `backend/src/marketpulse/worker/app.py` | broker-mode `_sender` assignment + dramatiq 2.x `send_with_options(kwargs=…)` |
| `frontend/src/app/AppShell.tsx` | entrance fade kept; `AnimatePresence mode="wait"` removed (double-mount) |
| `frontend/e2e/walkthrough.spec.ts` | /import arrival wait + v10 price-format assertion |

No test was skipped or weakened, no `Any` was added, no dependency changed;
`uv.lock`, `pyproject.toml` and `.github/workflows/ci.yml` are untouched.

## 5. Known limitations (honest notes)

- The e2e walkthrough ran against the local demo stack; CI's own runner has the
  same shape (postgres + redis services, chromium), so the gate is expected
  green there — but its first run on GitHub is still its first CI run.
- `docs/DEPLOY_RENDER.md` shows `MP_CORS_ORIGINS` as a bare URL in its example
  table; the settings layer requires a JSON array — the guide in
  `RENDER_DEPLOY_GUIDE.md` uses the correct format. (Doc-only mismatch; the
  blueprint's `sync:false` semantics are unaffected.)
- On Render Free, evidence bytes are ephemeral (`/tmp/evidence`) unless the
  optional `MP_EVIDENCE_S3_*` keys are configured.
