# Final Implementation Baseline — MarketPulse AI v9.4.2

**Date:** 2026-12-02
**Auditor role:** senior architect / AI engineer / backend / frontend / security / data / QA / DevOps (per the master implementation directive)
**Baseline artifact:** `MarketPulse-AI-v9.4.2.zip` (sha256 `932505892b661273f2692e0828da81b01cd54e9bc0e78d40d706ea1f8867cb90`, verified before extraction)
**Version lineage reviewed:** v9.3.2 → v9.4.0 → v9.4.1 → v9.4.2 (all four archives extracted and diffed; sha256 sidecar files for 9.3.2/9.4.0/9.4.1 all match)

---

## 1. Version lineage (what each release added)

| Version | Focus (from release notes + diff) |
|---|---|
| v9.3.2 | Parallel multi-provider discovery with per-provider provenance; Google News weekly coverage counts; GDELT real article-list links; manual evidence requires HTTP(S) citation; Analyst persisted run history; worker Redis health checks; NexaTech launcher venv fix. |
| v9.4.0 | Research workspaces (Competitors/Trends/Customer Voice) reorganized with evidence briefs + downloadable Markdown reports; Analyst deterministic/LLM mode distinction; `list_competitors` tool; honest trend measure/unit labeling; removed fake row-count confidence. |
| v9.4.1 | **Critical LLM fix:** no-arg tool wrapper sent `unused` arg → gateway rejected; now `{}`. Cross-page tools (dashboard overview, connected sources, monitoring runs, reports list/detail); `create_report_draft`; centralized `LLM_TOOL_SPECS` with parity tests; strict Pydantic structured-output validation; per-turn budgets; server-resolved citations; research UX (sticky discovery panels, distribution charts). |
| v9.4.2 | **Critical config fix:** `make_env.py` dropped all `MP_LLM_*` settings (Analyst silently fell back to stub). Added `configure_llm.py` (updates only LLM keys, preserves DB/auth settings, hidden key input); extended `make_env.py` with optional LLM block. |

**Conclusion:** the lineage is coherent — each release fixed a real defect from the prior one. The v9.4.2 tree is the most complete and is the baseline.

## 2. Repository structure (verified)

- **Backend** (`backend/`, Python 3.12, uv lockfile): layered architecture `api/ → application/ → domain/ → infrastructure/` + `worker/`, exactly per blueprint §5.4. 15 Alembic migrations (0001–0015), 42 tables, 38 RLS-enabled, 25+ policies. 965 unit tests + 42 integration tests in 68 files. Analyst tool catalog (22 LLM tools), Tool Gateway, PydanticAI adapter behind port, deterministic fallback analyst.
- **Frontend** (`frontend/`, React 19 + TS + Vite + Tailwind 4 + TanStack Query + Recharts): 18 page components matching blueprint §13.1 navigation, 93 Vitest tests in 18 files, Playwright E2E walkthrough (`e2e/walkthrough.spec.ts`).
- **NexaTech demo store** (`nexatech-store/`): separate fictional WooCommerce-shaped Python store with its own tests.
- **Docs**: 40+ docs (ARCHITECTURE, DATA_MODEL, SECURITY, DEPLOYMENT, PROJECT_STATE, PRODUCTION_READINESS_REMAINING, 28 ADRs, phase reports 0–15, release notes 9.3.0–9.4.2, COMPETITIVE_PRODUCT_BENCHMARK).
- **Infra**: docker-compose (postgres, redis, pgdata), setup.ps1/setup.cmd (Windows), start_demo launchers, GitHub Actions CI, pre-commit.

## 3. Verified baseline test results (this audit, real environment)

This is the first build environment in the project's history where **all** of the following ran for real:

| Check | Result before fixes | Result after Stage-1 fixes |
|---|---|---|
| `uv run pytest` (unit) | 1013 passed / 42 deselected | **1013 passed** |
| `uv run pytest -m integration` (real PostgreSQL 16.2 + real Redis) | never run in v9.3.2–v9.4.2 build envs | **42 passed** |
| `uv run ruff check src tests scripts` | 13 errors | **0 errors** |
| `uv run mypy src` | 3 errors | **0 errors (201 files)** |
| `npx tsc -b --noEmit` | 0 errors | **0 errors** |
| `npm run test` (Vitest) | 4 failed / 89 passed | **93 passed** |
| `npm run lint` (ESLint) | 75 errors | **0 errors** |
| `npm run build` (production) | not run | **success (742 ms)** |
| `alembic upgrade head` on fresh PG | never run here | **0015 applied cleanly** |
| Runtime roles bootstrap + RLS check | never run here | **3 roles NOBYPASSRLS, 38/42 tables RLS-on, 7 RLS/tenant-isolation integration tests pass** |

### Defects found and fixed during the audit (commit `679f7b7`)

1. **Real latent bug (mypy caught):** `worker/executors.py::_fire_health_alert` read `Source.source_url`, which does not exist on the Phase-3 domain `Source` entity — a source-health alert for a failed web collection would crash the best-effort alert path (silently, at DEBUG). Fixed to use `SqlAlchemyWebSourceRepository.get_snapshot` (which carries `source_url`). 
2. **4 stale frontend tests** asserting v9.4.0 UI copy that v9.4.1 intentionally renamed (release notes: "Updated Analyst operating-mode copy"), plus async race on run-history rows. Vitest was never executed in the v9.4.1/v9.4.2 build environments, so these shipped unnoticed. Tests updated to the documented copy with proper `findByText` waits.
3. **75 latent ESLint errors** (same root cause — lint never ran since v9.4.0). Fixed with typed `jsonb` stringification helpers (`src/lib/jsonb.ts`), explicit `String()` conversions, removal of dead `disabled` attributes, error-boundary-safe `SourceLink` (no JSX in try/catch), and lossless `csvCell` JSON rendering (objects no longer export as `[object Object]`).
4. **3 mypy errors** (dict typing, `Any` return annotation) and **13 ruff errors** (import order, 2 long lines, justified noqa).

No application behavior was weakened; no tests were deleted.

## 4. Feature classification (directive §3.3 scale)

**1. Implemented and verified (unit + now real-DB integration):**
- Auth (signup/login/logout, Argon2id, server-side sessions), organizations/workspaces/memberships, tenant context via GUC + RLS, runtime roles.
- CSV import (upload→mapping→preview→idempotent commit), catalogue, categories (config-driven schemas; laptop/smartphone/monitor fixtures).
- Workflow engine (outbox → Redis → Dramatiq worker, leases, retries, cancel, replay), scheduler due-sweep.
- Web sources: SSRF-safe stdlib fetcher, robots policy, capability inspection, approval gate, scheduled sync, health/backoff.
- Competitors: lifecycle (candidate→verified→approved→monitored), discovery (DDG/Google News/GDELT/Reddit/HN providers, bounded parallel, provenance), approval queue, monitoring reuse.
- Product matching (layered L1–L4, exact/probable/ambiguous, human review, variant comparability caps), price intelligence (currency/variant buckets, history, position), change detection.
- Alerts: deterministic dedupe keys, severity, cooldown, digest cap, in-app center, read/ack/resolve, preferences, honest unconfigured email adapter.
- Trends/Customer Voice: closed measure/unit vocabularies, methodology+limitations mandatory, privacy filtering, deterministic keyword-lexicon themes, sample honesty.
- Opportunity engine: pure weighted score, separate confidence, evidence links, review states, reproducibility assert.
- AI Analyst: Tool Gateway (10 ordered checks), 22 tools + parity tests, deterministic fallback, PydanticAI adapter, budgets, structured output validation, server-resolved citations, run history, memory editor, rate limits, SSE presentation-streaming endpoint.
- Reports: 4 deterministic composers, Markdown/CSV export, idempotency.
- Ops: health/live/ready, ops overview, usage summary, audit events, health report.
- Frontend: 18 pages, dark-navy/gold design system, loading/empty/error states, responsive.

**2. Implemented but not previously verified — now verified in this environment:**
- Full integration suite (42 tests) on real PostgreSQL + Redis.
- Migration chain 0001→0015 on a fresh database; RLS actually enforced; roles cannot bypass.
- ESLint/tsc/build gates (now green).

**3. Partially implemented:**
- **Analyst streaming:** SSE endpoint streams the *persisted* answer in chunks (honest presentation streaming). True token-by-token generation streaming is NOT implemented (provider capability registry says `streaming=False`). Directive §9.3 requires true token-by-token streaming.
- **Evals:** only 9 golden cases exist (directive/blueprint §17.2 requires ≥100). Harness, judges, and runner exist and run green on the 9.
- **Overview dashboard:** exists but is ops/usage-oriented (workflow counts, agent runs) — not the full business-intelligence dashboard (products, competitors, price changes, discoveries awaiting review, freshness) required by directive §9.6/blueprint §13.2.
- **Provider health view:** providers have failure classification and registry notes, but there is no persistent provider-health endpoint/UI showing last success/failure/category/fallback (directive §8.3).
- **Wikipedia research provider:** absent (DDG comment notes engines "wikipedia/grokipedia stay out"). Directive §8.2C requires it.
- **S3-compatible evidence storage:** only `LocalEvidenceStorage` exists behind the port (explicitly documented as not production multi-instance).
- **Observability:** structured JSON logs exist; OpenTelemetry is designed (ADR-0013) but not wired.
- **Customer Voice sources:** Reddit (public JSON) is the discovery source; ingestion is manual/API-driven. Directive §8.5 requires ≥2 permitted source *types* demonstrably working end to end.

**4. Missing:**
- PDF report export (deferred per FR-085 "later"; directive §9.7 says implement if reliable).
- Email verification/password reset/invitation flows (documented P1 gap).
- Browser E2E for all six directive journeys A–F (one walkthrough spec exists).
- `docs/INTEGRATIONS.md`, `docs/AGENT.md`, `docs/EVALUATIONS.md`, `docs/OBSERVABILITY.md`, `docs/RUNBOOK.md` (blueprint §23 requires them).

**5. Blocked by external credentials/services:**
- Live LLM provider runs (no API key in this environment; deterministic path verified instead — by design).
- Real public-website competitor collection depends on the operator's approved sources (the landscape export shows ethiosupercomputers.com approved; network access from this sandbox to arbitrary sites must respect source policies; tests use controlled fixtures).
- Email delivery (no SMTP credentials; adapter honestly refuses).
- S3 (no bucket/credentials; local adapter is the honest stand-in; port allows later swap).

## 5. Known technical debt / risks

1. Eval corpus (9 cases) far below the 100-case release gate — the largest single remaining work item.
2. Analyst true token streaming absent.
3. Overview dashboard not yet the §13.2 business dashboard.
4. No persistent provider-health view.
5. No Wikipedia provider.
6. Local-only evidence storage.
7. No OTel wiring (logs exist, traces don't).
8. PDF export absent.
9. Demo data labeling: NexaTech is a separate fictional store (good), but the operator's real workspace currently mixes discovery candidates from different markets in one register (the uploaded landscape export shows NYC/Addis Ababa mixed; market is "not recorded" on all rows) — a data-quality/workflow issue, not a code defect; the UI already records market per competitor.
10. Two `.pyc`-bearing `__pycache__` dirs shipped in the zip (cosmetic).

## 6. Features that must be preserved (non-negotiable)

- Single-agent architecture (ADR-0007) — no multi-agent.
- Deterministic services own all numbers (ADR-0009).
- Tool Gateway on every tool call; `FORBIDDEN_TOOLS` never registered.
- Append-only observations + current projections (ADR-0005).
- Owner approval gates for competitor monitoring (ADR-0010).
- RLS + tenant GUC + NOBYPASSRLS runtime roles (ADR-0022/0027).
- SSRF-safe fetcher with re-validation per redirect (ADR-0016).
- Honest-provider pattern: unconfigured services refuse loudly, never fake success.
- In-app notifications without mandatory paid email (ADR-0012).
- Deterministic fallback analyst when LLM is unavailable (ADR-0018).

## 7. Prioritized implementation plan (Stages 2–5)

**Stage 2 (DB/security/operational):** S3-compatible storage adapter behind the existing port (env-configured, local fallback honest); OTel-compatible structured trace spans (correlation IDs) across API→outbox→worker→tools without new heavy deps; worker resilience verification (crash/restart/duplicate/outbox replay — extend the existing live workflow tests); document INTEGRATIONS/RUNBOOK/OBSERVABILITY.

**Stage 3 (local market intelligence):** end-to-end collection proof from one permitted source using controlled fixtures in this environment (real public scraping requires operator-approved targets and is honestly marked unverified otherwise); matching + price history + one deduplicated price-change alert verified live; notification lifecycle tests.

**Stage 4 (research providers):** Wikipedia provider (MediaWiki API, contract + failure tests); persistent provider-health endpoint + UI; research capability matrix doc; Customer Voice second permitted source type (manual/CSV feedback import already exists — verify both paths); provider fallback isolation tests.

**Stage 5 (agent/evals/UX):** true token-by-token streaming (SSE from the provider adapter with fallback to current behavior); expand golden eval set 9 → ≥100 reviewed cases covering all directive categories; run evals and report real scores; Overview business dashboard (real persisted metrics with defined calculations); PDF export if dependency-light and reliable; browser E2E for journeys A–F (Playwright already configured); final documentation set + FINAL_IMPLEMENTATION_REPORT.md.

## 8. Risks and dependencies

- **Time/scope:** the directive's five stages represent weeks of work; the plan above sequences the highest-value verifiable items first. Progress checkpoints go to `docs/FINAL_IMPLEMENTATION_PROGRESS.md`.
- **External services:** no LLM key, no S3, no SMTP, no guaranteed outbound access to specific competitor sites from this sandbox. Everything needing those is implemented + mock/contract-tested and honestly labeled.
- **Regression risk:** every change rides the existing gates (unit + integration + lint + typecheck + build); baseline commit `ab89362` and tag `v9.4.2-baseline` provide the rollback point.

---

**Audit status:** complete. No application functionality was modified during the audit beyond the defect fixes listed in §3 (each with tests re-run green). Implementation proceeds to Stage 2.
