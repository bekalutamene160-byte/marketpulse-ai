# MarketPulse AI v9.3.2 — research provenance, Analyst history and runtime fixes

Date: 2026-12-01

## Why this patch exists

The first real Windows demo run showed that the API and Vite frontend could start while the NexaTech store process failed to locate the `uvicorn` console script. The Dramatiq worker also lost its long-lived Upstash Redis connections after several minutes. The user-facing research pages exposed another product gap: provider chains were configured as first-success fallbacks, trend rows could lack publisher citations, competitor records could only be deleted from the profile panel, and the Analyst had conversations but no consolidated execution history.

## Implemented

### Research discovery and evidence

- Reworked `run_discovery` to query every configured provider in bounded parallel calls, then merge and deduplicate results in configured order.
- Per-provider failures, empty results, result counts and relevance filtering are retained in provenance notes. Results without a usable public HTTP(S) citation URL are excluded. A successful DuckDuckGo result no longer prevents Google News from contributing competitor candidates.
- The same aggregation applies to the configured Trends (`GDELT + Google News`) and Customer Voice (`Reddit + DuckDuckGo + Hacker News`) providers.
- Google News trend buckets retain up to ten publisher article links and source-defined sample counts. Empty weeks with no indexed articles are omitted; an incomplete RSS index is not treated as proof of zero coverage.
- GDELT trend rows retain a week-specific article-list URL and report the source-defined 15-minute sample bucket count.
- The Global Trends UI displays the actual measure/unit, shows primary and additional citations, and only charts comparable rows. The chart axis is no longer fixed to 0–100, which was invalid for `articles/week`.
- Manual trend and Customer Voice evidence entry now require a valid HTTP(S) citation URL at both the UI and domain-validation layers.
- Research preview rows can be dismissed individually. Competitor rows now expose a delete action with confirmation; saved trend and feedback evidence retain their per-record delete actions.

### AI Analyst history

- Added `AgentRunRepository.list`, organization-scoped SQL ordering, `AnalystService.list_runs`, and `GET /api/v1/analyst/runs?limit=&offset=`.
- Added an Analyst execution-history panel with persisted run status, date, provider/model, prompt version, latency, tool-call outcomes, evidence citations, and a link back to the originating conversation.
- Run history refreshes after completed SSE or synchronous asks and after conversation deletion.

### Runtime fixes from the Windows terminal report

- NexaTech store startup now checks that its environment can import Uvicorn, prepares a missing/incomplete environment with `uv sync`, and invokes the store environment's `python.exe -m uvicorn` directly. This avoids depending on the generated `uvicorn.exe` console-script being on PATH.
- Worker startup validates Redis with an authenticated `PING` rather than only a TCP connection.
- Long-lived worker Redis connections now receive explicit socket connect/read timeouts, TCP keepalive and a periodic connection health check through Redis URL options.

## Verification performed in this build environment

- `compileall` across backend source, tests, migrations, scripts, NexaTech store source and tests: passed.
- Focused backend service/domain/security suite: 240 passed, 1 deselected, after excluding a test that requires the unavailable optional `ddgs` package. The tested areas include discovery aggregation/cache/fallback, bounded Google News citation resolution, GDELT links, Analyst service history, Redis URL option construction, public HTTP fetcher policy and configuration.
- Analyst, Trends and Competitors HTTP API suites: 39 passed using import-only stubs for `psycopg` and `redis` because this build container lacks those drivers and the API tests configure neither database nor Redis. No live database or Redis connection was attempted.
- NexaTech store suite: 12 passed.
- TypeScript/JSX syntax transpilation for all changed frontend files: passed. This is a syntax check only, not a substitute for the full TypeScript project check or Vitest.
- Frontend Vitest, ESLint, TypeScript project check, production build and browser E2E could not be run here: npm registry DNS was unavailable, offline npm cache lacked a required package, and the available Node version was 22.16.0 while this project requires 22.22.2+.
- The reported npm audit summary contained one critical finding, but no package/advisory detail was supplied and the npm audit endpoint could not be reached from this environment. No blind `npm audit fix` was applied because it can introduce breaking dependency updates.
- PowerShell scripts were reviewed but cannot be executed in this Linux build environment.
- No live Neon/Upstash, real competitor source or production deployment test was run for this patch.

## Release status

**Hardened release candidate; not production-certified.** The existing v9.3.1 security hardening is retained. Before deploying with customer data, complete the P0 and P1 gates in `docs/PRODUCTION_READINESS_REMAINING.md`. In particular, validate the v9.3.1 runtime database-role migration on a disposable PostgreSQL branch and provide the full npm audit advisory output so the critical frontend dependency can be remediated deliberately.
