# Phase 7 Report — Competitor records, category coverage, discovery, and approval

**Status: implemented and PROVEN on real infrastructure (embedded real PostgreSQL with
the production role topology + a real local HTTP server for the wire).**

> **v1 scope:** migration `0007`, the competitor lifecycle (manual add → verify →
> approve → monitored, with pause/reject/remove), per-category coverage facts, the
> pluggable discovery provider port with an honest unconfigured default, bounded
> candidate verification through the Phase 6 connector, the monitored-source link, and
> the Competitors page in the frontend.

## What was built (blueprint §20 Phase 7 build list, nothing more)

1. **Domain (`domain/competitors.py`)** — the §4.2 ladder as a closed vocabulary
   (`candidate → verified → approved → monitored`, exits `paused`/`rejected`), the
   classification labels (owner-assigned, never a discovery output), coverage/discovery
   vocabularies, stable error codes (18.1), and pure validators: name/market/notes
   bounds and URL canonicalization EXACTLY matching Phase 6 (http/https only) plus
   trailing-slash stripping so `one business, one record` is dedupe-stable.
2. **Migration 0007** — `competitors` (identity + lifecycle + classification + origin +
   verification snapshot + §8.6 discovery provenance), `competitor_category_coverage`
   (unique per org+competitor+category), `discovery_requests` (the §8.6 workflow states
   + honest error fields), `sources.competitor_id` (ON DELETE SET NULL), the partial
   unique dedupe index, RLS on all three tables, least-privilege grants. Additive only.
3. **Ports (`application/ports/competitors.py`)** — repository protocols with
   narrow write methods, the read shapes (`CompetitorSnapshot` with provenance fields,
   `CoverageRow`, `DiscoveryRequestSnapshot`, `CandidateProposal`), and the
   `SearchProvider` port + `UnconfiguredSearchProvider` (§8.6: search is optional;
   its absence answers with `DISCOVERY_PROVIDER_UNCONFIGURED` instead of pretending).
4. **Services** — `CompetitorService`: manual add (starts `verified` with the owner's
   assertion as evidence), verify (bounded inspection via the SAME Phase 6 connector —
   no source row, report or honest failure recorded), approve (candidates must be
   verified; a forbidden-destination verification blocks approval for ANY origin;
   `start_monitoring` creates the source via the new `intake.register_monitored` —
   approved because the owner's approval IS the gate, `is_customer_owned=False`, the
   verification report carried over as the capability report), reject (pauses the
   source), pause/resume (the pair moves together), remove (deletes the record, source
   survives unlinked + paused), coverage upsert per configured category, schedule edit
   (via the new `intake.update_cadence`), list/profile reads. `DiscoveryService`:
   guided/question validation, provider search (bounded to 5 proposals), dedupe against
   existing records (a REJECTED URL never re-enters), per-candidate verification with
   honest failures, `owner_review` terminal state — candidates never auto-monitored.
5. **API** — 11 endpoints under `/api/v1/competitors` + `/api/v1/discovery/requests`
   (owner/admin write guards; stable codes in `diagnostic`; transient verification
   failures are 503s that change nothing). Router aggregation + deps wiring follow the
   established pattern (per-request connector under inspection budgets).
6. **Frontend** — Competitors page (blueprint 13.3): approval queue with
   verify/approve(+monitor)/reject, the discovery question form (provider honesty is
   displayed), manual add, the all-competitors list with lifecycle labels, and the
   profile (coverage facts, verification, monitored source health) with
   pause/resume/remove. `competitorsApi` + `discoveryApi` in the API client; route +
   nav entry; 6 vitest tests over a stateful mock.
7. **Worker: zero changes** — monitoring rides the Phase 6 `web_collect` machinery,
   dispatcher sweep, health, and 9.4 backoff untouched.

## Bugs the verification caught (all fixed before ship)

1. **Snapshot provenance gap**: the port's `CompetitorSnapshot` lacked the §8.6
   candidate fields the ORM/repos carried — caught by the service tests, fixed in the
   port + SQL mapping.
2. **Duplicate-URL leak**: `nexa.example.com/` vs `nexa.example.com` deduped as
   different businesses — fixed by canonicalizing trailing slashes away in the domain
   normalizer (the live test now proves the service AND the unique index refuse it).
3. **Approval-gate hole**: a MANUAL record that FAILED verification could be approved
   (the gate only ran for discovery candidates) — fixed: a blocking verification error
   (forbidden destination) blocks approval for any origin.
4. **Domain errors unmapped**: raw `CompetitorError`s from the validators would have
   been 500s — the service now maps them to the envelope with their stable codes.
5. **Migration table order**: `competitors` took its FK before `discovery_requests`
   existed — caught by the live run; the creation order is fixed (requests first).
6. **Frontend mock drift**: the stateful test mock dereferenced `params.lifecycle`
   without the default-args guard the real client has — fixed; all assertions are
   duplicate-robust (rows render in both the queue and the all-list).

## Verification (all green, zero errors)

- `uv run ruff check src tests scripts` — clean; `ruff format --check` — clean;
  `uv run mypy src` — 132 files, no issues.
- Unit: **488 passed** (Phase 7 added 60: competitor service 30, discovery 15, API 15).
- Integration (real PostgreSQL, app-role/direct-role topology): **27 passed, 1
  skipped** — the skip is the Redis probe without `MP_REDIS_URL` in the sandbox; it
  passes on the operator's real Upstash. Phase 7's live file proves the full vertical:
  manual add, discovery → verified candidate (REAL inspection of a real local HTTP
  server) with NO source row, approval → monitored source carrying the verification
  report and the category binding, RLS denial for a second organization, two coverage
  rows on ONE record, and duplicate refusal at the database.
- Doctor: **all 10 checks OK** at migration head `0007` ("database is at 0007 (head)").
- Frontend: **45 passed** (9 files), `tsc` clean, `eslint` clean.

## Honest limits (reported, not hidden)

- **Recurring scheduled discovery** (FR-031's opt-in schedule) is not built: the exit
  gate needs manual + discovery + approval; the recurring scheduler rides the ops
  phase with the existing due-sweep pattern.
- **No real search provider adapter**: the port ships with the honest unconfigured
  default; a concrete provider (and its config) is a later, port-shaped addition.
- **Verification = static HTML** (the Phase 6 extractor): JS-rendered sites verify as
  `not_verified` capabilities honestly; the candidate can still be approved/rejected
  by the owner with that evidence in view.
- **Monitored category is one per source** (the record-validation binding from Phase
  6); additional categories are coverage facts, not parallel collection runs.
