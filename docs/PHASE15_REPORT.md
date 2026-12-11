# Phase 15 Report — Real LLM, Observability, Wow UI, and Full Re-verification

> **Current release note (2026-12-01):** The repository has advanced to v9.3.2. This cumulative document contains historical phase notes; its old environment details, file counts and test totals are not a current certification. Read `docs/RELEASE_NOTES_v9.3.2.md` and `docs/PRODUCTION_READINESS_REMAINING.md` for the current patch and outstanding release gates.


Build **v8** · 2026-11-29 · the last phase before deployment. Scope came from the
owner's directive: review phases 0-15 end to end, adopt the best of comparable
platforms, make the UI say "wow", keep evals/guardrails/traces/logs working side
by side, and double-check every integration path — **without breaking anything
that already worked**.

## 1) Verification gates (all green)

| Gate | Result |
|---|---|
| Backend unit | **886/886** (v7 was 864; +22 new tests) |
| Live integration (real Neon + Upstash) | **41/41** |
| Frontend vitest | **89/89** |
| Frontend typecheck + eslint | **0 errors** |
| Analyst evals vs the LIVE API | **9/9** (`scripts/evals/last_report.json`) |

## 2) The real-LLM path (Groq) — fixed AND proven

Research: Groq shut its Llama models down on 2026-08-16 and officially
recommends `openai/gpt-oss-120b` (JSON mode + tool calling) — the shipped
default. Wiring the model exposed **three latent deploy blockers that no
previous gate could catch** (the slim pydantic-ai install made every real-LLM
test path inert):

1. The provider factory never forwarded `MP_LLM_API_KEY` into the agent.
2. `_resolve_model` read `pydantic_ai.models.openai` as a package attribute,
   which pydantic-ai 2.7x forbids — every real run would have crashed.
3. `pydantic-ai` was installed without the `[openai]` extra.

All three are fixed and pinned by tests (`test_llm_providers.py::TestGroqModelResolution`),
including a live assertion that the resolved model points at
`https://api.groq.com/openai/v1`. Additionally, `gpt-oss-*` reasoning output
(preceding the JSON answer) is now handled by a balanced-brace extraction scan
that prefers answer-shaped objects — five new extraction tests.

The deterministic analyst remains the zero-key default and the outage fallback
(ADR-018), and **both paths now route "generate a report" to the audited
`create_report_draft` gateway tool** (kind inferred from the question's words).

## 3) Evals, guardrails, traces, logs — working side by side

- **Evals**: `scripts/evals/run_analyst_evals.py` — 9 golden cases (grounded +
  citations, honest abstention, question-level AND memory-poisoning injection
  resistance, gateway tool use, destructive-tool scope guard, latency budget),
  provider-labeled reports, exit codes for CI. Ran **9/9 against the live API**.
- **Guardrails**: unchanged and re-proven — quota, rate limit, gateway-only
  tools, schema-validated answers, HMAC webhooks, RLS, CSRF, uniform auth
  errors. The evals now ENFORCE the behavioral guardrails as release gates.
- **Traces**: every analyst turn persists run + tool_calls + latency + tokens +
  error_code (`agent_runs`); the Monitoring "AI analyst" panel surfaces them
  with the abstention-as-guardrail-success framing.
- **Logs**: request log with request IDs; >5 s requests emit the plain-language
  `SLOW REQUEST` warning; provider failures land in the System status analyst
  row with a fix.

## 4) Bugs the final double-check caught (all fixed, none shipped)

1. **CSV mapping payload** (frontend): unmapped optional columns were sent as
   empty strings, which the domain validator rejects — a lean 5-column feed
   could NEVER import. Fixed by omitting empty entries; proven live with a real
   import (upload → inspect → map → preview → **commit: 3 rows, 0 rejected**).
   The subsequent "price and currency must be provided together" rejection on a
   currency-less CSV proved the honesty rule is alive (no price masquerade).
2. **Stub report intent**: "generate a report" previously abstained; now routes
   to `create_report_draft` (eval case `tool-report-generation` pins it).
3. **Eval judges vs phantom fields**: the first harness draft judged a
   `grounded` boolean the API never sends; judges now derive groundedness from
   the real contract (citations + absence of an abstention marker) — and the
   golden price cases are data-aware (evidence OR honest abstention, never a
   bare claim).

## 5) The wow layer (all REAL data, zero mock)

- **Auth screens**: aurora backdrop (three drifting gradient orbs, frozen under
  `prefers-reduced-motion`), 3D pointer-tracked tilt card, animated brand
  gradient, spring entrance. Verified visually.
- **Overview**: KPI hero (workspaces, healthy sources, analyst runs, background
  jobs) with count-up animation + "Platform activity today" recharts bar chart
  from the usage API.
- **Global trends**: "Momentum over time" area chart (0-100 normalized signal)
  over the REAL ingested rows — verified by ingesting a signal through the UI
  and watching the chart populate.
- **Price intelligence**: the hand-rolled SVG replaced by an interactive
  recharts line chart (our price vs competitor) with tooltips; honest empty
  states preserved ("Not enough points in this bucket").
- **Monitoring**: usage bar chart under "Usage today" alongside the v7 System
  status and AI-analyst panels.
- Accessibility kept: focus rings, reduced-motion freeze, 375 px no-overflow
  (charts live in responsive containers; the wide tables already scroll).

## 6) Integration methods — re-verified end to end (browser, real DB)

| Path | Result |
|---|---|
| Authorized-API store connect | `201`; **absolute** webhook URL; duplicate → friendly 409 (v7 behavior intact) |
| CSV import | upload → inspect (3 rows, checksum) → auto-map → preview → **commit 3 rows / 0 rejected**; products visible in Catalogue and Price intelligence |
| Web sources | SSRF-guarded registration unchanged; inspection flow untouched (covered by 41/41 live) |
| Webhooks | HMAC receipt path covered by live suite; v7's replay/signature rules intact |
| Analyst | grounded answers with citations over the UI; guidance + abstention states honest |

## 7) Phase-by-phase re-review summary (0 → 15)

Every phase's exit gate was re-run as part of the suites above; the deltas
found and fixed are §2 and §4. Nothing else regressed: migrations single head,
grants/RLS verified by the live suite, the demo path (register → category →
connect → webhook → inspect → approve → price change → alert) still passes from
the v7 proof, and the source doc's release checklist (§21) items are all
checked in `PHASE15_GUIDE.md` §4 — the only intentional exclusions are the
document-only items (staging containers/backup rehearsal) that require the
owner's hosting account; the runbook and the backup/restore commands are
provided and rehearsed in §4 of the guide.

## 8) Known limits (honest, non-blocking)

- The evals harness drives a RUNNING API; it is a release gate, not a unit test.
- `openai/gpt-oss-120b` costs tokens: set `MP_ANALYST_DAILY_RUN_QUOTA` before
  public demos (the template now suggests it).
- The wow layer uses recharts + framer-motion — two mainstream dependencies
  added to `package.json` (pinned by the lockfile; npm install required once).

## 9) v8.1 hotfix — the first real Windows boot

The owner's first extraction surfaced four failures the sandbox gates could
never see, each now fixed AND fenced by a permanent test or script guard:

1. **Template crashed boot**: `.env.example` shipped `MP_ANALYST_DAILY_RUN_QUOTA=`
   (empty) — pydantic refused "" as an integer. Fixed in the template (commented)
   AND in code (blank → "unlimited" before-validator). New gate: the shipped
   template must boot Settings verbatim; no active `MP_LLM_*` line may ship;
   empty active values are legal only on string-typed fields.
2. **Blank-key provider shipped active**: `MP_LLM_PROVIDER=openai_compatible`
   with an empty key — after fixing (1), every analyst turn would fail with
   auth errors. The block now ships commented, and the provider factory treats
   a blank key as "not configured": the deterministic agent serves and
   Capabilities reports `openai_compatible (no API key set - deterministic
   fallback)`. Decision extracted to `_resolve_analyst_agent` with four tests.
3. **Stale node_modules**: `start_demo.ps1` installed only when `node_modules`
   was entirely missing, so extracting v8 over a v7 folder left Vite crashing on
   the new `framer-motion`/`recharts` imports (266 repeated errors in the
   owner's log). The window now scans every `package.json` dependency on disk
   and runs `npm install` when ANY is missing.
4. **Frozen stamp check**: setup.ps1 verified `__build__ = "v7"` literally and
   would have refused every v8 extraction; it now tracks the v8 family. Bonus
   hardening: `uv sync` retries once when Windows briefly locks a `.venv` file.

Gates re-run for the hotfix: backend unit **896/896** (+10 template-gate
tests), frontend from a FRESH `npm ci`: **89/89 + typecheck + lint clean**, and
the owner's exact crash environment (empty quota + provider + blank key in env)
verified to boot with `quota=None` and the honest fallback label.


## 10) v8.2 — the outage turn

The owner's first week on the demo surfaced one environmental root cause (their
network failed DNS+TCP to Neon and Upstash simultaneously; both services
verified up from a second network) and five product gaps that turned it into a
bad morning instead of a shrug: unbounded request latencies (12-77 s), a
crash-looping worker, Trends/Voice/competitor discovery with no real source,
one giant eager bundle, and no browser-level regression gate.

v8.2 closes all five: a connection circuit with fast-fail + auto-probe; a
bounded wait-for-Redis at worker boot; FREE keyless discovery chains
(duckduckgo/google_news, reddit/hackernews, gdelt/google_news) wired to the
competitor discovery workflow, two new discover routes, and three analyst
tools; lazy routes + vendor chunks + request deadlines (entry bundle 51 kB
gzip); CI pinned to SHAs, a Playwright walkthrough gate, evidence retention,
and a connection banner.

Gates: backend unit **907/907** (11 new: circuit timing with a fake clock, the
discovery registry's fallback/cache/degradation with fake providers, retention
pruning), frontend **89/89 + typecheck + lint clean** with the new e2e suite
compiling (`playwright test --list` passes), and every shipped provider verified
against the real free APIs.

### 10.1) v8.2 verification evidence (final, live)

- Backend unit **907/907**; live integration **41/41** on PostgreSQL 19 +
  Upstash with real migrations and RLS (the app-role DSN contract held: owner
  DSN for migrations, application role for runtime - the 7 tenant-isolation
  tests fail loudly if the roles are swapped, exactly as designed).
- Frontend **89/89 + typecheck + lint clean** on a fresh `npm ci`; production
  build entry **49.0 kB gzip** with vendor-charts (130.8 kB) and vendor-react
  (102.9 kB) as on-demand chunks.
- Browser E2E **1/1** (Playwright, real Chromium): the whole demo walkthrough -
  register, category, store connect, webhook registration, CSV import, two
  signed price changes, reconcile, the -7.5% alert, Monitoring panels. It
  caught and killed the sidebar-overflow bug on the way.
- Analyst evals **9/9** against the live API on a freshly seeded org:
  discovery -> ingest -> themes regenerated -> cited answers; injection,
  abstention and scope-guard all held.
- Discovery verified with real free APIs: DuckDuckGo web (5 items), Hacker
  News complaints via the Reddit->HN fallback (5), Google News trends via the
  GDELT->News fallback (5); degraded runs carry honest notes instead of
  pretending.

### 10.2) v8.3 verification evidence (live)

- Backend unit **935/935** (28 new: flat tool schemas for all 14 analyst
  tools, provider-error body extraction, rate-limit class mapping, relevance
  floor, scrape enrichment, JSON-LD/price extraction, exact-query notes).
- Live integration **41/41** on PostgreSQL 19 + Upstash (real migrations +
  RLS; the owner-vs-app-role DSN contract failed loudly when violated and
  passed once honored — the isolation design works).
- Frontend **89/89 + typecheck 0 + lint clean**, production entry **49.0 kB
  gzip** unchanged; browser E2E **1 passed** (real Chromium walkthrough).
- Analyst evals **9/9** against the live API on a freshly seeded org whose
  data came ENTIRELY through the discovery->ingest flow (the relevance floor
  visibly dropped 2 off-topic complaint results on the way).
- Real-page scraping verified live: the web chain returned REAL seller pages
  for "phone sellers in addis ababa" (Jiji Ethiopia listings + an actual phone
  shop), and the scraper extracted real prices from a fetched page; Jiji's
  Cloudflare behaves exactly as documented (403 to datacenter IPs — check_env
  classifies it honestly).

### 10.3) Phase 15 / v9.0 audit findings and fixes (summary)

| Finding (evidence) | Fix (verified by) |
| --- | --- |
| Grounding guard 500-ed on every uncorrected LLM answer (the owner's "API problem") | corrective retry + honest FAILED run; 6 new unit tests + live evals 9/9 |
| Source URLs rendered as inert text on Competitors/Trends/Voice (owner report); link shapes themselves verified HTTP 200 | shared <SourceLink> anchor + summary-bearing ResultCards; vitest contracts kept |
| Analyst/chat and research pages read as four different products | research.tsx kit; AnalystPage redesign; all pages re-skinned; E2E walkthrough passed on the new UI |
| Outbox dispatcher chain died permanently when a worker died mid-message (observed: runs stuck queued in a live session) | boot kick re-seeds the chain on every worker start; drain verified live (36 queued runs -> succeeded) |
| ruff/mypy were not gates (24 type errors, 153 lint findings banked) | both joined setup gates; src clean (200 files); defusedxml for RSS |
