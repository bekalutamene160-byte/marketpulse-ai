# Threat model

Source: blueprint section 15 (security, privacy, trust) and 19.4 (environments). This is a living
document: each phase adds the threats it introduces and ticks off the mitigations it delivers.
Status values: **done** (implemented and tested), **planned: Phase N**, **accepted risk**.

## Assets
1. Customer business data (prices, products, competitor lists) and its tenant boundaries.
2. Credentials: database and Redis URLs, later integration credentials and LLM keys.
3. Evidence integrity: every number must trace back to a stored source observation.
4. Availability of the core product when an external dependency (LLM, source site) is down.

## Trust boundaries
Browser <-> API. API <-> PostgreSQL. API/worker <-> Redis. Worker <-> public websites (untrusted).
API/worker <-> configured LLM provider. Developer machine <-> cloud services (development).

## Threats and mitigations

| # | Threat | Where | Mitigation | Status |
|---|--------|-------|------------|--------|
| T1 | Secret committed to git | repo | `.env` git-ignored, `.env.example` placeholders only, `pre-commit` private-key check, CI secret scan | done (gitignore, example, hook); CI scan: planned Phase 15 |
| T2 | Secret leaks through logs, errors or repr | config, logging | URLs are `SecretStr`; validation errors hide input; health output is coarse; tests assert no leak | done |
| T3 | Misconfigured production starts silently with insecure defaults | config | fail closed: production/staging require TLS PostgreSQL, three distinct least-privilege runtime roles, no wildcard CORS, production TLS Redis, and no dev tenant header | done (v9.3.1 config gate; live role bootstrap still needs deployment verification) |
| T4 | Log injection through `X-Request-ID` | middleware | only `[A-Za-z0-9_-]{8,64}` accepted, otherwise a fresh UUID | done |
| T5 | Information disclosure through error pages | API | one error envelope, internal diagnostics logged not returned, 500s generic, validation errors do not echo input | done |
| T6 | Public health endpoint reveals internals or wakes the database | API | `/health/live` touches nothing; `/health/ready` returns states and timings only, no hostnames or exception text | done |
| T7 | API surface advertised in production | API | docs and OpenAPI disabled in production | done |
| T8 | Cross-tenant data access | database | `organization_id` predicate in every repository PLUS PostgreSQL RLS with `USING`+`WITH CHECK`; two-tenant integration test; default-deny when tenant GUC unset | done (Phase 1) |
| T9 | **Neon default roles bypass RLS** | database | separate `marketpulse_app` role created by bootstrap script with `NOBYPASSRLS`; integration test asserts `rolbypassrls = false` | done (Phase 1) |
| T10 | Tenant context leaks across pooled connections | database | `set_config(..., true)` transaction-local (SET LOCAL), reset at COMMIT; migrations use the DIRECT URL; app role on the POOLED URL | done (Phase 1) |
| T11 | Duplicate or lost background work | queue | transactional outbox, idempotent tasks, Redis holds no business state | planned: Phase 5 |
| T12 | SSRF through user-supplied URLs | collectors/demo store | discovery page scraping reuses PublicHttpFetcher (DNS pinning, every redirect, robots and content-type checks); unsafe Playwright discovery rendering is disabled; demo webhooks are opt-in and loopback-only | partially done (HTTP and demo paths; isolated browser renderer remains disabled) |
| T13 | Prompt injection from scraped page text, CSV cells, reviews | agent | retrieved content treated as untrusted data; server-side tool allow-list, bounded gateway, citation canonicalization, and evidence-grounding checks | partial (core boundary implemented; red-team/evaluation expansion remains a release gate) |
| T14 | Vulnerable dependency | supply chain | lockfiles committed, `pip-audit` and `npm audit` in CI | done (lockfiles, CI jobs written; CI not yet executed) |
| T15 | Browser JavaScript reads a secret | frontend | only `VITE_*` variables reach the browser and are documented as public; no secrets in frontend source | done |
| T16 | Client-supplied tenant id trusted in production | API, tenancy | tenant context resolved server-side from the session (ADR-0025); the dev header stays a local/test-only opt-in (ADR-0024) | done (Phase 2) |
| T17 | Session token theft / database leak replay | auth | opaque token, HttpOnly + SameSite=Lax + Secure outside local; only the SHA-256 digest stored; absolute expiry; logout deletes; org deletion cascades sessions (ADR-0025) | done (Phase 2) |
| T18 | CSRF on authenticated state changes | auth | CSRF token digest-bound to the session, echoed via `X-CSRF-Token`; SameSite=Lax; login-CSRF hardening deferred to Phase 15 | done (Phase 2) |
| T19 | Brute-force sign-in / signup abuse | auth | fixed-window per-IP rate limiter (10 / 300 s default); uniform 401 (no user enumeration); in-process counters remain unsuitable for multi-instance production and must move to shared Redis | partial (single-instance only) |

## Accepted risks (Phase 2)
- Development uses free-tier cloud services over the public internet. Credentials are scoped to a
  development project containing no real customer data. Never point a local `.env` at production.
- The rate limiter is in-process: exact for one API instance, per-replica behind several until
  Phase 5 moves counters to shared Redis.
- Email verification and password reset do not exist yet (need the email adapter, ADR-012):
  do not onboard real users who cannot reach the operator to reset a password.
- Password hashes are never re-persisted after parameter changes (no UPDATE grant on users,
  ADR-0025); re-hash triggers only if the pinned Argon2id constants are deliberately raised.
- `docker-compose.yml` uses a throwaway password; the local PostgreSQL user is a superuser that
  bypasses RLS, so RLS tests are only meaningful against the cloud (or a role created by the
  bootstrap script).
- The integration tests (migration, two-tenant isolation, RLS bypass) require a real PostgreSQL;
  they are opt-in (`-m integration`) and skip when no URL is configured.

## Review rule
Any change that adds an endpoint, a credential, a queue message, or an outbound network call must
update this table in the same pull request.

## v9.3.1 security hardening notes

- `marketpulse_provisioner` and `marketpulse_webhook` are separate NOBYPASSRLS roles. The owner URL is migration/bootstrap-only for staging/production.
- `marketpulse_provisioner` receives only the identity/tenant bootstrap table grants and role-specific RLS policies.
- `marketpulse_webhook` receives column-level SELECT on source identity fields and encrypted credential payload, with a dedicated SELECT policy.
- Discovery scraping no longer uses raw urllib redirects or the unisolated Playwright renderer; it routes through `PublicHttpFetcher`. Browser rendering remains disabled until a constrained egress environment exists.
- NexaTech admin is disabled by default, password protected when locally enabled, rejects cross-origin mutations, and only sends to explicitly configured loopback webhook destinations.
- Local/test retains an owner-URL compatibility fallback to avoid breaking existing developer setup. This is not acceptable for production and is rejected by staging/production settings.
