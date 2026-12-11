# MarketPulse AI v9.3.1 — security and runtime-role hardening

Release date: 2026-12-01

## Changes implemented

### Discovery SSRF boundary
- Discovery result pages are untrusted URLs and now use the existing `PublicHttpFetcher` used by the website connector.
- This reuses URL validation, DNS resolution and IP checks, pinned-IP connections, redirect-hop revalidation, robots checks, response-size limits, timeouts and HTML content-type validation.
- The shared fetcher now actually enforces its configured per-domain request interval, including robots requests and redirect hops. Discovery reuses a bounded fetcher instance so robots and pacing state persist across discovered pages.
- The former optional Playwright discovery renderer is disabled. It did not enforce the same browser navigation/subresource egress policy. Re-enable only behind a network-isolated egress boundary.
- `MP_DISCOVERY_RENDERER` defaults to `http`; the setting remains accepted for compatibility, but cannot turn the unsafe renderer back on.

### NexaTech demo store
- `/admin` and all mutation endpoints are disabled unless explicitly enabled with a strong local admin password.
- Admin uses HTTP Basic authentication and rejects cross-origin state-changing requests.
- New webhook registrations are restricted to explicitly configured loopback destinations. Stored legacy destinations are revalidated immediately before delivery.
- Webhook HTTP delivery disables redirects and ambient proxy configuration.
- `start_demo.ps1` generates a random local admin password in `nexatech-store/.env` (git-ignored), enables the admin only in the local store process, and configures loopback-only destinations.
- The WooCommerce-compatible read API and signed webhook integration shape are preserved.

### Database runtime roles
- Staging/production now require separate `MP_DATABASE_PROVISION_URL` and `MP_DATABASE_WEBHOOK_URL` in addition to `MP_DATABASE_URL`.
- Signup uses `marketpulse_provisioner`; webhook pre-tenant lookup uses `marketpulse_webhook`.
- Added migration `0015_runtime_roles.py` with role-specific RLS policies and minimal grants, including column-level webhook SELECT privileges.
- Added `scripts/db/bootstrap_runtime_roles.py` to create the two NOBYPASSRLS runtime roles from configured role URLs.
- Local/test keeps a compatibility fallback to the existing direct URL so the existing setup path remains usable. This fallback is explicitly rejected in staging/production. Production API services must not receive the owner URL; only migration/bootstrap jobs should.

### Setup and tests
- Fixed the reported Ruff `UP017` regression by using `datetime.UTC` in the affected test.
- Setup prompts for pooled/direct PostgreSQL and Redis URLs, plus the application-role password, now use hidden secure input instead of echoing pasted credentials into terminal output.
- Added discovery scraper boundary tests.
- Expanded NexaTech tests for disabled admin, authentication, cross-origin rejection, and loopback-only webhook destinations.
- Updated the end-to-end Playwright walkthrough to use the generated local admin credential.

## Verification actually performed in this build environment

- Python `compileall`: passed for backend source/tests/migrations/scripts and NexaTech source/tests.
- Focused backend tests (configuration, offline migration SQL, discovery scraper/policy/fetcher and Analyst discovery contract): **134 passed** using `--noconftest` because the full project test bootstrap requires unavailable dependencies.
- NexaTech Store test suite: **12 passed**.
- Alembic offline SQL generation: passed through migration `0015`; verified generated SQL contains the role policies and column-level webhook grants. This is not a substitute for executing the migration against PostgreSQL.
- Production settings smoke check: distinct runtime URLs accepted; missing provisioning/webhook URLs rejected.

## Verification not performed / release limitations

- Full backend tests were not run here because `psycopg`, `pydantic-ai` and other locked dependencies could not be downloaded: this environment has no DNS/network access to package hosts.
- Alembic migration `0015` was syntax-compiled but not executed against PostgreSQL. The migration and role bootstrap must be verified on a disposable database before deployment.
- Ruff, mypy and the full backend unit/integration suites were not run in this environment. The terminal report supplied by the user showed 966 backend unit tests and 42 live integration tests passing on the previous v9.3.0 baseline; those counts do not certify this patch.
- Frontend ESLint, TypeScript, Vitest, production build and Playwright E2E were not run because frontend dependencies could not be installed here.
- No live competitor collection, LLM provider, real notification channel, backup/restore, load test, object-storage adapter or public deployment was verified by this patch.

## Release classification

**Hardened release candidate — NOT production-certified.** The critical discovery-scraper and demo-store risks are addressed in code, and production runtime-role requirements are enforced. Migration execution, full backend/frontend regression, production role provisioning, object storage, shared rate limiting, 100-case Analyst evaluation, observability, backup/restore, real competitor evidence pipeline and deployment validation remain required before a production-ready claim.
