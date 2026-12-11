# Phase 9 Report — Alerts and the notification center

**Status: implemented and PROVEN on real infrastructure (embedded real PostgreSQL with
the production role topology + RLS).**

> **v1 scope:** migration `0009`, the deterministic dedupe-key policy (§12/§7.5), four
> producer-backed alert kinds, the evaluate→dedupe→cool-down→persist pipeline, the
> preference-gated email path with an honest unconfigured adapter (ADR-012), the
> `email.deliver` worker step with FR-084 attempt records, the collection-failure hook
> that fires health alerts only, ten API endpoints, and the Notifications page.

## What was built (blueprint §20 Phase 9 build list, nothing more)

1. **`domain/alerts.py`** — the pure policy: deterministic dedupe-key builders (the
   idempotency heart), the restrained severity ladder, the price threshold rule, the
   cool-down window, midnight-spanning quiet hours, and the email gate. The kind list
   contains ONLY kinds whose producers exist now — trend/feedback/opportunity kinds
   arrive with phases 10/11.
2. **Migration 0009** — `alerts` (unique per org+dedupe key; the §12.3 evidence blob;
   read/ack/resolve timestamps on the row), `alert_rules` (FR-082 tuning, one per
   org+type), `alert_deliveries` (FR-084: one row per alert+channel, attempts recorded),
   `notification_preferences` (per user). RLS + grants + the §7.5 `(org, created_at
   DESC)` index. No existing table changed; no new audit actions (the row IS the record
   — documented).
3. **`AlertService`** — the §12.1 pipeline: evaluators for price changes (reusing the
   Phase 8 projection, COMPETITOR side only — the customer's own price moves are their
   actions, not market news), source failures, new listings, and pending matches;
   deterministic dedupe (re-evaluation is a no-op), per-(rule, entity) cool-down, the
   20-alert digest cap, preference gating, and the read/acknowledge/resolve transitions
   (resolve is terminal, owner-only).
4. **`DeliveryService`** — the §12.5 send path: one delivery row per (alert, channel);
   every attempt recorded (sent/failed/skipped + provider reference or error); the
   unconfigured adapter records an honest SKIP — queued is never reported as delivered.
5. **Worker** — the `email.deliver` run kind (one step; drains pending or delivers one
   row) and the collection-failure hook: a failed collection fires exactly ONE health
   alert per run (best-effort, logged, the original error re-raises for Phase 5
   retries). No other worker change.
6. **API (10 endpoints)** — the notification center (list, unread badge, read/ack/resolve),
   rules (list, patch with validated vocabulary), preferences (get, put with quiet-hours
   parsing), manual evaluation, and the drain. Owner/admin guards on tuning, resolve,
   evaluation, and delivery; members can read and acknowledge.
7. **Frontend** — the Notifications page: inbox with unread badge and status filter,
   restrained severity colors, expandable evidence (before/after, source, why-fired,
   error codes) with the suggestion LABELLED as a suggestion, rules panel (threshold +
   enable/disable), preferences panel (email toggle, minimum severity, per-kind mutes).
   Route + nav; 3 stateful-mock tests.

## Bugs the verification caught (all fixed before ship)

1. **Dead delivery-service builder**: the executor-env builder returned a malformed
   block (a `}` where a `)` belonged) — caught by the import-time syntax check.
2. **Dedupe inserts could poison the caller's transaction**: the IntegrityError path
   initially rolled back the WHOLE transaction; fixed with SAVEPOINT (`begin_nested`)
   so a duplicate is a clean False, never a poisoned session.
3. **The recipient read assumed tenant-scoped users**: users are GLOBAL (no
   organization_id — memberships scope them); the reader was corrected and documented,
   and `deliver_one` now handles a user-less worker context honestly (a SKIP record).
4. **`resolve` was unguarded**: the API test proved a viewer could resolve; resolve is
   now an owner/admin action (read/acknowledge stay member-open).
5. **The digest logic was half-baked** (overflow counted against the wrong branch):
   reworked into a clean post-loop digest with a deterministic key.
6. **A method-name collision** (`list` shadowing the builtin inside the rule
   repository's annotations) — caught by mypy; the annotation switched to `Sequence`.
7. **The health-alert hook could mask the collection error**: it is best-effort with a
   debug log and always re-raises the original error (S110 satisfied with the worker
   logger idiom).

## Verification (all green, zero errors)

- `ruff check src tests` clean · `ruff format` clean · `mypy src` — **147 files, no
  issues**.
- Unit: **588 passed** (Phase 9 added 44: policy 19, service 18, API 7).
- Integration (real PostgreSQL, migration chain to 0009): **31 passed, 1 skipped** —
  the skip is the Redis probe; green on the operator's Upstash. Phase 9's live file
  proves the exit gate: one source failure → exactly one alert, the same run id
  re-emitted → no duplicate, read→ack→resolve with row timestamps, the preference-gated
  email row created only when allowed, the unconfigured provider recorded as SKIPPED
  (queued != sent), a second drain sees nothing pending and attempts never multiply,
  and RLS denies a foreign organization.
- Doctor: **all 10 checks OK** at migration head `0009` ("database is at 0009 (head)").
- Frontend: **51 passed** (11 files), `tsc` clean, `eslint` clean.

## Honest limits (reported, not hidden)

- **No email provider ships configured** (ADR-012 by design): SMTP/transactional
  adapters plug into the `EmailSender` port; until one is configured, every email
  attempt is recorded as SKIPPED with the stable code — the in-app center is complete
  without it.
- **Quiet hours hold deliveries rather than schedule them**: a delivery gated by quiet
  hours simply never queues (it fires when an alert arrives outside the window); a
  deferred-delivery queue is a later refinement.
- **Digest applies to price evaluations only**; other kinds are naturally low-volume
  (health is per run, listings/review are per entity with deterministic keys).
- **The worker drains deliveries only when a run fires**; a scheduled sweep of pending
  deliveries rides the Phase 5 dispatcher cadence settings later if needed.
