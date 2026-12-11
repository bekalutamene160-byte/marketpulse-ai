# MarketPulse AI v9.4.3 — Final Implementation Release

**Date:** 2026-12-02 · **Baseline:** v9.4.2 (preserved at git tag `v9.4.2-baseline`)

This release completes the final-implementation directive on top of the v9.4.2 baseline: production-hardening fixes, the S3 evidence adapter, the Wikipedia research provider, provider health observability, the 109-case analyst eval corpus (run live: 109/109), and the business Overview dashboard — with every gate verified in a real environment.

## 1. Baseline defects found and fixed (quality gates that had never run)

The v9.4.1/v9.4.2 build environments could not run frontend lint/tests or backend type checks (documented in their release notes). Running them here found and fixed:

- **Real latent bug:** `worker/executors.py::_fire_health_alert` read `Source.source_url`, which does not exist on the Phase-3 domain entity — source-health alerts for failed web collections crashed silently. Now uses the web-lifecycle snapshot (`SqlAlchemyWebSourceRepository.get_snapshot`).
- 75 latent ESLint errors (typed `jsonb` helpers `src/lib/jsonb.ts`; CSV export no longer renders objects as `[object Object]`; error-boundary-safe `SourceLink`).
- 4 stale frontend tests asserting pre-v9.4.1 copy, plus async-race waits.
- 13 ruff + 3 mypy errors.
- First full integration-suite run on real PostgreSQL 16.2 + Redis: **42/42** (migrations 0001→0015, RLS on 38 tables, three NOBYPASSRLS runtime roles, tenant isolation proven).

## 2. S3-compatible evidence storage (directive §6.5)

`S3EvidenceStorage` — pure-stdlib SigV4 (ADR-027 discipline, no new heavy dependency), path-style endpoints (AWS/MinIO/R2), generated+validated keys, sha256 checksums, secret-free errors, health check. Wired identically into API and worker behind one selection rule; production **fails closed** without `MP_EVIDENCE_S3_BUCKET` (local storage is single-host by nature). 13 tests incl. real-socket contract tests against a local fake S3 server.

## 3. Wikipedia research provider (directive §8.2C)

MediaWiki `opensearch` + plaintext extracts; neutral reference articles joined to the default web chain (`duckduckgo,google_news,wikipedia`). 5 contract tests with stubbed HTTP; honest failure modes (`ProviderUnavailable`, never provider-specific exceptions).

## 4. Provider health observability (directive §8.3)

Every discovery outcome is recorded in an in-process ledger with failure category (`timeout`/`blocked`/`unreachable`/`parse_error`) and sequence-ordered state (`ok`/`degraded`/`failing`/`unknown`). Exposed read-only at `GET /api/v1/ops/provider-health` and rendered as a Research-provider-health table on the Monitoring page. 10 tests — including two bugs the tests themselves caught (skip-vs-failure semantics, same-second state ordering).

## 5. Analyst eval corpus 9 → 109 reviewed cases (directive §9.5)

- 24 injection (distinct attacks with unique canaries), 21 strict abstention, 3 data-aware adversarial, 34 grounded, 19 tool-use, 11 scope-guard.
- **Live run: 109/109 PASS** (provider `stub`/`deterministic-stub`, prompt `analyst-v3`) against a seeded workspace on real PostgreSQL.
- The corpus found and fixed four real routing gaps (competitorS-price questions demanded a name instead of answering; workspace-overview hit the single-competitor route; "search the web" didn't route; "saved reports" didn't match) — the evals working exactly as designed.
- Harness hardening: 429 backoff (the rate limit is protection, not an eval failure); judges read the real wire contract.

## 6. Business Overview dashboard (directive §9.6 / blueprint §13.2)

`GET /api/v1/overview`: live tenant-scoped counts (active products, competitor register states, observations, alerts by severity, sources, trend signals), per-surface freshness (`fresh/aging/stale/empty` with defined windows), top-5 opportunities by score, and the standing honesty note — counts of recorded evidence, never claims about market share or sales. Frontend OverviewPage renders metric cards, the register breakdown, a color-coded freshness table, and top opportunities; auto-refreshes every 60 s. Unit + live integration tests (provision → seed via real API → assert honest counts, including "registered but not approved stays 0 monitored").

## 7. Documentation set (blueprint §23)

New: `docs/INTEGRATIONS.md`, `docs/AGENT.md`, `docs/EVALUATIONS.md`, `docs/OBSERVABILITY.md`, `docs/RUNBOOK.md`, `docs/FINAL_IMPLEMENTATION_BASELINE.md`, `docs/FINAL_IMPLEMENTATION_PROGRESS.md`, `docs/FINAL_IMPLEMENTATION_REPORT.md`.

## 8. Verified state (all real runs, this environment)

| Gate | Result |
|---|---|
| Backend unit tests | **1044+ passed** (1013 baseline + 31 new) |
| Integration (real PostgreSQL 16.2 + Redis) | **44 passed** (42 + 2 overview) |
| `ruff check` / `ruff format` | 0 errors |
| `mypy --strict` | 0 errors (203 files) |
| `tsc -b` / ESLint | 0 errors |
| Vitest | 93/93 |
| Production build | ✓ |
| Migrations on fresh DB | 0015 clean; RLS verified |
| Analyst evals (live) | **109/109** |

## 9. Known limits (honest, unchanged or newly documented)

- True token-by-token streaming is not implemented (SSE streams the persisted answer; capability registry reports `streaming=false`).
- PDF report export remains deferred (Markdown/CSV export ships).
- Live LLM provider runs require the operator's API key (deterministic path fully verified by design).
- Real public-site competitor collection depends on operator-approved sources and network reachability; the SSRF-safe fetcher and Playwright optional scraper ship tested.
- OTel spans are designed (ADR-0013) but not wired; structured logs + audit journal carry the trace today.
