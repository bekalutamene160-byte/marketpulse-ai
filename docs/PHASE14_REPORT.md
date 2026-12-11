# Phase 14 Report — NexaTech demo store integration and the webhook/API reconciliation

**Status:** complete, all gates green — **independently re-verified end to end**, including the
§8.8 exit-gate chain running through the REAL worker executor on real PostgreSQL.

**Blueprint:** §20 Phase 14 (+ §7.4/§7.5, §8.8, §12.2, §13.3/ADR-014, §14.1/§14.2, §15.4/§15.6,
FR-010/FR-011/FR-014/FR-044/FR-046/FR-086).

## What was built
- **NexaTech demo store (`nexatech-store/`, separate codebase, zero shared code — ADR-014):**
  WooCommerce-v3-shaped REST (`GET /wp-json/wc/v3/products[/{id}]`, HTTP Basic auth,
  WooCommerce-shaped 401/404 errors), storefront clearly labelled "NexaTech demo store —
  SYNTHETIC DATA", every product carries `meta_data is_demo_data=true` + Brand attribute +
  currency meta, shop-owner admin (price-change form, webhook registration, delivery log),
  JSON state with atomic writes, own pyproject + README + tests (7).
- **Authorized-API connection (FR-010/FR-011/FR-014):** `POST /api/v1/sources/api` (owner) —
  MarketPulse GENERATES the webhook secret and returns it EXACTLY ONCE with the delivery URL;
  both secrets stored as ONE Fernet ciphertext (`source_credentials`, `MP_CREDENTIALS_KEY`,
  key_version for rotation); reads return masked hints only; inspect probes the store through
  the SAME record parser the import uses (reports demo label + price coverage honestly);
  approve binds a category; rotate-webhook-secret; disconnect; audited.
- **Signed webhook receiver (§14.1 + §14.2/§15.6):** `POST /webhooks/woocommerce/{source_id}` —
  outside browser-session auth ONLY because signature verification is enforced: constant-time
  `base64(HMAC-SHA256(raw body, secret))` compare BEFORE parsing, optional replay window
  (`X-WC-Webhook-Timestamp`, `MP_WEBHOOK_REPLAY_WINDOW_SECONDS=300`), closed topic set,
  `webhook_events` row with UNIQUE (source_id, provider_event_id) — redelivery answers
  `200 {duplicate:true}` with NO work (FR-046, dedupe BEFORE work), first delivery enqueues
  ONE `api.reconcile` run → `202 {workflow_run_id, duplicate:false}`. Event log persisted for
  forensics (signature_valid, status, workflow_run_id).
- **Reconciliation (§8.8's chain):** worker step `api_reconcile` RE-FETCHES the affected
  product through the authorized API (the webhook payload is never trusted as canonical),
  stores the raw response as evidence, imports through the CENTRAL import path
  (FixtureImportService, capture_method="api") — products/listings/observations/projection
  behave exactly like every other source, the previous price is RETAINED by the append-only
  design — collection-run rows + source health, then evaluates the new
  `customer_source_change` alert (§12.2 "Customer source data changed") over the product's own
  customer series with a DB-guaranteed one-alert-per-price-fact dedupe key.
- **`api.sync`:** bounded full-catalogue import run (202, Idempotency-Key required), used for
  the initial import / manual refresh.
- **Frontend:** SourcesPage "Connect an API store" flow (connect → the one-time secret card →
  inspect with the Demo badge → approve) + the API-store list (webhook card, demo label,
  Sync catalogue, webhook delivery receipts) + `apiSourcesApi` in `lib/api.ts`; tests.

## Files (new)
- Backend: `domain/webhooks.py`, `core/crypto.py`, `infrastructure/db/models/webhooks.py`,
  `infrastructure/db/webhook_repositories.py`,
  `infrastructure/connectors/woocommerce_client.py`, `application/ports/webhooks.py`,
  `application/services/{api_sources,webhooks,api_collection}.py`,
  `api/v1/routers/{api_sources,webhooks}.py`, `migrations/versions/0014_webhooks.py`,
  7 unit test files + `tests/integration/test_nexatech_live.py`.
- Store: `nexatech-store/{pyproject.toml,README.md,.gitignore}`,
  `nexatech-store/nexatech_store/{__init__,store,main}.py`, `nexatech-store/tests/test_store.py`.
- Docs: `docs/PHASE14_REPORT.md`, `docs/PHASE14_GUIDE.md`, `docs/LIVE_DEMO_GUIDE.md`.

## Files (modified) — additive
domain/{alerts,audit,workflows}, application/services/alerts.py (customer-source evaluation),
application/ports/web_collection.py (+register_api/delete_source),
infrastructure/db/{web_repositories,alert_repositories,models/__init__}, api/v1/router.py,
api/config (credentials_key, webhook_replay_window_seconds), worker/executors.py
(api steps + the tenant-GUC fix), worker runtime unchanged, tests/fakes.py,
frontend lib/api.ts + features/sources/SourcesPage.tsx (+tests), backend/.env.example,
backend/pyproject.toml (cryptography>=42), backend/uv.lock.

## Verification (all re-run personally in this session)
- Backend: **831 unit tests passed** (778 baseline + 48 Phase 14 + 5 migration-0014 offline
  assertions), ruff clean (src+tests+scripts), mypy clean (193 files).
- Live: **39 passed + 1 skipped (Redis needs MP_REDIS_URL, as every phase)** on real
  PostgreSQL (pgserver, app-role NOBYPASSRLS). The new `test_nexatech_live.py` proves the FULL
  exit gate: signed webhook → verified → deduped → REAL executor reconcile → observation
  persisted (previous price 1200.00 RETAINED, new price 1080.00 current) → EXACTLY ONE alert
  with before/after evidence + source name → duplicate delivery = no-op (still one alert) →
  wrong-secret delivery rejected 401 with no work → event log shows exactly the two accepted
  deliveries. Migration 0014 upgrade verified on the same real database.
- Demo store: **7/7 pytest** — WC-API auth (401s, product shape, demo labels), price change →
  signed delivery VERIFIED over the raw wire bytes by a real local HTTP receiver, failed
  delivery logged honestly, registration validation, state persistence across restarts,
  storefront synthetic-data labelling.
- Frontend: **79/79 vitest across 17 files** (78 baseline + 1 new API-store flow test that
  also asserts the secret is shown once and hidden after approval), `tsc -b` clean,
  `eslint .` clean.

## Exit gate (§20) — proven
Changing a product price in NexaTech causes an authenticated event (verified signature),
MarketPulse stores the new observation, retains the previous price, generates ONE alert, and
updates dashboard history; demo data is clearly labelled (storefront text + per-product
`is_demo_data` meta + the UI badge) and isolated (separate codebase, demo-only fixtures). The
operator-level walkthrough is `docs/LIVE_DEMO_GUIDE.md` (localhost, 5 processes).

## Fixes found and made during the verification pass
1. **PRODUCTION BUG (latent since Phase 6):** worker executor sessions never set the tenant
   GUC, and `SET LOCAL` dies with each commit — under the app role (NOBYPASSRLS) every
   executor statement after the first commit saw ZERO tenant rows, so `web.collect` would have
   failed in production and health alerts would never have fired. FIX in
   `worker/executors.py`: an `after_begin` listener re-applies
   `set_config('app.tenant_id', %s, true)` on EVERY transaction of every executor session
   (idempotent, parameterized), and `_org_session_tx` re-sets the GUC per transaction for the
   multi-transaction steps. The live suite's `web.collect` tests now run through the REAL
   executor path.
2. Repository cleanups caught by the gates: dead ORM row + missing `IntegrityError` import +
   `pg_insert` typing in the alert/webhook repositories; executor helper annotations + import
   order; one overlong test line.

## Known gaps (documented honestly)
1. **Redis-dependent integration test stays skipped** without `MP_REDIS_URL` (unchanged since
   Phase 5; the worker itself needs a Redis URL — Docker one-liner or Redis Cloud, see the
   guide).
2. The receiver accepts only `product.updated` in v1 (closed set by design); the store can
   register the other topics but deliveries for them are rejected with a clear error.
3. The demo store keeps state in one JSON file with a single-process admin — deliberately
   small; it is a fixture, not a shop framework.
