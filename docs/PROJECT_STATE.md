# PROJECT STATE — MarketPulse AI (cumulative build memory)

> **Current release note (2026-12-02):** The repository has advanced to v9.4.2. This cumulative document contains historical phase notes; its old environment details, file counts and test totals are not a current certification. Read `docs/RELEASE_NOTES_v9.4.2.md` and `docs/PRODUCTION_READINESS_REMAINING.md` for the current patch and outstanding release gates.


> **Purpose:** the single file that rebuilds full context in any new session. Everything
> done so far, the invariants that must not regress, the operator's real environment,
> and the current phase's design decisions. Update it at the END of every phase.

## 1. Operator environment (real machine, Windows)

- OS: Windows, PowerShell, paths like `C:\Users\Muler\Desktop\marketpulse-ai-p4\marketpulse-ai`.
- Tooling: `uv` for Python (backend), npm for frontend. Backend commands run from `backend/`.
- Database history: **Neon PostgreSQL**. v9.3.1 adds distinct `marketpulse_app`,
  `marketpulse_provisioner`, and `marketpulse_webhook` runtime roles; the owner/direct URL is
  migration/bootstrap-only in staging/production. Older environment notes below are historical.
- Queue: **Upstash Redis** (TLS `rediss://`), Dramatiq worker. v9.3.2 adds authenticated Redis PING startup checks and keepalive/timeouts for worker connections.
- The local `backend/.env` historically holds `MP_DATABASE_URL`, `MP_DATABASE_DIRECT_URL`,
  `MP_REDIS_URL`; production API services must use the three restricted runtime URLs and
  must not receive `MP_DATABASE_DIRECT_URL`.
  It is UTF-8, correct, and NEVER committed (git-ignored; 0 `.env` files in git history).
- Operator runs: `uv run python scripts/check_setup.py` (doctor) → `uv run alembic upgrade head`
  → `uv run pytest` (unit) → `uv run pytest -m integration` (live Neon+Upstash).
- Phase 5 v2 note: the two worker refusal unit tests now run in an empty cwd
  (`monkeypatch.chdir(tmp_path)` in `tests/unit/test_worker.py`) so a real `.env` cannot
  trigger the phase-4 silent-drop guard during tests. No app code changed in v2.
- Git: full phase 0→12 history ships as `download/marketpulse-ai-phase0-to-phase12.bundle`
  (+ `GIT_PUSH_GUIDE.md`); tags `phase-0`…`phase-12`; the operator pushes to their own GitHub.

## 2. Architecture (binding)

- Source of truth: `MARKETPULSE_AI_SYSTEM_DESIGN.md` (1975 lines). §20 = ordered build plan,
  each phase has a hard exit gate. §21 definition of done. §22 ADRs (ADR-016 governs web
  safety). Dependency direction is MANDATORY:
  `API/Worker → Application use cases → Domain + Ports → Infrastructure adapters`.
  Domain/application never import FastAPI/Playwright/vendor SDKs.
- Backend layers in code: `api/` (routers, schemas, deps) → `application/` (services, ports)
  → `domain/` (entities, closed vocabularies, pure policy) → `infrastructure/` (db models +
  repositories, connectors, storage, queue). Worker: `worker/` (app actors, runtime,
  dispatcher, executors).
- Security invariants: RLS on every tenant table (policies OR-ed only for dispatcher
  id-only discovery); tenant GUC per transaction (`SET LOCAL app.tenant_id`); application
  role owns nothing, NOBYPASSRLS; secrets never logged; append-only observations/audit.
- PostgreSQL is canonical (ADR-0002/0003); Redis is transport only; transactional outbox
  (ADR-0004) for every enqueue; worker claim guard makes duplicate delivery a no-op;
  retries DB-driven with exponential backoff + jitter; permanent errors never retry
  (blueprint 18.2 classification, stable error codes).

## 3. Phase ledger (all verified end to end)

| Phase | Scope | Migration | Key files | Verified by |
|---|---|---|---|---|
| 0 | Repo, design lock, execution contract, CI skeleton, docker-compose | — | README, .env.example, ADR template | doctor, compose skeleton |
| 1 | Tenants, users, memberships, workspaces, RLS, audit | 0001 (+0002 auth sessions) | db models/repos, tenancy, audit | 2-tenant isolation tests, RLS negative tests |
| 2 | React shell, auth screens, API client, protected routes | — | frontend src/app, features/auth, lib/api | auth API/service tests, shell tests |
| 3 | Category schemas (laptop/smartphone/third), products, variants, listings, source contracts, normalization | 0003 | catalogue service/repos, catalogue_schema, normalization, csv_connector contract | fixture imports for 3 categories config-only, invalid attributes rejected |
| 4 | CSV import slice: upload→mapping→preview→idempotent commit→run history | 0004 | ImportService, FixtureImportService, evidence storage, imports router | real CSV upload updates catalogue; re-upload idempotent; rejected rows queryable |
| 5 | Dramatiq+Redis, workflow_runs/steps, outbox, dispatcher, leases, cancel, admin failed-jobs | 0005 | worker/{app,runtime,dispatcher,executors}, WorkflowService | live: enqueue→process, duplicate no-op, restart recovery, retry/backoff, cancel (24/24 on Neon+Upstash) |
| 6 | Universal public website connector | 0006 | see §4 below | see §4 exit gate |
| 7 | Competitor records, discovery, approval | 0007 | see §4b below | see §4b exit gate |
| 8 | Product matching + price intelligence | 0008 | see §4c below | see §4c exit gate |
| 9 | Alerts + notification center | 0009 | see §4d below | see §4d exit gate |
| 10 | Global trends + customer voice | 0010 | see §4e below | see §4e exit gate |
| 11 | Opportunity engine | 0011 | see §4f below | see §4f exit gate |
| 12 | **AI Analyst + guardrails** (current) | 0012 | see §4g below | see §4g exit gate |

Phase status docs: `docs/PHASEn_REPORT.md` (what+proof), `docs/PHASEn_GUIDE.md` (operator
steps). `docs/ARCHITECTURE.md`, `docs/DATA_MODEL.md`, `docs/SECURITY.md`, `docs/DEPLOYMENT.md`.

## 4. Phase 6 design (locked before implementation)

Scope (§20 Phase 6): URL security/SSRF policy, source inspection, capability report,
HTTP fetch/parser path, Playwright fallback, domain rate-limiter, evidence metadata,
source approval, initial scheduled sync.

**Exit gate:** one approved public catalogue collected end-to-end with source URL/time/
evidence; denied/blocked sources stop safely; source health + partial failure display.

Key decisions (all made before coding):
1. **No new runtime dependencies.** Fetcher = stdlib `http.client` + `ssl` with DNS
   resolution + IP validation BEFORE connect (loopback/private/link-local/multicast/
   reserved/metadata blocked), manual redirect control (re-validate every hop), size cap,
   content-type gate, timeout. HTML parsing = stdlib `html.parser`; extraction prefers
   JSON-LD (schema.org Product/Offer), falls back to meta/h1/title heuristics, honest
   `unknown` when absent. Extraction version string recorded (`web-jsonld-v1`).
2. **Playwright = optional fallback**, behind a port: `BrowserFetcher` protocol +
   unavailable default that reports `rendering_limited` honestly instead of pretending.
   The HTTP+static path is the primary path; exit gate does not require browsers.
3. **Robots (RFC 9309 subset)** parsed per host, respected for fetching, reported in the
   capability report; robots is coordination, not authorization (8.5) — an explicit denial
   (403/robots disallow) is a PERMANENT stop with stable code, never retried or bypassed.
4. **Inspection is synchronous and strictly bounded** (like CSV preview): ≤3 pages,
   ≤1 MiB/page, timeouts; produces capability report (statuses `verified`/`not_verified`/
   `unsupported`/`unknown` per capability), sample records, robots status; persists a
   JSONB snapshot + `source_capabilities` current-state rows; requires owner approval
   before any scheduled sync.
5. **Collection runs on the Phase 5 durable machinery, no bypass (8.3):** new
   `RunKind.WEB_COLLECT` (one step `web_collect`, stage-coded stable errors:
   WEB_POLICY_*, WEB_FETCH_*, WEB_PARSE_*, WEB_SOURCE_*). Executor fetches → normalizes
   via `WebsiteConnector.normalize` (shared normalization) → persists through the CENTRAL
   `FixtureImportService.import_records` path → `collection_runs`/`collection_run_items`
   per attempt (attempt = count+1 per source) → page evidence via `EvidenceStorage`
   (kind `web_page`, capped bytes, run.evidence_id = index page) → source health update
   (`last_sync_at`/`last_sync_ok_at`/`last_sync_error_*`/`sync_failure_streak`) →
   `next_sync_at` = now+cadence (success) or backoff `cadence*2^streak` capped 7d (failure).
6. **Scheduled sync = dispatcher due sweep** (initial scheduled sync, §9.4): dispatch pass
   discovers approved sources with `next_sync_at <= now()` via a new narrow read policy on
   `sources` (id-only discovery, same pattern as 0005 outbox policy), then per-org under
   tenant GUC creates the `web.collect` run + outbox event in ONE transaction with
   idempotency key `web-sync:{source_id}:{due_at}` — repeated sweeps cannot double-enqueue
   (unique index from 0005 enforces). Owner can also trigger sync-now via API (same kind).
7. **Source lifecycle vocabulary** (closed, service-validated): `pending → inspected →
   approved → paused`; `blocked` = policy violation (SSRF/forbidden) found at inspect.
   Existing CSV/manual sources default `approved` (usable at creation, unchanged behavior).
   Migration 0006 adds: `source_url`, `status` (default approved), `capability_report`
   JSONB, `last_inspected_at`, `last_sync_at`, `last_sync_ok_at`, `last_sync_error_code`,
   `last_sync_error_message`, `sync_failure_streak`, `sync_cadence_seconds`,
   `next_sync_at`; new `source_capabilities` table (org-scoped, RLS, INSERT+SELECT+UPDATE);
   partial unique `(organization_id, source_url)` where not null; partial index for due scan.
8. **SSRF-safe unit testing of real sockets:** `PublicHttpFetcher` takes an injectable
   IP validator; unit tests spin a real `http.server` on 127.0.0.1 and inject a
   test-only validator that allows loopback. The DEFAULT validator is the secure one
   (deny-list above). Integration tests inject a fake `WebFetcher` — no external network.
9. Frontend: `features/sources/SourcesPage.tsx` — register web source, inspect (capability
   report UI), approve/pause/resume, sync-now, health/freshness display; api.ts additions;
   route + nav entry; vitest coverage with mocked api client.
10. Config additions (bounded Field()): `web_max_pages` (25), `web_inspect_max_pages` (3),
    `web_max_page_bytes` (1 MiB), `web_timeout_seconds` (10), `web_per_domain_interval_seconds`
    (2.0), `web_max_redirects` (3), `web_user_agent` (identifies bot, respects robots).
    Doctor auto-derives the migration head from the folder (no edit needed).
11. Audit actions added: `source.inspected`, `source.approved`, `source.paused`,
    `source.resumed`, `web.collection_completed`, `web.collection_failed`.
12. ADR-027 recorded: stdlib HTTP fetcher + HTMLParser with strict policy, optional browser
    fallback later (keeps dependency surface minimal, policy fully in our control).

## 4b. Phase 7 design (locked before implementation)

Scope (§20 Phase 7): competitor entities, manual competitor setup, category coverage,
discovery provider port, candidate verification, owner review/approve/reject, monitored
source setup.

**Exit gate:** owner can manually add a competitor and approve monitoring; discovery
candidates remain unmonitored until approved; one competitor covers laptops AND
smartphones without duplicate business records. All proven live (real PostgreSQL, RLS).

Key decisions (all made before coding):
1. **ONE competitor table, no separate candidate table** (§4.2 ladder is the lifecycle):
   `competitors.lifecycle` = candidate → verified → approved → monitored, exits
   paused/rejected; `classification` = direct/adjacent/potential/irrelevant (owner's
   evidence-based label, NOT a discovery output); `origin` = manual|discovery. Discovery
   candidates are rows with lifecycle=candidate + §8.6 provenance columns
   (discovery_request_id, discovery_evidence, unresolved_questions, discovered_at).
2. **Coverage facts are separate rows** (FR-033/034, §8.7):
   `competitor_category_coverage` unique per (org, competitor, category_slug) with
   status/confidence/evidence/verified_at. Verification stores a site-wide report on the
   competitor row; the OWNER assesses coverage (discovery proposals seed `unknown` rows).
3. **Dedupe is a database guarantee**: partial unique index
   uq_competitors_org_url (org, canonical_url) WHERE NOT NULL; the service canonicalizes
   URLs EXACTLY like Phase 6 (http/https only) and strips trailing slashes (dedupe-stable:
   `/catalog` == `/catalog/`). Name-only competitors are valid (no URL to dedupe).
4. **Discovery provider is a PORT, unconfigured by default** (§8.6): `SearchProvider`
   protocol + `UnconfiguredSearchProvider` that raises DISCOVERY_PROVIDER_UNCONFIGURED;
   the request completes HONESTLY with that code (status completed + error fields). No
   paid search API is required; manual setup always works. A real adapter is a later,
   config-gated addition behind the same port.
5. **Verification reuses the Phase 6 inspection machinery** — the SAME bounded
   connector (SSRF/robots-checked, inspect budgets), NO source row created, report (or
   the honest failure) recorded on the competitor. Candidates stay unmonitored (ADR-010).
6. **Approval is the gate (FR-035)**: discovery candidates MUST be verified first
   (COMPETITOR_UNVERIFIED); a verification that found a FORBIDDEN destination blocks
   approval whatever the origin (the site can never be collected). `start_monitoring`
   creates the source via intake.register_monitored: status=approved (the owner's
   approval IS the gate — ADR-010), is_customer_owned=False, capability_report = the
   verification report carried over (never fabricated), sync_category_slug = the
   monitored category, cadence set, sources.competitor_id links the pair. One source
   per competitor site (the 0006 unique index stands); additional categories are
   coverage rows, collectable later by changing the monitored category.
7. **Monitoring reuses the Phase 6 worker path** end to end: web_collect executor,
   dispatcher due sweep, health, 9.4 backoff — NO new worker kind. pause/resume/reject
   drive the competitor lifecycle AND its source together (reject pauses the source;
   remove unlinks it via FK ON DELETE SET NULL — no silent deletion).
8. **Intake additions** (application layer, reused by competitors): register_monitored
   + update_cadence (+ AuditAction.SOURCE_SCHEDULE_UPDATED). SourceSnapshot carries
   competitor_id; SqlAlchemyWebSourceRepository inserts/reads it; the 0007 migration
   adds the FK column.
9. API: /api/v1/competitors (list with lifecycle filter + search, POST manual add,
   GET profile with coverage + source health, verify/approve/reject/pause/resume,
   PATCH details, DELETE, PUT coverage, POST schedule) + /api/v1/discovery/requests
   (POST runs one bounded discovery synchronously, GET status+candidates). Owner/admin
   writes; the stable code lives in `diagnostic` (logged + persisted states), the
   envelope message carries the human cause (phase-0 rule unchanged).
10. Frontend: CompetitorsPage — approval queue (verify/approve/reject), discovery
    question form (provider honesty shown), manual add, all-competitors list with
    lifecycle labels, profile (coverage facts + verification + source health),
    pause/resume/remove. api.ts: competitorsApi + discoveryApi; route /competitors +
    nav entry. 6 vitest tests with a stateful API mock.
11. Audit actions: competitor.created/updated/verified/approved/rejected/paused/
    resumed/removed, competitor.coverage_recorded, competitor.schedule_updated,
    discovery.requested/completed.
12. No new config keys (discovery reuses the web inspect budgets; provider = the
    unconfigured port). No new worker machinery. Migration 0007 is additive only.

## 4c. Phase 8 design (locked before implementation)

Scope (§20 Phase 8): normalized identity, exact/probable/ambiguous matching, human
review, comparable price sets, price observations, history charts, currency-safe math,
change detection.

**Exit gate:** verified sample products match correctly; uncertain cases enter review;
price changes are calculated and historized; incomparable currency/variant values are
not combined. All proven live (real PostgreSQL + RLS).

Key decisions (all made before coding):
1. **The engine is pure and layered** (§10.1, domain/matching.py): L1 identifier exact
   (gtin/sku both-sides-known; a KNOWN-but-different identifier is decisive NEGATIVE
   evidence), L2 brand+normalized-model exact, L3/L4 rules (model tokens 0.5 /
   attributes 0.3 / title tokens 0.2 — title is SUPPORTING evidence only, never
   sufficient). Thresholds: probable ≥ 0.80, review band ≥ 0.55, else unmatched.
   Brand mismatch and category mismatch are hard stops.
2. **Variant comparability caps everything** (10.2 like-for-like): capacity/display/
   color facts parsed per attribute-key semantics (numbers are facts in the key's unit;
   strings parse through the Phase 3 parsers — "512 GB", "1TB"=1024). A conflict caps
   an identifier/identity match at AMBIGUOUS 0.90 — never auto-confirm disagreeing facts.
3. **One product_matches table; §7.4 competitor_product_listings consciously merged**
   (identical semantics, documented in migration 0008). Columns: type/status/score
   Numeric(5,4)/method/matched_fields/conflicts/detail/schema_version/reviewer/
   reviewed_at. ONE CONFIRMED MATCH PER LISTING is a partial unique index. Pending rows
   per pair are legal (ambiguity = alternatives). unique (org, listing, product) pair.
4. **Auto-confirm ladder (service):** best exact/probable result auto-confirms (method
   recorded, NO reviewer — nobody human decided it); further exact/probable candidates
   and ALL ambiguous results land pending; unmatched = reported, no row. Re-propose
   clears only PENDING rows; a human-confirmed row is history and is reported as the
   proposal's confirmed outcome whatever today's verdict.
5. **Matching only maps COMPETITOR listings → CUSTOMER products** (8.7): the candidate
   reader joins listings→sources WHERE is_customer_owned (competitor records never
   compete with each other); the service refuses customer-owned listings (422
   MATCH_NOT_COMPETITOR).
6. **Observations are the history; changes are a PROJECTION** (7.2/FR-044/FR-046,
   domain/price_intelligence.py): detect_changes over consecutive accepted observations
   per SIDE (customer vs each competitor series are different sellers' facts — never
   one merged sequence); equal consecutive values produce NO event; percent guard at
   before=0; extractor version = capture_method (the recorded extraction method);
   confidence LOW when it changed between the pair.
7. **Currency/variant bucketing refuses to mix** (10.2/13.4): buckets keyed
   (currency, variant_key); the history endpoint REQUIRES currency (variant defaults to
   the product's own deterministic key) — an API caller cannot even ASK for a mixed
   series; movement is the OWNER's own price movement; position requires an exact
   bucket match else honest not-comparable.
8. **No new worker kind** (the exit gate needs none): the web_collect executor calls
   MatchService.propose_for_source AFTER a successful import in its own transaction;
   a matching failure NEVER fails the collection (recorded honestly in step output,
   re-runnable via the API). Pending-match prices NEVER leak into comparable sets —
   only CONFIRMED matches feed competitor points (live-proven).
9. API (8 endpoints): POST /listings/{id}/propose-match, GET /matches (status/product
   filter), GET /matches/review-queue (with display context), POST /matches/{id}/
   confirm|reject (reviewer = ctx.user with an explicit 401 guard), GET /products/{id}/
   price-intelligence (buckets+position), GET /products/{id}/price-history
   (currency REQUIRED), GET /price-intelligence (the §13.4 summary — customer-catalogue
   products ONLY, via the candidate reader). Stable codes in diagnostic; envelope
   carries the human cause.
10. Frontend PriceIntelligencePage (13.4): comparison table (price/range/Δvs median/
    samples/last observed/match confidence), review queue with confirm/reject, inline-
    SVG history chart (one currency+variant, customer line vs competitor lines),
    changes table with before/after/confidence. api.ts: matchingApi + priceApi.
    Route /price-intelligence + nav. 3 vitest tests (stateful mock).
11. Audit: match.proposed/confirmed/rejected. No new config keys. Migration 0008 is
    additive only (one table + indexes + RLS + grants).

## 4d. Phase 9 design (locked before implementation)

Scope (§20 Phase 9): rule definitions, thresholds, dedupe, severity, alert persistence,
in-app notification UI, read/acknowledge, delivery outbox, email adapter, preference
settings.

**Exit gate:** a test price change creates exactly one alert; repeated webhook/job
delivery creates no duplicate; owner sees before/after/source evidence; source failures
produce health alerts, not fake market changes. All proven live (real PostgreSQL + RLS).

Key decisions (all made before coding):
1. **Dedupe keys are deterministic functions** (domain/alerts.py, §7.5 idempotency):
   price_change:{after_observation_id}, source_health:{source}:{run_id},
   new_listing:{listing_id}, match_review:{match_id}. The (org, dedupe_key) UNIQUE
   index makes "exactly one alert" a database guarantee — re-running evaluation is a
   no-op (create returns False on duplicate, a NORMAL outcome, via SAVEPOINT
   begin_nested so the caller's transaction is never poisoned).
2. **Only producer-backed kinds exist** (§12.2 minus future phases): price_change,
   source_health, new_competitor_listing, match_needs_review. Trend/feedback/
   opportunity kinds come with phases 10/11 — an unproducible kind would be a lie.
3. **Alert kinds are EXPLICIT — nothing infers** (exit gate): the web_collect failure
   hook fires ONLY source_health (best-effort, logged, then the collection error
   re-raises for the Phase 5 retry machinery); a failed fetch never becomes a market
   change.
4. **The in-app record is unconditional; EMAIL is gated** (§12.4/ADR-012): the alert
   row IS the in-app notification; email deliveries get a row ONLY when the user's
   preferences allow (enabled + min severity + not muted + outside quiet hours — the
   pure email_allowed gate). Quiet hours suppress EMAIL, never the in-app record.
5. **Delivery = one row per (alert, channel)** with attempts/last_error/provider_ref
   (FR-084); repeated delivery increments attempts on the SAME row. The EmailSender is
   a PORT whose default UnconfiguredEmailSender refuses HONESTLY (ALERT_EMAIL_UNCONFIGURED
   → a SKIPPED attempt, never a pretend send). The worker's email.deliver run kind
   (step email_deliver) drains pending deliveries; deliver_one/deliver_pending record
   every attempt. Queued != sent.
6. **Rules are per-org tuning rows** (FR-082): one per (org, rule_type) with threshold
   %/severity/cooldown/enabled; defaults ensured on first use (never re-created after a
   deliberate disable). Price rule: |Δ|% >= threshold; zero/None threshold = every
   change; zero BEFORE price fires (no defined percentage — honest).
7. **Cool-down per (rule, entity)** (§12.4): first occurrence always fires; repeats
   inside the window are suppressed and counted. Digest cap: past 20 newly-created
   price alerts in ONE evaluation, the overflow becomes ONE digest alert (dedupe key
   includes the overflow count — deterministic).
8. **Price alerts reuse the Phase 8 projection**: only the COMPETITOR side fires (the
   customer's own price moves are their actions, not market news); evidence carries
   before/after/currency/variant/source_name/listing_id/observation ids/confidence/
   freshness/why_fired/suggestion (§12.3, suggestion labelled).
9. **No new audit actions** (documented in migration 0009): the alert row records its
   own read/ack/resolve timestamps; delivery attempts live on the delivery row — the
   audit trail stays for decisions, not duplicated state.
10. Transitions: read/acknowledge open to members (reading mail needs no admin),
    RESOLVE is owner/admin (403 for viewers; resolved is terminal → 409). API: 10
    endpoints (list/unread-count/read/ack/resolve, rules list+patch, prefs get/put,
    evaluate price-changes, deliver-pending). Users are GLOBAL (no organization_id) —
    the recipient reader reads by user id alone.
11. Frontend NotificationsPage: inbox with unread badge + status filter, restrained
    severity colors, expandable §12.3 evidence, rules panel (threshold/enable),
    preferences panel (email toggle, min severity, per-kind mutes). 3 vitest tests.
12. Migration 0009 additive only: alerts + alert_rules + alert_deliveries +
    notification_preferences (all RLS + grants + the two unique indexes + the §7.5
    created_at DESC index).

## 4e. Phase 10 design (locked before implementation)

Scope (§20 Phase 10): source adapter contracts, permitted source ingestion,
metadata/methodology, feedback normalization, theme extraction, samples, trend
evidence, limitations, separate dashboards.

**Exit gate:** every insight shows source/date/geography/sample size when available;
small/noisy samples are labelled; trends do not masquerade as local sales data. All
proven live (real PostgreSQL + RLS).

Key decisions (all made before coding):
1. **Only producer-backed scope**: §20's build list has NO alerts, so Phase 9's
   AlertKind/default rules stay EXACTLY as shipped (4 kinds). §12.2's trend/feedback
   alert kinds wait for a later phase — additive then, nothing destroyed now.
2. **The anti-masquerade model** (§10.4/§13.6): trend rows carry a closed `measure`
   (search_interest only) and `unit` (relative_0_100 only) vocabulary, REQUIRED
   methodology + limitations (FR-050), optional sample_metadata (never invented — no
   metadata means "not published by the source", and is_small_sample=False honestly).
   The API exposes GET /trends/label returning the stable §13.6 banner string.
3. **Ingestion is idempotent by natural keys** (§7.5): trends unique
   (org, topic, geography, period, source) — re-ingesting the same external fact is a
   duplicate COUNT, never a second row (SAVEPOINT begin_nested, Phase 9's pattern);
   feedback items unique (org, source_name, external_ref).
4. **Privacy filtering BEFORE storage** (§10.3): sanitize_text strips emails/phones/
   URLs at ingestion; the DB never sees raw text. Reuse-permitted flag controls the
   READ path: items without it return text_included=false + text=null (§14's privacy
   controls) — provenance (source/permission basis) stays visible.
5. **Themes are DETERMINISTIC derived interpretation** (ADR-009, FR-052): keyword-
   lexicon v1 (extractor_version=1, method="keyword-lexicon"), stance from the
   item TEXT's sentiment words (NOT the matched keywords — the first draft made
   everything neutral; caught by the domain smoke test), majority stance with ties →
   mixed, confidence = sqrt(n/25) capped 1.0 (documented curve), evidence_item_ids
   mandatory, THEME_LIMITATIONS text on every row. Same items → same themes;
   regeneration REPLACES the scope atomically (delete+insert in the caller's tx,
   unique (org, scope_key, theme, stance); scope_key exists because SQL UNIQUEs treat
   NULLs as distinct). Empty scope → zero themes, never invented ones.
6. **Observed vs inferred is structural** (FR-053): items = observed evidence, themes
   = inference; separate API sections + separate UI sections with different headers.
7. **The adapter seam**: the owner-only POST endpoints (trends/ingest,
   feedback/ingest, feedback/themes/regenerate) ARE the v1 adapters — their payloads
   are the ADR-011 normalized contracts, so a real external connector plugs in later
   without touching this layer. GET endpoints follow §14: /trends, /trends/{id},
   /feedback/themes, /feedback/items.
8. **Audit**: trends.ingested / feedback.ingested record the ingestion DECISIONS
   (batch uuid + counts in metadata); theme regeneration is deterministic/re-derivable
   so it does not audit. AuditService.record(ctx=..., entity_id=<batch uuid>).
9. **Frontend**: TrendsPage (banner, per-row source/geography/period/unit + SVG
   interest line labelled "not sales", small-sample badge, methodology/limitations on
   expand, manual ingest panel) + CustomerVoicePage (Themes (derived) vs Evidence
   (observed) sections, stance colors restrained, small-sample badges, limitations on
   every theme card, re-derive + add-item panels). Nav #5/#6 per §13.1.
10. Migration 0010 additive only: trend_signals + feedback_items + feedback_themes
    (RLS + grants + the §7.5 created_at DESC indexes + the natural-key uniques).

## 4f. Phase 11 design (locked before implementation)

Scope (§20 Phase 11): configurable category/business fit, deterministic score version,
factor breakdown, separate confidence calculation, supporting and contradicting
evidence, review status.

**Exit gate:** score can be reproduced from stored inputs; factors and weights are
displayed; missing data reduces confidence; no unsupported profit/revenue claim
appears. All proven live (real PostgreSQL + RLS over REAL Phase 3/10 data).

Key decisions (all made before coding):
1. **Only consumer scope**: the engine READS Phase 3 (product counts), Phase 10
   (feedback themes + trend signals) through a narrow `OpportunityInputsProvider`
   port — no existing service/table/test changed. Phases 0-10 untouched.
2. **The engine is PURE** (ADR-009, FR-060): `domain/opportunities.py` owns the six
   §10.5 factors (local_gap, feedback_unmet_need, trend_momentum,
   maturity_availability, business_fit, price_position), the weighted score
   `100*Σ(w·f)/Σ(w_available)` (missing weights EXCLUDED from the denominator — a
   missing factor never punishes or fakes the score; its cost lands on confidence),
   and the SEPARATE confidence formula (FR-062): 0.4*coverage + 0.2*corroboration +
   0.2*sample + 0.2*freshness (30-day freshness decay over 180 days; corroboration
   and sample derive from FACTOR availability, not raw inputs — the no-double-count
   rule applied to confidence too; that bug was caught by the domain tests and fixed
   BEFORE ship). SCORE_VERSION = 1; refresh ASSERTS recompute(breakdown)==score
   before writing (OPPORTUNITY_SCORE_NOT_REPRODUCIBLE otherwise).
3. **Honest missingness** (FR-063): maturity/availability and price-position are
   missing BY DESIGN in v1 (need availability + margin/cost data no connector
   provides); they appear with `available: false` + reason, drop confidence, and are
   listed in assumptions. `LIMITATIONS_TEXT` states "No profitability is claimed
   anywhere"; the domain tests enforce that why/validate_next never mention
   profit/revenue/margin and assumptions only DISCLOSE absence. The stability tests
   in TestHonesty guard this forever.
4. **Weights are configuration** (FR-061): DEFAULT_WEIGHTS in the domain; the owner
   edits via PATCH /opportunities/settings (validated: all six keys present,
   non-negative, at least one positive; fit categories unique with fit 0..1). The
   breakdown rows CARRY the weight used, so the display is always the truth.
5. **Review outranks the engine**: statuses new → under_review → accepted/rejected
   (PROTECTED_STATUSES = the latter three). Refresh UPSERTS per (org, category_slug),
   preserves status/notes/created_at for protected rows, SKIPS rejected categories
   entirely (never resurrects), and replaces evidence links per candidate. Audit:
   opportunities.refreshed (batch uuid + counts), opportunity.status_changed,
   opportunity.settings_updated.
6. **Evidence links** (§10.5/§7.4): supporting/contradicting with source_type
   local_gap|feedback_theme|trend_signal|owner_input and JSONB refs to the REAL
   underlying rows; positive themes and weak (<50) trend values are the CONTRARY
   evidence. The API detail endpoint serves them split by kind.
7. **The provider seam**: `SqlAlchemyOpportunityInputsProvider.gather(org, slug)` —
   product count (join category_definitions), recent (30-day) themes split
   negative+mixed vs positive (MIXED counts as unmet-need per §10.3's
   disagreement/ambiguity — the live test caught the first draft dropping mixed),
   trend signals matched by slug-or-word overlap (documented v1 heuristic), plus
   newest-evidence timestamp for freshness.
8. **API**: the §14 four (GET /opportunities, GET /{id}, POST /refresh,
   PATCH /{id}/status) + GET/PATCH /settings + GET /factors (the six defaults) +
   GET /limitations + GET /{id}/evidence. Owner-only writes; members read. Route
   order: literals BEFORE the parametrized (Phase 10's lesson, applied).
9. **Frontend** OpportunitiesPage (§13.7): score + confidence displayed SEPARATELY,
   factor table with weights and missing reasons, supporting/contradicting sections,
   expandable assumptions/limitations, review select + owner notes, settings panel
   (weights editor + fit categories), honest refresh notice. Nav entry added.
10. Migration 0011 additive only: opportunities (UNIQUE org+category_slug — refresh
    is an upsert), opportunity_evidence, opportunity_settings (UNIQUE org). RLS +
    grants + (org, created_at DESC) + (org, status) indexes.

## 4g. Phase 12 design (locked before implementation)

Scope (§20 Phase 12): PydanticAI agent interface, tool schemas, Tool Gateway, LLM
provider adapters, provider capability registry, memory rules, conversation
persistence, tracing, token/time/tool budgets, grounding and abstention.

**Exit gate:** agent answers catalogue/price/competitor questions with evidence;
prompt injection cannot expand tools or expose data; cross-tenant tests pass; LLM
outage leaves core system operational; >=2 provider adapters pass contract tests.

Key decisions (all made before coding):
1. **Framework hidden** (§10.6): `application/ports/analyst.py` defines
   `AnalystAgent` (answer(request) -> AgentAnswer) and `LLMProvider`
   (generate_structured/stream/health_check) Protocols — nothing above
   infrastructure knows PydanticAI or HTTP details (ADR: hide the framework).
2. **Tool Gateway first** (§11.4's ordered 10 checks): EVERY tool call goes through
   `application/services/tool_gateway.py` — identity, org scope (server-side ctx),
   registered+allowlisted name, role authorization, arg schema+bounds (row caps,
   string caps), audit+trace context, output schema validation. Unregistered or
   non-allowlisted tool => TOOL_NOT_ALLOWED (prompt injection cannot expand tools).
   Tools return structured dicts with freshness + evidence refs + limitations.
3. **The read tool catalogue (11 tools, §11.3)**: get_workspace_context,
   search_catalogue, get_product_history, compare_product_prices, analyze_competitor,
   get_discovery_candidates, get_source_health, analyze_customer_feedback,
   search_global_trends, calculate_opportunities, get_opportunity_details,
   get_recent_alerts — implemented AGAINST the existing repositories/services
   (composition seam; no existing code changed). The 4 write/workflow tools of
   §11.3 (request_competitor_discovery, request_source_inspection,
   create_report_draft, propose_alert_rule) are DEFERRED to their owning phases
   (reports = Phase 13; alert rules owner flow exists) — documented honestly.
4. **Deterministic default analyst** (ADR-018 + §11.6's deterministic path):
   `DeterministicAnalyst` answers the three exit-gate question classes
   (catalogue/price/competitor) by CALLING THE SAME gateway tools and composing
   cited, grounded answers with confidence + abstention when evidence is missing.
   It is the DEFAULT provider so the product works with no LLM key and the outage
   story is real: LLM failure => ANALYST_UNAVAILABLE state, core system untouched.
5. **Two real provider adapters + capability registry** (FR-076, §11.6):
   `OpenAICompatibleProvider` and `AnthropicCompatibleProvider` (HTTP, structured
   output, streaming omitted in v1 => capability registry says streaming=False),
   contract-tested against canned request/response JSON (no network in tests);
   provider/model/api-key from Settings (MP_LLM_PROVIDER/MP_LLM_MODEL/MP_LLM_API_KEY,
   provider-specific base URLs), never hardcoded in domain logic. Fallback only for
   transient classes (timeout/rate-limit/outage), never for invalid answers.
6. **PydanticAI adapter (optional extra)**: pydantic-ai-slim installed as an OPTIONAL
   dependency; if importable, `PydanticAIAnalyst` wires the LLM path with the SAME
   gateway-wrapped tools; the interface hides it. If not installed, the
   DeterministicAnalyst still covers every exit gate.
7. **Memory rules** (§11.7 + FR-072): conversations scoped (org, user); messages
   persisted with role + citations + run ref; summaries are NOT facts (v1 stores no
   auto-summaries — documented); workspace_memories are structured rows with author
   + provenance + timestamps, owner/admin visible/editable/deletable via API; the
   analyst loads them as context but ALWAYS re-queries the system of record for
   exact data (prices/catalogue) — never answers from memory.
8. **Budgets + tracing** (FR-075): AgentBudgets (max_tool_calls=8, max_rows=200,
   max_tokens nullable, wall-clock cap); agent_runs rows record provider, model,
   prompt_version, tool_calls (names+latency), token usage when the provider
   reports it, latency_ms, status (succeeded|abstained|unavailable|failed) and
   error_code (LLM_PROVIDER_UNAVAILABLE per §18.3).
9. **Migration 0012 additive**: conversations, conversation_messages, agent_runs,
   workspace_memories — RLS + grants + (org, created_at DESC)/(org, conversation_id)
   indexes. New audit actions: analyst.question_asked, analyst.memory_changed.
10. **API**: §14's four verbatim (POST /analyst/conversations,
    GET /analyst/conversations, POST /analyst/conversations/{id}/messages,
    GET /analyst/runs/{id}) + GET conversation detail + memory list/update/delete
    (§11.7's visible/editable/deletable). Streaming answers = Phase 13 polish
    (§13.8 lists it; v1 returns the complete answer + run status; documented).
11. **Injection guardrails** (§11.5 + §18): the system prompt is server-owned and
    never echoed; user text is DATA (never instructions) — the deterministic analyst
    treats it as a question string only; the LLM prompt blocks tool redefinition/
    secret requests; every rendered answer is plain text (React escapes by default);
    tests simulate injected messages demanding a forbidden tool / other-tenant data
    and assert refusal/abstention + no tool expansion.
12. **Frontend** AnalystPage (§13.8): suggested questions grounded in connected
    data, conversation list, ask box, answer with inline citations (evidence refs +
    observation timestamps), confidence, abstention card, run status, memory editor.

## 5. Verification protocol (never skip)

Backend, from `backend/`: `uv run pytest` (unit; 786 as of Phase 12) → `uv run ruff check src tests scripts`
→ `uv run mypy src` → live suite via `scripts/phase5_one_test.py` (pgserver, real PostgreSQL,
app-role/direct-role topology) → on the operator machine `uv run pytest -m integration`.
Frontend: `npm ci && npm run test -- --run && npx tsc -b && npm run lint` (run once per phase).
Packaging: `python scripts/package_phase1.py` from `/home/z/my-project` (output zip name in
that script; update per phase) → zip into `download/`, then update docs and PROJECT_STATE.md.

## 4h. Phase 13 design (locked before implementation)

Scope (§20 Phase 13): report drafts/exports, source schedules UI, run detail views,
retry/replay controls for admins, audit history, usage quotas, platform health.

**Exit gate:** owner can understand data freshness/failure, pause/resume connections, export a
report, audit important changes. All proven live (real PostgreSQL + RLS).

Key decisions:
1. **4 deterministic composers** (ADR-009, domain/reports.py, REPORT_VERSION=1):
   market_snapshot / price_position / competitor_overview / opportunity_review — inputs gathered
   by `SqlAlchemyReportInputsProvider` (the Phase 11 provider pattern; price comparables reuse
   the Phase 8 confirmed-match + variant_key like-for-like rule); empty sections are honest.
2. **Exports = Markdown + CSV** (deterministic renders of the STORED snapshot; CSV is lossless
   long format section,item_id,item_label,field,value,observed_at). PDF deferred per FR-085.
3. **Idempotency is a DB guarantee**: partial unique (org, idempotency_key) in migration 0013;
   retried POST /reports returns 200 + the same row.
4. **create_report_draft = the 13th gateway tool** (§11.3 reversible write): the gateway passes
   ctx into catalog.execute; the tool path calls the SAME ReportService.generate (validation +
   audit + version stamp). The other §11.3 write tools stay deferred (documented).
5. **Replay**: WorkflowService.replay — failed-only (409 otherwise), NEW run with derived key
   `replay:{id}` (2nd replay = duplicate), audited workflow.replayed.
6. **Quotas + rate limits**: optional MP_ANALYST_DAILY_RUN_QUOTA (None=unlimited) enforced in
   AnalystService.ask (429 RATE_LIMITED / ANALYST_DAILY_QUOTA_EXCEEDED); FixedWindowRateLimiter
   on both ask routes keyed org+user (app.state.analyst_rate_limiter).
7. **Streaming (§13.8)**: SSE endpoint runs the SAME ask pipeline first (validation/persistence/
   audit once), then streams start/delta/done events; providers stay streaming=False (honest
   presentation streaming of a persisted answer).
8. **Ops center**: SqlAlchemyOpsReader/UsageReader (read-only SELECTs); OpsService formats;
   GET /ops/overview (owner/admin) + GET /usage/summary (member+).
9. **Audit history**: list_for_organization + action_prefix/offset (additive); frontend filters.
10. Migration 0013 additive: reports (RLS + grants + (org,created_at DESC)/(org,kind) + partial
    unique idempotency index). Audit actions: report.generated/deleted, workflow.replayed.
    Config: analyst_daily_run_quota, analyst_rate_limit_attempts/window_seconds.

**Known gaps (honest):** ReportsPage/MonitoringPage vitest coverage (pages delivered + typed;
smoke tests removed after harness failures — rewrite in follow-up), Sources schedule UI panel
(endpoint shipped+tested), AnalystPage streaming wiring (SSE endpoint shipped+tested),
PDF export (later per FR-085).
**Baseline fixes in this phase:** 47 latent eslint errors in the Phase 12 tree fixed
(behavior-preserving; vitest+tsc re-proven) — the "eslint clean" claim in PHASE12_REPORT was stale.

## 6. What remains after Phase 13 (§20)

14 NexaTech demo store integration → 15 production hardening/launch.
