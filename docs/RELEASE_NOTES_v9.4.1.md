# MarketPulse AI v9.4.1 — multi-functional Analyst and research workspace UX

Date: 2026-12-02

## Why this patch exists

The v9.4.0 pages improved their summaries, but the Analyst still had an important integration defect and incomplete cross-page visibility. Research controls were placed after large saved-result sections, making new investigations difficult to reach. The user requested a single agent that can investigate across the complete workspace, clearer current-search versus saved-history separation, and more impressive but evidence-driven visuals.

## Critical Analyst fixes and improvements

- Fixed the no-argument LLM tool wrapper. It previously passed a synthetic `unused` argument, which the Tool Gateway correctly rejected as an unknown argument. It now passes `{}`.
- Added tenant-scoped `get_dashboard_overview`, `list_connected_sources`, `list_monitoring_runs`, `list_reports`, and `get_report_details` tools to the SQL catalogue, domain allowlist, deterministic route table, and real LLM tool registry. The dashboard snapshot uses one SQL statement with tenant-filtered scalar subqueries across all major evidence tables; report details expose the stored sections and original citations.
- Added `create_report_draft` to the LLM-visible tool registry with an explicit two-field schema (`report_kind`, `title`). It may only be used when the user explicitly requests report creation.
- Centralized LLM-visible tool names in `LLM_TOOL_SPECS`. Regression tests require exact parity with the domain allowlist and SQL catalogue handler registry.
- Added strict Pydantic structured output validation for the final LLM response. Invalid status, citation structure, extra fields, or out-of-range confidence are rejected rather than silently accepted.
- Added per-turn tool-call and wall-clock budgets around the LLM run, plus PydanticAI-native request, tool-call, and 2,500-token output limits, in addition to the Tool Gateway's per-tool quotas and row caps. PydanticAI checks provider-reported token usage after a response arrives, so the token budget does not guarantee that an over-limit response is unbilled.
- Model-selected citation IDs are still resolved only against evidence captured from successful gateway-approved tool results; model-generated URLs and arbitrary record IDs are not trusted. Numeric confidence is accepted only when it matches a confidence value in the cited tool row.
- Expanded deterministic fallback routes to cover dashboard totals, connected sources, collection history, and saved report history. Listing reports is now separate from creating a report draft.
- Bumped the persisted Analyst prompt version to `analyst-v3` so new runs are distinguishable from v9.4.0 prompt history. Updated Analyst copy so configured provider settings are not described as a live connection until a real run succeeds. Added suggested tasks for overview, source/monitoring, and report history.

## Research workspace UX

- Competitor search/filter and discovery controls are moved into a prominent sticky workspace above saved results. Current discovery candidates are shown immediately inside that workspace, with market, lifecycle, public website link, and an inspect action. Candidate discovery still does not approve or monitor a business.
- Global Trends and Customer Voice discovery panels are moved to the top of their pages and remain reachable while browsing saved evidence.
- Discovery preview results now have a clearly separated current-investigation panel, pinned searches, bounded scrolling, explicit clear-results action, and a truthful empty-results explanation. Saved evidence remains in its own history/results section below.
- Added competitor lifecycle distribution and Customer Voice theme sample-size charts, both driven by saved API records. The Customer Voice chart explicitly says these are linked public evidence items, not unique customers or population prevalence.
- Research metric cards have subtle hover motion. Existing overview, price, and trend charts remain tied to real API data; no synthetic chart values were added.

## Architecture and documentation

- Updated README with the single-agent role, page/tool coverage, LLM setup, tool permissions, and the distinction between workspace visibility and administrative authority.
- Added a sourced competitive product benchmark covering Crayon, Klue, Contify, and PydanticAI, with product lessons, MarketPulse differentiation, and implementation boundaries. Updated the system design and production-readiness checklist with the actual shipped tool set and explicitly deferred workflow tools.
- Bumped the visible build tag and Windows setup banner to v9.4.1.

## Verification performed in this build environment

- Python `compileall` across backend source and tests: passed.
- Focused Analyst tool-wrapper, gateway, cross-page SQL catalogue, and Analyst service tests: **56 passed**. Tests used import-only psycopg/Redis stubs because those drivers are not installed in this build container; no live DB or Redis connection was attempted.
- Additional Analyst API, streaming, provider adapter, and environment-gate tests: **81 passed, 4 deselected**. The deselected tests require the unavailable `pydantic-ai` runtime package. No real provider request was made.
- TypeScript/JSX syntax transpilation for the seven modified frontend TSX files: passed. This is not a full project typecheck.
- Full backend suite was not completed: collection of one schema test requires `pydantic-ai`, which is not installed in this build environment. A broader unit-suite attempt was stopped by the execution time limit before completion; do not treat the focused counts as a full-suite pass. The dependency is declared in `backend/pyproject.toml` and locked in `backend/uv.lock`; install through the normal `uv sync` setup before release-gate testing.
- Frontend Vitest, ESLint, full TypeScript check, production build, and browser E2E were not run because frontend dependencies are not installed in this build environment. The global TypeScript transpiler verifies syntax only.
- No live LLM provider key, Neon database, Upstash Redis, competitor website, or Windows PowerShell runtime was available for end-to-end integration verification.

## Release status

**Hardened development/release candidate; not production-certified.** The code now exposes the intended multi-functional LLM tool set, but real model behavior must still be verified with a configured provider. In particular, complete the 100-case Analyst evaluation, all frontend release gates, npm critical vulnerability remediation, real competitor collection, two-source Customer Voice proof, live database-role/RLS validation, and operational recovery/load tests before deploying with customer data.

The agent can investigate, compare, synthesize, explain, inspect workspace data, and create report drafts. It does not yet autonomously approve competitors, connect arbitrary websites, start source-collection workflows, change schedules, activate alert rules, or send external notifications. Those actions remain in explicit UI workflows until dedicated agent adapters and end-to-end safeguards are implemented.
