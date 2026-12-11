# MarketPulse AI v9.3.0 — UI, performance and provenance hardening

Release date: 2026-12-01

## Product experience

- Rebuilt the authenticated shell with grouped navigation, a compact workspace top bar, clearer active states, and a consistent dark navy / restrained gold / cyan design language.
- Standardized page titles, section cards, empty states, input focus states, tables, and connection banners across the product.
- Added low-layout-shift route skeletons and hover/focus route prefetching while preserving lazy-loaded feature pages.
- Applied the shared page introduction and information hierarchy to Competitors, Notifications, Global Trends, Customer Voice, AI Analyst, Price Intelligence, Opportunities, Monitoring, and Reports.

## Evidence provenance

- The AI Analyst now resolves every model-selected citation against references returned by successful, gateway-approved tool calls. Citation labels, timestamps, and URLs are server-canonical; an invented or unknown reference causes the answer to be rejected rather than displayed as grounded.
- Public web, complaint, and trend-news discovery tools now return the same structured results/citations/limitations contract expected by the tool gateway.
- Original URLs are surfaced for customer feedback items and themes, global trend signals, product observations, price history and changes, competitor records, notifications, reports, and opportunity evidence when the source URL was retained.
- Source links accept only HTTP(S) URLs and open in a new tab with `noopener noreferrer`. Missing or malformed URLs are shown honestly; a syntactically valid link is not a guarantee that the external publisher is currently reachable.

## Analyst behavior

- The deterministic no-key fallback no longer sends an empty product ID to UUID-required price/history tools. Broad price questions now return the stored product choices and ask the user to select one before attempting a comparison.
- Existing one-agent / gateway architecture and deterministic scoring model are preserved.

## Startup and runtime

- Normal demo startup uses `uv run --no-sync` after setup has installed locked dependencies, avoiding repeated dependency resolution/synchronization each time the four local processes are opened.
- Setup now enforces the Node.js version required by the current locked frontend dependencies (22.22.2+ / 24.15.0+ / 26+).
- TanStack Query retains cached page data for five minutes and treats reads as fresh for one minute; explicit mutations continue to invalidate affected queries.

## Verification and limitations

- Python source and test files pass `compileall` syntax validation.
- Focused offline tests passed: **150 passed, 4 deselected** across alert services, Analyst gateway/service and discovery contracts, opportunity evidence, price-intelligence domain/service, report composition/export, trend/feedback validation, and LLM citation canonicalization. The four deselected tests require the unavailable PydanticAI provider package.
- The deterministic broad-price-question flow was exercised directly and returned a safe clarification with the catalogue citation.
- The full backend suite was not run. This environment lacks `psycopg` and `pydantic-ai`; package installation could not reach PyPI because DNS/network access was unavailable. Live PostgreSQL/Redis integration tests therefore remain unverified.
- Frontend `npm ci`, Vitest, ESLint, full TypeScript type-check, and production build could not be run because npm registry DNS was unavailable. All 55 TypeScript/TSX files passed a syntax/transpilation parse. The current environment has Node 22.16.0, outside the locked frontend runtime range (22.22.2+, 24.15.0+, or 26+).
- Live database/Redis, LLM provider, source-site reachability, scheduled monitoring, and public deployment were not verified in this environment. Do not interpret this release as proof of production operation.
