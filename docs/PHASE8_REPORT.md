# Phase 8 Report — Product matching and price intelligence

**Status: implemented and PROVEN on real infrastructure (embedded real PostgreSQL with
the production role topology + RLS).**

> **v1 scope:** migration `0008`, the layered deterministic match engine (§10.1), the
> match review queue with human decisions, currency/variant-safe price intelligence
> (§10.2), the change-detection projection (§9.3), eight API endpoints, the worker's
> post-collection matching hook, and the Price Intelligence page (§13.4).

## What was built (blueprint §20 Phase 8 build list, nothing more)

1. **`domain/matching.py`** — the layered engine: identifier exactness (L1), brand +
   normalized model (L2), model-token/attribute/title scoring (L3/L4 with title as
   supporting evidence only), variant-comparability guard (a conflict caps any match at
   `ambiguous`), brand/category hard stops, fixed reproducible thresholds
   (probable ≥ 0.80, review band ≥ 0.55). Deterministic: same inputs, same verdict.
2. **`domain/price_intelligence.py`** — the currency-safe math: `(currency, variant_key)`
   bucketing that refuses to combine incomparable values, min/median/max with sample
   counts and freshness, per-side change detection (customer vs competitor series are
   different sellers' facts — never one merged sequence), equal-value idempotence
   (FR-046), the honest percent guard at zero, and movement over the owner's own series.
3. **Migration 0008** — `product_matches` (§7.4) with the ONE-CONFIRMED-MATCH-PER-LISTING
   partial unique index, pair uniqueness, RLS and least-privilege grants. The §7.4
   `competitor_product_listings` entity is consciously merged here (identical
   semantics; documented in the migration). Additive only; append-only tables untouched.
4. **Ports** — `MatchRepository` (proposal replacement is explicit: clear pending →
   insert; confirmed rows only ever change via confirm/reject) and
   `MatchCandidateReader` (competitor facts + customer-catalogue candidates).
5. **`MatchService`** — propose for a listing or a source (best exact/probable
   auto-confirms with its method recorded and NO reviewer; alternatives and ambiguous
   results land pending; unmatched reported without a row), the review queue with
   display context, confirm/reject with reviewer attribution and a clear 409 when a
   swap would violate the one-confirmed rule. Matching maps ONLY competitor listings to
   customer products (8.7) — a customer-owned listing is refused 422.
6. **`PriceIntelligenceService`** — comparable sets from CONFIRMED matches only (a
   pending match's prices never leak — live-proven), guarded positions, the history
   endpoint with REQUIRED currency (an API caller cannot even ask for a mixed series),
   and the §13.4 summary that walks the customer catalogue only.
7. **Worker** — one honest hook: after a successful web collection the executor
   proposes matches for that source in its own transaction; a matching failure never
   fails the collection (recorded in the step output, re-runnable via the API). No new
   worker kind; the Phase 6 collection machinery is untouched.
8. **API (8 endpoints)** — propose on demand, queue, confirm/reject, match lists, the
   comparable set, history+changes, and the summary. Owner/admin writes; the reviewer
   is the authenticated user with an explicit 401 guard; stable codes in `diagnostic`.
9. **Frontend** — Price Intelligence page: the comparison table (your price, competitor
   range, difference vs median, sample count, freshness, match confidence), the review
   queue with confirm/reject, an inline-SVG history chart (one currency + one variant,
   your line vs the competitors'), and the changes table with before/after/confidence.
   `matchingApi` + `priceApi` in the client; route + nav; 3 stateful-mock tests.

## Bugs the verification caught (all fixed before ship)

1. **Candidate pairing bug**: the service zipped ranked RESULTS with unranked
   candidates — a best-scored verdict could be persisted against the wrong product.
   Caught by service-test design; fixed by sorting the (verdict, candidate) pairs.
2. **Merged change series**: `history()` fed customer and competitor prices into ONE
   change projection — different sellers' facts became fake "changes". Fixed: changes
   are per side; movement is the owner's own series.
3. **Summary leaked competitor products**: the §13.4 table walked ALL products —
   competitor auto-products appeared as rows. Fixed: the summary walks the customer
   catalogue via the candidate reader.
4. **Variant facts ignored numeric attributes**: the Phase 3 parsers are string-only
   (`"512 GB"`), so numeric `storage_gb: 512` silently produced no variant facts and
   the conflict guard never fired — caught by my own smoke test BEFORE any committed
   test. Fixed with key-unit semantics in the domain (numbers are facts; strings parse).
5. **Re-propose lost the confirmed outcome**: a human-confirmed pair whose engine
   verdict later read ambiguous wasn't reported as confirmed. Fixed: the DB state
   decides — human decisions are never overwritten.
6. **Frontend mock drift**: number-in-template literals and stale Phase 7 assertions
   resurfaced after the sandbox recycle; fixed and re-gated.

## Verification (all green, zero errors)

- `uv run ruff check src tests scripts` clean · `ruff format` clean · `uv run mypy src`
  — **141 files, no issues**.
- Unit: **544 passed** (Phase 8 added 56: engine 14, price domain 12, match service 13,
  price service 10, API 7).
- Integration (real PostgreSQL, migration chain to 0008): **29 passed, 1 skipped** —
  the skip is the Redis probe without `MP_REDIS_URL` in the sandbox; green on the
  operator's Upstash. Phase 8's live file proves the exit gate: identity match
  auto-confirms (method reproducible), ambiguous candidate enters review and the
  confirm records the reviewer, the one-confirmed-match index holds, changes are
  calculated and historized over append-only rows, RLS denies a foreign organization,
  and USD/ETB prices sit in SEPARATE buckets with an honest position.
- Doctor: **all 10 checks OK** at migration head `0008` ("database is at 0008 (head)").
- Frontend: **48 passed** (10 files), `tsc` clean, `eslint` clean.

## Honest limits (reported, not hidden)

- **Variant facts are parser-backed, not exhaustive**: capacity/display/color drive the
  variant key; further variant axes (color families, bundles) come with the category
  schema work — a bundle-vs-base normalization UI is a later addition.
- **Price basis is `unknown`** (7.7): tax/shipping flags ride the source capability
  work later; within one source the basis is consistent, across sources it is honestly
  unknown — the bucket guards still hold.
- **The discovery/matching loop is deterministic rules only**: no LLM candidate
  suggestion exists by design (10.1 forbids LLM-authoritative matching); a future
  suggester may only PROPOSE, never decide.
- **Title evidence is token-overlap**: a synonym-aware model-alias table is a later,
  data-driven addition behind the same engine interface.
