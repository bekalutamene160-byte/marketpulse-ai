# Phase 6 Report — Universal public website connector

**Status: implemented and PROVEN on real infrastructure (embedded real PostgreSQL with
the production role topology + a real local HTTP server for the wire).**

> **v1 scope:** migration `0006`, the web-source lifecycle (register → inspect →
> approve → schedule/pause/resume → sync), the bounded HTTP fetcher with SSRF/robots/
> budget policy, static-HTML extraction (JSON-LD first, honest fallbacks), the central
> persistence path with evidence, the `web_collect` worker step + dispatcher sweep,
> the `/sources/web` API, and the Sources page in the frontend.

## What was built (blueprint §20 Phase 6 build list, nothing more)

1. **Domain (`domain/web_collection.py`)** — closed vocabularies (`SourceStatus`,
   `CapabilityStatus`, `WebCapability`), the stable error codes (18.1), the SSRF
   deny-list (`is_forbidden_ip`, `assert_safe_addresses` — loopback, private,
   link-local incl. the cloud metadata endpoint, multicast, reserved, unspecified;
   IPv4-mapped IPv6 unwrapped), redirect policy, robots parsing (RFC 9309 subset,
   longest-match, our token + `*` groups only), `WebCollectPolicy` budgets as data,
   the extracted-page vocabulary and the 9.4 failure-backoff math. Pure functions, no I/O.
2. **Infrastructure connectors** — `http_fetcher.py` (the ONLY network path for web
   sources: policy → resolve → deny-list EVERY hop → robots → dial the VALIDATED IP
   with real TLS SNI → capped streaming read → content-type gate; denials are permanent,
   network failures transient); `html_extract.py` (JSON-LD `Product`/`Offer` first,
   `og:`/`product:` meta fallback, price-element hints, same-site link discovery);
   `domain_rate_limiter.py` (per-registrable-host pacing, injected clock);
   `web_connector.py` (the `SourceConnector` contract + the bounded page walk).
3. **Ports (application layer)** — `WebSourceRepository`, `SourceCapabilityRepository`,
   `WebPageSource`, `WebInspector`, `FetchedPage`, `policy_from_budgets`. Application
   services import ONLY ports + domain — the architecture gate enforces it.
4. **Application services** — `web_sources.py` (intake: register/inspect/approve/
   pause/resume/sync-gate with audited state changes; forbidden destinations BLOCK the
   source permanently, robots denials report without blocking, transient failures are
   503); `web_collection.py` (one attempt: run row → page walk → evidence per page →
   central validated persistence via `FixtureImportService` → batch report → health +
   cadence/next-sync or 9.4 backoff; attempt numbering is append-only).
5. **Worker** — `web_collect` executor (env wiring: connector, limiter, phase-scoped
   transactions) and the dispatcher sweep extended: approved sources whose
   `next_sync_at` is due get a durable `web.collect` run with idempotency
   `webcollect:{source}:{due}` (0006 narrow-read policy for the cross-tenant discovery).
6. **API** — `POST /sources/web`, `POST /sources/{id}/inspect`, `/approve`,
   `/pause`, `/resume`, `/sync` (202 + Idempotency-Key, duplicates answer
   `duplicate: true`), `GET /sources/{id}` (web detail). Owner/admin writes enforced.
7. **Migration 0006** — web lifecycle columns on `sources`, RLS unchanged (tenant
   policy already covers the row), capability rows reuse `source_capabilities`.
8. **Frontend** — Sources page: register, inspect (honest capability report), approve
   with category + cadence, pause/resume, sync-now; nav entry; vitest coverage.
9. **Config** — bounded settings: `web_max_pages` 25, `web_inspect_max_pages` 3,
   `web_max_page_bytes` 1 MiB, `web_timeout_seconds` 10, `web_per_domain_interval_seconds`
   2.0, `web_max_redirects` 3, `web_user_agent` (identifies the bot, respects robots).

## Bugs the verification caught (all fixed before ship — the reason the gates exist)

1. **SSRF deny-list crash**: `is_forbidden_ip` iterated class-level *property objects*
   (`IPv4Address.is_loopback` is a property, not a bound method) → `TypeError` on the
   first check. The SSRF gate would never have blocked anything. Fixed + 13 deny-list tests.
2. **Infinite robots recursion**: `_get()` consulted robots per hop and `fetch_robots()`
   itself called `_get()` → every real fetch would recurse forever. Fixed with a
   `check_robots` flag on the robots fetch; proven by the cached-robots test.
3. **`is_not_none()` on SQLAlchemy columns**: the dispatcher's due-source sweep crashed
   at runtime (phase-5 live tests caught it). Fixed to `.is_not(None)`.
4. **INSPECT endpoint missing its connector argument** (guaranteed `TypeError`) and a
   dead connector local in `deps.py` — rewired: deps exposes the connector, the router
   passes it, per the same pattern as the worker executor.
5. **Missing `failure_backoff_seconds` import** — a `NameError` on every failed
   collection with a cadence. Found by ruff F821.
6. **Missing `urljoin` import in the fetcher** — a `NameError` on the first redirect.
   Found by ruff F821.
7. **Snapshot missing `created_at`/`updated_at`** — every web-source detail read would
   500 on the response model. The API tests caught it; the port now carries the timestamps.
8. **Layering violations**: application services imported infrastructure adapters
   directly; the architecture gate failed. Vocabulary moved to the domain, narrow
   protocols (`WebPageSource`, `WebInspector`) added to the ports, services rewired —
   the phase 0–5 hierarchy is preserved and enforced by `test_architecture.py`.

## Verification (all green, zero errors)

- `uv run ruff check src tests scripts` — clean; `ruff format --check` — clean (the
  pre-commit gate); `uv run mypy src` — 125 files, no issues.
- Unit: **428 passed** (Phase 6 added 137: SSRF/robots/redirect/budget policy 40
  (parametrized), extraction 16, fetcher 19 on a real local HTTP server, rate limiting
  10, intake lifecycle 22, collection service 12, API 18 — plus the phase 0-5 suite
  still green).
- Integration (real PostgreSQL, app-role/direct-role topology): **25 passed, 1 skipped**
  — the skip is the Redis probe without `MP_REDIS_URL` in the sandbox; on the operator's
  real Upstash it passes (24/24 in the Phase 5 gate).
- Doctor: **all 10 checks OK** at migration head `0006` ("database is at 0006 (head)").

## Honest limits (reported, not hidden)

- Inspection and collection are STATIC-HTML only: JSON-LD → meta → price-element
  priority, `unknown` when a page shows nothing. JavaScript-rendered catalogues will
  report `not_verified` capabilities instead of pretending (ADR-027 records the
  browser-fallback path as a future adapter behind the same ports).
- Pagination is `unknown` (not probed in bounded inspection); discovery follows
  catalogue-looking same-site links under the page budget.
- Robots is crawl coordination, not authorization: an explicit 401/403/429 stops us
  regardless of what robots.txt allows, and a missing robots.txt restricts nothing but
  authorizes nothing.
