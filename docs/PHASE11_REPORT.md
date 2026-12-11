# Phase 11 Report — Opportunity engine

**Status: implemented and PROVEN on real infrastructure (embedded real PostgreSQL with
the production role topology + RLS, over REAL Phase 3/10 data).**

> **v1 scope:** migration `0011`, the pure deterministic scoring engine (six §10.5
> factors, versioned, reproducible), the separate confidence calculation, the
> owner-tunable weights + business-fit settings, explicit supporting/contradicting
> evidence links, the review lifecycle that outranks the engine, eight API endpoints
> (the §14 contract + the FR-061 configuration surface), and the §13.7 Product
> Opportunities page.

## What was built (blueprint §20 Phase 11 build list, nothing more)

1. **`domain/opportunities.py`** — the PURE engine (ADR-009/FR-060): the six §10.5
   factors with visible normalization rules, the weighted score with missing-weight
   exclusion (a missing factor neither punishes nor fakes the score), the SEPARATE
   confidence formula (coverage + corroboration + sample + freshness, all derived
   from factor availability — no double counting), `SCORE_VERSION = 1`, the
   narrative builders (why / assumptions / limitations / validate-next), the weight
   validation, and the reproducibility check the refresh asserts before writing.
2. **Migration 0011** — `opportunities` (UNIQUE org+category so refresh upserts),
   `opportunity_evidence` (explicit supporting/contradicting links with JSONB refs
   to the REAL underlying rows), `opportunity_settings` (weights + fit per org).
   RLS + grants + §7.5 indexes. No existing table changed.
3. **`OpportunityService`** — deterministic refresh (gather → score → assert
   reproducibility → upsert preserving review state → replace evidence → audit),
   the owner's review PATCH (audited, vocabulary-enforced), validated settings
   (FR-061), and the split evidence read.
4. **The provider seam** — `SqlAlchemyOpportunityInputsProvider` composes the REAL
   Phase 3/10 data: product counts per category, recent feedback themes (negative
   AND mixed count as unmet-need per §10.3's disagreement rule; positive themes are
   the contrary evidence), recent trend signals matched by slug-or-word overlap, and
   the newest-evidence timestamp that drives freshness.
5. **API (8 endpoints)** — the §14 four verbatim (`GET /opportunities`,
   `GET /opportunities/{id}`, `POST /opportunities/refresh`,
   `PATCH /opportunities/{id}/status`) plus `GET/PATCH /opportunities/settings`
   (FR-061's configurability), `GET /opportunities/factors` (the six visible
   defaults), `GET /opportunities/limitations`, and `GET /opportunities/{id}/evidence`.
   Owner-only writes; members read.
6. **Frontend** — OpportunitiesPage: score and confidence as separate figures, the
   factor table with weights and missing reasons on display, supporting vs
   contradicting evidence sections, expandable assumptions/limitations, the review
   select with owner notes, the weights/fit settings editor, and the honest refresh
   notice. Nav entry added.

## Bugs the verification caught (all fixed before ship)

1. **Confidence double-counted evidence** whose factor was missing (corroboration
   and sample were computed from raw inputs, not factor availability) — the domain
   tests caught it; the components now derive from AVAILABLE factors, matching
   §10.5's no-double-count rule on the confidence side too.
2. **The mixed-stance theme was dropped** by the provider's negative/positive split —
   the LIVE test caught it: a review with both "terrible" and "great" yields a mixed
   theme, and §10.3 says mixed signals disagreement (an unmet-need signal, not a
   satisfied customer). Mixed now counts toward unmet-need; only purely positive
   themes are contrary evidence.
3. **The API test refreshed before configuring fit categories** and got zero
   candidates — correct behavior (no fit → no candidates), wrong test. The helper
   now configures settings first.
4. **A latent Phase 10 gap surfaced** when `node_modules` was rebuilt cold:
   `TrendsPage.test.tsx` used `ApiError` without a value import (vitest's runtime
   resolved it, tsc didn't). Fixed at the source; both gates now agree.
5. **The `list`-method shadowing** (repos/ports/service annotations) and the usual
   `dict` parameterization — mypy's 15 findings all mechanical, all fixed; mypy is
   160 files, zero issues.

## Verification (all green, zero errors)

- `ruff check src tests` clean · `ruff format` clean · `mypy src` — **160 files, no
  issues**.
- Unit: **675 passed** (Phase 11 added 43: domain policy 22, service 13, API 8).
- Integration (real PostgreSQL, migration chain to 0011): **33 passed, 1 skipped** —
  the skip is the Redis probe; green on the operator's Upstash. Phase 11's live file
  proves the exit gate END TO END over real data: with no themes/trends yet all four
  data-backed factors are honestly missing and confidence < 1; after ingesting REAL
  feedback items + themes and a REAL trend signal, the feedback and trend factors
  become available and confidence RISES; the score recomputes from the stored
  breakdown; review state survives refresh; a rejected candidate is never
  resurrected; no profit/revenue claim appears in any stored text; RLS denies a
  foreign organization.
- Doctor: **all 10 checks OK** at migration head `0011` ("database is at 0011 (head)").
- Frontend: **64 passed** (14 files), `tsc` clean, `eslint` clean.

## Honest limits (reported, not hidden)

- **Two factors are missing by design**: maturity/availability and price-position
  need availability evidence and margin/cost data that no configured source provides.
  They are displayed as missing with reasons, lower confidence, and are listed in
  every candidate's assumptions — the structural enforcement of §10.5's "if
  cost/margin/stock data is absent, do not invent profitability".
- **The trend→category match is a documented v1 heuristic** (slug or word overlap in
  the topic). A real connector would carry an explicit category association.
- **No scheduled refresh**: §14's contract makes refresh an owner-triggered POST; a
  scheduled cadence belongs to a later ops phase (§20's Phase 13 polish).
- **Competitor-coverage gap** is folded into `local_gap` in v1 (own product count);
  the richer competitor-coverage factor arrives naturally when the engine consumes
  Phase 7's coverage table in a later iteration of the same factor.
