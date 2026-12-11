# Production readiness — remaining work after v9.4.1

Status: **v9.4.3 (final implementation) — release candidate; not production-certified.**

This document deliberately separates changes implemented through v9.4.3 from work that still requires code, infrastructure or live verification. A green syntax check is not evidence that an external integration or deployed service works. The v9.4.3 gates that DID run for real: full unit + integration suites on real PostgreSQL 16.2 + Redis, ruff/mypy/tsc/eslint/build, fresh-database migrations with RLS verification, and the 109-case analyst eval suite (109/109 on the deterministic provider).

## Changes carried forward from v9.4.0

- Competitors, Global Trends, and Customer Voice have structured evidence briefs, cleaner workflows, explicit loading/error states, and downloadable Markdown reports generated from saved records.
- Competitor discovery evidence now retains a public result URL, title, and publication date. Customer Voice discovery ingestion refreshes the saved evidence and theme views.
- The Analyst UI clearly identifies deterministic lookup versus LLM reasoning mode. Its tool catalog now includes a tenant-scoped competitor register; deterministic product lookups resolve clear product names; trend answers preserve measure/unit and no longer label all values as search interest. Unsupported deterministic confidence-by-row-count has been removed. LLM tool descriptions and system guidance were improved; prompt version is `analyst-v3` in v9.4.1.
- The root README was replaced with a full project overview, architecture, setup, capabilities, and limitations.

## Additional changes implemented in v9.4.1

- Fixed a critical LLM tool-wrapper defect: no-argument tools previously sent a synthetic `unused` argument, which the Tool Gateway correctly rejected. They now send an empty argument object.
- Expanded the single Market Intelligence Agent's tool coverage across Overview, connected sources, collection history, and saved report history; added explicit report-draft creation to the LLM-visible tool set.
- Added a single source-of-truth LLM tool registry and regression checks requiring exact parity with the domain allowlist and SQL tool catalogue.
- Added strict Pydantic structured output validation, server-resolved citations, and per-turn tool-call/wall-clock enforcement around the real LLM execution.
- Expanded deterministic fallback routing for dashboard totals, connected sources, monitoring history, and report history. Listing reports no longer risks creating a report draft; draft creation requires explicit create/generate wording.
- Competitor discovery now shows current candidates in the top research workspace; Global Trends and Customer Voice discovery controls are promoted to sticky top-level workspaces with bounded result panels and clear separation from saved evidence.
- Added live-data distribution charts for competitor lifecycle and Customer Voice theme sample counts. Metric cards have subtle hover motion; all plotted values come from persisted API records.
- Updated Analyst operating-mode copy so a configured provider is not falsely described as live/connected before a successful run.
- Expanded Analyst suggested tasks to cover dashboard, source/monitoring, and report history.

## Additional changes implemented in v9.3.2 (verification scope is in RELEASE_NOTES_v9.3.2.md)

- Configured discovery providers are queried in bounded parallel calls and merged with per-provider provenance. A successful DuckDuckGo result no longer suppresses Google News, and the same aggregation applies to Trends and Customer Voice provider chains. Results without a public HTTP(S) citation URL are excluded rather than presented as traceable research.
- Google News weekly trend records retain bounded publisher article links and sample counts. Weeks with no indexed articles are omitted rather than presented as verified zero-coverage periods. GDELT records retain their query-and-week article-list URL. Manual trend and Customer Voice evidence ingestion now requires an HTTP(S) source citation.
- Trend charts now label the actual measure/unit, avoid mixing unlike topics/geographies/measures/units, and no longer force all observations onto a 0–100 axis.
- Competitor records can be deleted from each row; discovery previews can be dismissed individually; trend and customer-feedback evidence rows retain per-item deletion controls.
- The Analyst exposes a tenant-scoped persisted run-history endpoint and UI with status, provider/model, latency, tool-call results, citations and links back to the conversation.
- The NexaTech store launcher invokes `python -m uvicorn` from its own `.venv`, avoiding Windows console-script PATH lookup failures.
- The worker performs an authenticated Redis PING before broker startup and adds explicit socket timeouts, keepalive and periodic health checks to long-lived Redis connections.

## Implemented in v9.3.1 (verification scope is in RELEASE_NOTES_v9.3.1.md)

- Discovery page fetching now routes through `PublicHttpFetcher`; the old unisolated Playwright discovery renderer is disabled. The shared fetcher now enforces its per-domain request interval across robots, redirects and repeated discovery pages within a worker process.
- NexaTech admin is opt-in, authenticated, origin-checked and loopback-webhook-only. Persisted legacy webhook destinations are revalidated at send time.
- Production settings require distinct `marketpulse_app`, `marketpulse_provisioner` and `marketpulse_webhook` database URLs.
- Migration 0015 defines narrow role-specific RLS policies and grants. A role bootstrap script creates the two runtime roles with NOBYPASSRLS.
- Setup prompts for database and Redis secrets use hidden secure input.
- The reported Ruff `UP017` issue is corrected.

## P0 — must complete before any public customer-data deployment

1. Rotate the Neon database credentials and Redis token exposed in the previous terminal report. Verify the old credentials no longer authenticate. Never include secrets in a terminal transcript or support upload.
2. On a disposable PostgreSQL database, create the three roles, run all migrations through `0015`, verify grants and `rolbypassrls=false`, and execute real signup + signed webhook integration tests using the restricted roles. The new migration has only been rendered to offline SQL in this build environment; it has not been applied to a live database here.
3. Run the full backend suite, mypy, Ruff check/format, and the complete live integration suite against the new migration. The prior v9.3.0 and v9.3.2 test totals do not certify this release; use the exact verification scope in `RELEASE_NOTES_v9.4.1.md`.
4. Complete the remaining security review: tenant IDOR on every resource family, webhook secret rotation and replay behavior, CSV upload abuse, session revocation, authorization matrix, secret scanning, dependency audit, and production reverse-proxy/CORS/cookie configuration.
5. Make the public NexaTech demo read-only in the actual deployed environment. Confirm `NEXATECH_ADMIN_ENABLED` is absent/false and the store has no registered outbound hooks. The local launcher intentionally opts in only for local walkthroughs.

## P1 — required to meet the product's production architecture

1. **Evidence storage:** add an S3-compatible object-storage adapter behind the existing storage port. Define retention, checksums, tenant isolation, access policy and recovery. The current local filesystem adapter is not suitable for ephemeral/multi-instance hosting.
2. **Distributed rate limiting:** replace in-process auth/Analyst counters with Redis-backed atomic limits. Define fail-open/fail-closed behavior and per-tenant quotas.
3. **Operational topology:** provide tested API, worker, scheduler and isolated browser-worker deployment artifacts. The repository currently does not contain a complete production Dockerfile/deployment-manifest set. Keep browser rendering disabled until network egress is isolated.
4. **Observability:** add OpenTelemetry traces and metrics across API requests, workflow/outbox, workers, source collection and Analyst tool calls. Redact secrets and sensitive customer content.
5. **Account lifecycle:** add a real email provider, email verification, password reset and invitation flow, or retain invite-only onboarding until those capabilities are tested.
6. **Durable scheduling and recovery:** test worker crashes, lease expiry, duplicate messages, Redis loss, database interruption, outbox replay and scheduler leader behavior. Demonstrate backup and restore, including evidence objects.
7. **Real data proof:** collect 5–10 products from one permitted real competitor source. Verify extraction, source timestamps, market/currency, validation, evidence persistence, product matching, price history and one correctly deduplicated alert end to end.
8. **Customer Voice:** verify two permitted public feedback source types. Show dates, geography, sample sizes, deduplication, sampling limitations and evidence-backed theme confidence.
9. **Analyst evaluation:** expand the existing nine-case benchmark to at least 100 reviewed cases. Measure tool selection, schema validity, evidence support, citation integrity, abstention, prompt injection and provider fallback. Meet the release thresholds in the system design.
10. **Frontend release gate:** run ESLint, TypeScript, Vitest, production build and browser E2E against a running API/worker/database. Cover all 18 page components, route refresh, tenant switching, expired sessions, loading/empty/error/stale states and critical customer journeys.
11. **Performance:** run representative load tests for a few tenants, approximately three competitors and 20–50 listings. Measure query plans, API p95, queue age, worker memory, browser-worker limits and frontend bundle size.
12. **Release operations:** establish health checks for each process, actionable alerts, backup cadence, restore objectives, incident runbooks and rollback procedures.

## P2 — explicitly not represented as shipped

- True token-by-token Analyst streaming (current API persists and returns completed answers).
- PDF report export.
- Universal ecommerce-platform integrations beyond the verified WooCommerce-shaped example and supported import paths.
- Profitability, stock and price-feasibility scoring when reliable source data is unavailable.
- Comprehensive global market coverage or representative customer sentiment. Public online signals are not proof of sales demand.

## Release decision rule

Do not call MarketPulse production-ready or deploy it for real customer data until every P0 item and the applicable P1 gates above have evidence attached to the release report. If a source is blocked, a provider is unavailable, or a free-tier service cannot meet the required reliability, document the limitation and use an honest manual/import path rather than claiming the capability is verified.
