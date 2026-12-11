# Phase 10 Report — Global trends and customer voice

**Status: implemented and PROVEN on real infrastructure (embedded real PostgreSQL with
the production role topology + RLS).**

> **v1 scope:** migration `0010`, the two normalized evidence contracts (trends,
> feedback), privacy filtering before storage, the deterministic lexicon theme
> extractor v1 with mandatory evidence links, idempotent ingestion by natural keys,
> eight API endpoints (the §14 GET contracts + the owner-only adapter seam), and the
> two separate dashboards (§13.6) with the not-sales labelling.

## What was built (blueprint §20 Phase 10 build list, nothing more)

1. **`domain/trends.py`** — the trend contract (§10.4/FR-050): required methodology
   and limitations, the closed measure/unit vocabulary (`relative_0_100` — the
   anti-masquerade field), deterministic dedupe keys, and the honest small-sample
   rule (only from the source's OWN sample metadata — never invented).
2. **`domain/feedback.py`** — the feedback contract (§10.3/FR-051/052): payload
   validation (permission basis, source, date, association required), the sanitizer
   (emails/phones/URLs stripped BEFORE storage), and the deterministic lexicon theme
   extractor v1 (stance from item text, majority with mixed-tie resolution,
   sqrt(n/25) confidence, mandatory evidence links, small-sample labelling, the
   limitations text that travels with every theme).
3. **Migration 0010** — `trend_signals` (unique per org+topic+geography+period+source),
   `feedback_items` (unique per org+source+external ref), `feedback_themes` (unique
   per org+scope_key+theme+stance so deterministic regeneration replaces, never
   duplicates). RLS + grants + the §7.5 `(org, created_at DESC)` indexes. No existing
   table changed.
4. **`TrendsService` / `FeedbackService`** — validated idempotent ingestion with
   honest outcome counts (created/duplicates/rejected), audit-recorded ingestion
   decisions, scope-atomic theme regeneration, and the §14 privacy controls on reads
   (text returned only where reuse is permitted; provenance always visible).
5. **API (8 endpoints)** — `GET /trends` (+filters), `GET /trends/{id}`,
   `GET /trends/label` (the stable §13.6 banner string), `POST /trends/ingest`,
   `GET /feedback/themes`, `GET /feedback/items`, `POST /feedback/ingest`,
   `POST /feedback/themes/regenerate`. Owner/admin guards on every write; members
   read freely. The POST endpoints are the v1 adapter seam — their payloads ARE the
   normalized contracts (ADR-011), so a real external connector plugs in later
   without touching this layer.
6. **Frontend** — TrendsPage (the not-sales banner, per-row source/geography/period/
   unit, an SVG interest line labelled "not sales", small-sample badges, methodology
   and limitations on expand, the manual ingest panel) and CustomerVoicePage
   (**Themes (derived)** and **Evidence (observed)** as visibly separate sections,
   restrained stance colors, small-sample badges, limitations on every card, the
   re-derive and add-item panels). Routes + nav entries #5/#6 per §13.1.

## Bugs the verification caught (all fixed before ship)

1. **The extractor's stance was computed over the matched KEYWORDS** — which are
   never sentiment words — so every theme came out neutral. Caught by the domain
   smoke test in the same step that built the extractor. Fixed: stance comes from
   the sentiment words in each item's TEXT, majority across the theme's items, ties
   resolve to mixed.
2. **A missing `Decimal` import in `domain/feedback.py`** — the annotations only
   worked under `from __future__ import annotations`; ruff's F821 caught what the
   runtime hid. Import added, inner alias removed.
3. **The `/trends/{signal_id}` route shadowed `/trends/label`** (declaration order):
   the literal route is now declared first; the API test caught it.
4. **`external_ref` was missing from the feedback item wire shape** — the privacy
   test needed item identity on the wire; added to the service dict and response.
5. **The import block in the trends service was corrupted** by an earlier scripted
   edit (an empty `from ... import (\n)`), and the Phase 9 worker's module logger sat
   between import groups (E402). Both repaired; ruff/mypy now fully green.
6. **mypy's `list`-shadowing collisions** (the method named `list` vs `list[...]`
   annotations inside the repos/ports) — annotations switched to `Sequence[...]`, the
   same pattern Phase 9 used.

## Verification (all green, zero errors)

- `ruff check src tests` clean · `ruff format` clean · `mypy src` — **154 files, no
  issues**.
- Unit: **632 passed** (Phase 10 added 44: policy 22, service 12, API 10).
- Integration (real PostgreSQL, migration chain to 0010): **32 passed, 1 skipped** —
  the skip is the Redis probe; green on the operator's Upstash. Phase 10's live file
  proves the exit gate: ingestion rejects metadata-less payloads and counts them,
  re-ingestion reports duplicates (never a second row), every trend row carries
  source/geography/unit/methodology/limitations, the small sample is labelled from
  real metadata, themes are derived with evidence links and versioned method,
  regeneration is deterministic and non-duplicating, stored text is sanitized, and
  RLS denies a foreign organization.
- Doctor: **all 10 checks OK** at migration head `0010` ("database is at 0010 (head)").
- Frontend: **59 passed** (13 files), `tsc` clean, `eslint` clean.

## Honest limits (reported, not hidden)

- **No external trend/feedback connector ships configured** (same honesty as
  ADR-012's email): the ingestion endpoints + normalized payloads are the seam; a
  real Google Trends client or review-source connector plugs in without schema or
  service changes. Until then, the owner feeds signals manually through the UI/API.
- **Theme extraction is lexicon v1** — deterministic and auditable, but shallow:
  sentiment is item-level (a "great screen" colors a battery theme positively), and
  only the eight seeded themes exist. The limitations text says exactly this on
  every theme, and `extractor_version` makes upgrades traceable.
- **Trend alerts are not in this phase**: §20's Phase 10 build list has no alerts, so
  Phase 9's vocabulary is untouched; §12.2's trend/feedback alert kinds arrive when
  their thresholds become owner-tunable needs (with the opportunity engine).
- **Geography is free-text at the seam** (validated non-empty, uppercased in keys) —
  ISO-3166 enforcement arrives with a real connector contract.
