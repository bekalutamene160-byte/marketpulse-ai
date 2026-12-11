# Phase 13 Report — Reports, monitoring center, and operational polish

**Status:** complete, all gates green — **independently re-verified end to end** after an audit
pass that also closed the three UI follow-ups and fixed a real latent frontend bug.

**Blueprint:** §20 Phase 13 (+ FR-085, §13.8, §13.9, §14, §11.3/§11.4, §9.4).

## What was built
- **Reports (FR-085, §14 Reports routes):** 4 deterministic composers (`market_snapshot`,
  `price_position`, `competitor_overview`, `opportunity_review`, REPORT_VERSION=1) over REAL
  stored rows; stored snapshots with sections/citations/limitations; Markdown + CSV exports
  render the STORED snapshot; idempotent create via optional `Idempotency-Key` (partial unique
  index, proven live); owner/admin delete (reversible internal write, §11.3); audited.
- **Monitoring center (§13.9):** `GET /ops/overview` (outbox backlog, run counters, scheduler-
  lease freshness, source freshness/failure/stale counts), `GET /usage/summary` (today's agent
  runs / workflow runs / collections / reports + quota position), workflow run detail + the
  admin **replay** control (`POST /workflows/{id}/replay`: failed-only, new run, derived
  idempotency key `replay:{id}`, audited), audit history with `action_prefix`/offset filters.
- **Operational polish:** optional daily analyst quota (429 `RATE_LIMITED`, config-gated, OFF
  by default), §14.2 rate limiting on both analyst ask routes (per org+user fixed window), the
  §13.8 streaming endpoint `POST /analyst/conversations/{id}/messages/stream` (SSE; the SAME
  grounded pipeline persists first, then the stored answer streams as start/delta/done), and
  `PUT /sources/{id}/schedule` (§9.4 cadence, validated + audited).
- **Tool Gateway:** `create_report_draft` is the 13th tool (§11.3's reversible write) — the
  gateway passes the authenticated context; the tool path runs the SAME `ReportService` as the
  API (validation, composition, persistence, audit).

## UI (all five pieces now delivered)
- **ReportsPage** — generate, drafts list, stored sections/citations/limitations, Export .md /
  .csv links, delete; **3 vitest tests** over the fetch boundary.
- **MonitoringPage** — health stats, usage, run list with step detail, admin Replay (failed
  only), audit history with prefix filter; **3 vitest tests**.
- **SourcesPage schedule editor (§9.4)** — approved sources get a cadence select (Daily /
  Weekly / Manual only) + Save → `PUT /sources/{id}/schedule`; the select follows the stored
  value until the user overrides it; **1 vitest test** asserts the PUT body
  `{cadence_seconds: 604800}`.
- **AnalystPage streaming wiring (§13.8)** — the page streams via the SSE endpoint and falls
  back to the synchronous ask on ANY failure; **2 vitest tests** (stream path: sync ask never
  called; failure path: fallback answer lands exactly once).
- Regression test in `api.test.ts` pinning the request-body encoding contract.

## Files (new) — 9 backend source + 1 migration + 8 test files, 2 frontend pages
`domain/reports.py`, `application/ports/reports.py`, `application/services/reports.py`,
`application/services/ops.py`, `infrastructure/db/reports_repositories.py`,
`infrastructure/db/ops_repositories.py`, `api/v1/routers/reports.py`, `api/v1/routers/ops.py`,
`migrations/versions/0013_reports.py` (additive: `reports` + RLS + grants + 3 indexes),
`frontend/src/features/reports/ReportsPage.tsx` (+ `.test.tsx`),
`frontend/src/features/monitoring/MonitoringPage.tsx` (+ `.test.tsx`).

## Files (modified) — additive only
domain/{reports,audit,analyst}, application/{services/{reports,ops,workflows,analyst,tool_gateway},
ports/{reports,ops,analyst,repositories}}, infrastructure/db/{reports_repositories,ops_repositories,
analyst_tool_catalog,analyst_repositories,repositories,models/reports,models/__init__},
api/{deps,main,config,v1/router,v1/routers/{reports,ops,workflows,audit_events,sources,analyst}},
frontend lib/api.ts (reportsApi, opsApi/usageApi/workflowApi/auditApi, webSourcesApi.setSchedule,
analystApi.streamAsk) + app/router.tsx + app/AppShell.tsx (nav: Reports, Monitoring).

## Verification (re-run personally, results observed in this session)
- Backend: **778 unit tests passed**, ruff clean (src+tests+scripts), mypy clean (182 files).
- Live: **38 integration tests passed + 1 skipped (Redis needs MP_REDIS_URL, as every phase)**
  on real PostgreSQL (pgserver, app-role NOBYPASSRLS), incl. generate/export/list/delete;
  idempotency-key as a DATABASE guarantee (partial unique index; raw duplicate INSERT rejected
  by PostgreSQL itself); cross-tenant RLS denial; ops/usage/audit on real rows.
- Frontend: **78/78 vitest across 17 files** (68 baseline + 10 new), `tsc -b` clean,
  `eslint .` clean.
- Packaging: git bundle re-created and **verified by cloning** (`git bundle verify` + tree
  hash identical to the working tree).

## Exit gate (§20) — proven
Owner can understand data freshness/failure (ops overview + monitoring page), pause/resume
connections (Sources UI + the new cadence editor), export a report (Markdown/CSV, live-proven),
audit important changes (audit history with filters, live-proven).

## Known gaps (documented honestly)
1. **PDF export**: deliberately later per FR-085 ("CSV/PDF later"); Markdown + CSV satisfy the
   exit gate.
2. **Redis-dependent integration test** stays skipped without MP_REDIS_URL (unchanged since
   Phase 5; Upstash URL is provided by the operator).

## Fixes found and made during the end-to-end verification pass
1. **Real latent bug (affects phases 8–12 UI):** `apiFetch` double-encoded pre-stringified
   request bodies — 11 call sites (analyst ask/memories, alert rules, preferences, feedback
   ingestion, review decisions, reports generate) would have sent a quoted JSON string and
   been rejected with 422 at runtime. Fixed centrally: string bodies are now sent
   byte-for-byte, object bodies stringified exactly once; regression test added. UI behavior
   for object-body callers is unchanged.
2. `tests/integration/test_reports_live.py`: removed a duplicated unused import and rewrapped
   one 103-char line (the only two ruff findings in the tree).
3. **Baseline fixes (Phase 12 tree):** 47 latent frontend eslint errors (stale "eslint clean"
   claim) corrected behavior-preserving before Phase 13; vitest+tsc re-proven after.
4. `scripts/phase5_one_test.py` pointed at an old repo path; replaced by
   `scripts/phase13_live_run.py` (full integration suite, current path).
