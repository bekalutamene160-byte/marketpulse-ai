# MarketPulse AI v9.4.0 — research workspaces, evidence briefs, and Analyst improvements

**Release date:** 2026-12-02  
**Status:** hardened development/release candidate; not production-certified.

## Product changes

### Competitors workspace

- Reorganized the page around a competitive landscape register, clear lifecycle metrics, a local evidence assessment, and a filterable saved competitor list.
- Moved discovery and manual registration into clearly labeled expandable workflows instead of presenting every input and queue as one undifferentiated page.
- Made the owner approval queue conditional and visually distinct from the saved register.
- Discovery records now retain the original public result URL, title, and publication timestamp as evidence metadata; the UI exposes the discovery snippet and source reference separately from the candidate website.
- Added a downloadable Markdown competitive-landscape report built from saved competitor records.
- Added explicit loading and error states for the main register, approval queue, and selected profile.

### Global Trends workspace

- Added a structured global technology signal brief with saved-observation, topic, source, and geography coverage.
- The brief reports the latest movement only against a matching prior observation (same topic, geography, source, measure, and unit); otherwise it explicitly says no comparable baseline exists.
- Expanded trend details to show the article titles, publication dates, publisher links, and available RSS summaries represented by each weekly signal. The Markdown report includes those bounded source summaries where supplied.
- Added a downloadable Markdown report containing saved observations, source URLs, methodology, and limitations.
- Added explicit loading and request-failure states so an API error is not presented as an empty market.
- Preserved the rule that global news coverage and search interest are different measures and neither is local sales or proof of demand.

### Customer Voice workspace

- Added a structured category-level customer signal brief with evidence count, derived-theme count, source coverage, strongest repeated theme, negative-theme overview, and validation guidance.
- Theme cards now show permitted supporting excerpts alongside evidence counts and source links. Text not permitted for reuse remains hidden.
- Added a downloadable Markdown report containing derived themes, permitted evidence excerpts/metadata, source URLs, and sampling limitations.
- Fixed a refresh defect: saving discovered feedback now invalidates the saved feedback-item and theme queries for the active category.
- Added explicit loading and request-failure states for evidence and theme data.
- Discovery, evidence review, and manual entry are separated into expandable workflows to reduce visual clutter.

### AI Analyst

- The page now explicitly distinguishes **deterministic evidence lookup mode** from **LLM reasoning mode**, including provider/model and prompt version where available. This addresses the fact that an unconfigured installation defaults to deterministic lookup and is not a general conversational LLM.
- Updated suggested questions to target concrete workspace operations and saved evidence.
- Improved conversation, capability, and thread loading/error feedback.
- Added the `list_competitors` read-only tool so broad competitive-set questions can retrieve registered competitors, lifecycle, market, classification, and category coverage.
- Deterministic price/history questions can resolve an unambiguous product name from the saved catalogue before calling the product-specific tool. Ambiguous names still require user clarification.
- Deterministic trend answers now preserve the actual trend measure, unit, source, geography, methodology, and small-sample marker. News coverage is no longer mislabeled as relative search interest.
- Removed the deterministic confidence score that was based only on result-row count. The lookup path now leaves confidence unset rather than pretending row count is a complete evidence-quality model.
- Improved LLM tool descriptions and the agent's intent/tool-selection guidance. The LLM tool set now includes the competitor register and opportunity detail lookup. Prompt version is now `analyst-v2`.

### Shared research presentation and exports

- Added reusable metric and structured intelligence-brief components.
- Added a dependency-free Markdown download helper for page-level evidence reports.
- `DiscoverPanel` now refreshes saved evidence after ingestion, not only after search results are discovered.

### Documentation

- Replaced the root README with a hiring-ready project overview covering the problem, capabilities, evidence model, Analyst modes, architecture, stack, repository map, local setup, test commands, limitations, and production gates.
- Updated the visible build tag to `v9.4.0` and the Windows setup banner.

## Verification performed in this build environment

- Python `compileall` across backend source and tests: **passed**.
- Focused backend domain/service/gateway/discovery/competitor/trend regression suite: **124 passed, 1 deselected**. The deselected test requires the optional `ddgs` package, which was not installed in this build environment.
- Analyst, Analyst streaming, Trends API, and Competitors API suites: **46 passed**. Database and Redis driver imports were stubbed for these tests; no live PostgreSQL or Redis connections were made.
- NexaTech demo-store test suite: **12 passed**.
- TypeScript/JSX syntax transpilation for 11 modified frontend source/test files: **passed** (syntax only; not a full TypeScript project check).
- Full backend unit collection was attempted but could not complete because the environment lacks runtime drivers (`psycopg2`) and the optional `pydantic_ai` package; an optional `ddgs`-dependent test was also unavailable. Focused suites above were run with import-only PostgreSQL/Redis stubs and made no live connections.
- The previous user-provided frontend audit log reported one critical npm advisory. It remains unresolved in this release because the advisory details were not available and the audit registry could not be reached here; no blind `npm audit fix` was applied. Supply `npm audit --json` in the next pass for a targeted remediation.
- ZIP integrity, complete frontend project typecheck, ESLint, Vitest, production build, browser E2E, Ruff, mypy, and full integration suite: **not run** in this environment. Frontend dependencies and several backend optional/runtime packages were unavailable, and outbound package downloads were blocked.
- Live LLM provider behavior, real public-source collection, deployed Neon/Redis, Windows PowerShell launch, and production topology: **not verified**.

## Known limitations and remaining gates

- The default Analyst remains deterministic when no LLM provider is configured. Flexible natural-language synthesis requires a supported LLM provider and a successful live evaluation.
- Page-level reports are deterministic summaries of persisted evidence; they do not fetch every source article and do not replace full source review. Their coverage is limited to the saved records loaded by each page.
- Customer Voice themes remain deterministic lexicon-derived interpretations, not a trained sentiment model or representative survey.
- Full frontend test/build gates and full backend static/test gates must pass before release.
- Existing production blockers remain: live restricted-role migration proof, object storage, distributed rate limiting, isolated browser worker, production deployment artifacts, observability, account lifecycle, backup/restore, real competitor collection proof, two permitted feedback source types, and a 100-case Analyst evaluation.

See [`PRODUCTION_READINESS_REMAINING.md`](PRODUCTION_READINESS_REMAINING.md) before any public deployment.
