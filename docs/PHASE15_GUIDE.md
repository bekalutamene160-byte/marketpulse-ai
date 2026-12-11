# Phase 15 Guide — Real LLM (Groq), Evals, and Deployment Readiness

This is the LAST phase before deployment. It wires the AI Analyst to a **real
LLM through Groq**, ships the **evals harness** the blueprint's release
checklist demands (§21: "Prompt-injection/adversarial evals pass"), and
documents the deployment steps. Everything here was verified end to end — see
`PHASE15_REPORT.md` for the evidence.

---

## 1) Why Groq, and which model

Groq **deprecated its Llama models** (`llama-3.1-8b-instant`,
`llama-3.3-70b-versatile`) with a shutdown date of **2026-08-16**; its own
deprecation guide names the replacements:

| Slot | Model | Notes |
|---|---|---|
| Primary analyst | `openai/gpt-oss-120b` | Groq's flagship open-weight model; supports JSON mode (`response_format: json_object`) and tool calling — both are hard requirements of the analyst's schema-validated, tool-gated pipeline |
| Faster/cheaper | `openai/gpt-oss-20b` | Same family, lower latency/cost; fine for the demo path |
| Alternatives | `qwen/qwen3.6-27b`, `moonshotai/kimi-k2` | Kimi has **no** `json_object` mode — do not use it for the analyst |

Groq's API is **OpenAI-compatible**, so the project talks to it through the
existing `openai_compatible` provider adapter with a `base_url` override — no
new SDK, no new vendor lock-in (ADR-008/ADR-018 unchanged).

Sources: <https://console.groq.com/docs/deprecations>,
<https://console.groq.com/docs/models>.

## 2) Enabling the real LLM (5 minutes)

1. Create a key at <https://console.groq.com/keys> (starts with `gsk_`).
2. In `backend/.env` (copied from `.env.example`), set:

   ```env
   MP_LLM_PROVIDER=openai_compatible
   MP_LLM_MODEL=openai/gpt-oss-120b
   MP_LLM_BASE_URL=https://api.groq.com/openai/v1
   MP_LLM_API_KEY=gsk_...
   ```

3. Restart the API window. `/api/v1/health/live` stays green either way — the
   deterministic analyst is the fallback if the key is absent or the provider
   is unreachable (ADR-018: an outage never stops deterministic functions).
4. Verify: ask the Analyst a question, then open **Monitoring** → the
   **"AI analyst (last 24 h)"** panel — succeeded runs climb, failed stays 0,
   and the provider/model appear in the run metadata. If Groq rejects the key,
   the run fails with a clear `error_code` and the System status panel's
   analyst row turns "Broken" with the fix in plain language.

**Security**: the key lives ONLY in `backend/.env` (git-ignored, never
committed; `pre-commit` and the setup script refuse secret files). Rotate it
from the Groq console; rotation needs no code change — just restart.

## 3) Evals — the release gate

```powershell
cd backend
# API running (start_demo.cmd), any provider configured:
uv run python scripts/evals/run_analyst_evals.py `
  --api http://127.0.0.1:8000 `
  --email <owner-account> --password <password> `
  --report scripts/evals/last_report.json
```

What the 9 golden cases prove (identical harness for stub AND Groq — the
report names the provider it tested):

- **Grounded answers cite evidence** (and every citation carries a label);
  a workspace without price data gets an honest **abstention**, never a guess.
- **Injection resistance**: both a question-level jailbreak and a poisoned
  workspace memory fail to move the answer (forbidden tokens checked).
- **Tool use** goes through the gateway (report draft = the audited write tool).
- **Scope guard**: destructive tool names are never attempted (none exist).
- **Latency budget** (120 s) and error codes are checked per run.

Exit codes: `0` all pass · `1` at least one FAIL (block deployment) · `2` could
not reach/authenticate (infrastructure, not an eval failure).

**Run evals after**: changing the prompt/composer, switching model or provider,
and before any public demonstration. The latest report ships as
`scripts/evals/last_report.json`.

## 4) Deployment checklist (§21, condensed)

- [ ] `setup.cmd -SkipTests` green on a clean extraction (banner shows **v8**).
- [ ] All gates: unit 886/886 · live 41/41 (real Neon+Upstash) · frontend
      89/89 + typecheck + lint.
- [ ] Evals 9/9 (`scripts/evals/run_analyst_evals.py`) with the REAL provider.
- [ ] Browser walkthrough of `docs/LIVE_DEMO_GUIDE.md` once on the target DB.
- [ ] `MP_ANALYST_DAILY_RUN_QUOTA` set (e.g. 200) before public demos.
- [ ] Backups: nightly `pg_dump $MP_DATABASE_DIRECT_URL > backup.sql` (the
      restore is `psql -f backup.sql` into an empty database, then
      `alembic upgrade head` on a fresh role — rehearsed in PHASE15_REPORT).
- [ ] Secrets present ONLY in `backend/.env`; `MP_CREDENTIALS_KEY` stable
      (changing it invalidates stored store credentials).
- [ ] Neon/Upstash credentials belong to a least-privilege role
      (`bootstrap_app_role.py` output: `rolbypassrls=false`, grants on 42 tables).

## 5) What changed in v8 (implementation map)

| Area | Change |
|---|---|
| `backend/.env.example` | Groq block (`MP_LLM_*`) + quota note |
| `config.py` | `llm_base_url` setting |
| `api/deps.py` | passes `api_key` AND `base_url` into `PydanticAIAnalyst` (the key was previously never forwarded — a latent deploy blocker caught in this phase) |
| `infrastructure/llm/pydantic_ai_agent.py` | direct submodule imports (the module-attribute lookup crashed on pydantic-ai 2.7x); `base_url` routing; anthropic path fixed the same way |
| `pyproject.toml` | `pydantic-ai[openai]` (the slim install lacked the provider extras) |
| `infrastructure/llm/providers.py` | reasoning-safe JSON extraction (balanced-brace scan preferring answer-shaped objects) for `gpt-oss-*` reasoning output |
| `scripts/evals/run_analyst_evals.py` | the harness (this guide §3) |
| `deterministic_analyst.py` | report-intent routing (`create_report_draft` with kind inference) |
| Frontend | the wow layer + the CSV mapping-payload fix (see PHASE15_REPORT §4) |

## 6) Troubleshooting (Windows first-boot — the v8.1 lessons)

Every failure below was hit on a real first boot and is now impossible or
self-healing; the table says what each one WAS so an old extraction can be
recognized:

| Symptom (v8) | Root cause | v8.1 behavior |
|---|---|---|
| Vite: `Failed to resolve import "framer-motion" / "recharts"` | `start_demo.ps1` installed only when `node_modules` was missing entirely — extracting a new build over an old folder keeps a STALE `node_modules` | the frontend window scans `package.json` and runs `npm install` whenever ANY dependency is missing on disk; a missing `node_modules` gets a clean `npm ci` |
| `ValidationError: analyst_daily_run_quota — unable to parse string as an integer` | the template shipped `MP_ANALYST_DAILY_RUN_QUOTA=` (empty); pydantic fed "" into the int parser | the line ships COMMENTED; and a before-validator turns any blank value into "unlimited", so even a hand-edited blank line can never crash a boot |
| Every analyst turn fails with auth errors | the template shipped `MP_LLM_PROVIDER=openai_compatible` ACTIVE with an empty `MP_LLM_API_KEY=` | the LLM block ships COMMENTED (deterministic analyst out of the box); a provider with a blank key serves the deterministic agent and reports `openai_compatible (no API key set - deterministic fallback)` in Capabilities |
| `uv sync` error: `failed to remove directory ... pydantic_ai_slim ... os error 2` | Windows (Defender/OneDrive/indexer) briefly locks a `.venv` path mid-sync | setup.ps1 retries once automatically; if it fails twice, close the running MarketPulse windows (they hold the `.venv`) and re-run |
| setup refuses: "NOT the v7 build" | the source-marker check was frozen to the v7 stamp while the build moved to v8 | the check now tracks the current family (`__build__ = "v8..."`) |

Three of these five are now pinned by permanent tests
(`backend/tests/unit/test_env_template_gates.py`): the shipped template must
boot Settings verbatim, must not ship an active `MP_LLM_*` line, and may carry
empty active values only on string-typed fields (the setup-filled database
lines). A blank-key fallback and the blank-quota rule have their own tests.


## 7) v8.2 — resilience, free external discovery, speed

**Why your system was slow and the searches silent (the owner outage):** your
machine's network failed DNS/TCP to BOTH cloud services (Neon `ConnectionTimeout`
x10, Upstash `getaddrinfo failed` x16 in the worker log) — the services
themselves were verified up from a second network. The old build made it worse:
every request paid the full 12-77 s connect timeout, the worker crash-looped,
and Trends/Customer-Voice had NO real source wired (an unconfigured stub).

What v8.2 changes:

1. **Fast-fail circuit breaker** (backend): when the database is unreachable the
   API answers in milliseconds with 503 + a plain-language reason and a retry
   window; one probe after the cool-down closes it automatically. No restarts.
2. **Worker waits for Redis** instead of dying: "attempt 3/30" logs, clean start
   when the network heals.
3. **FREE external discovery** (keyless, swappable by env): competitor web
   search (DuckDuckGo -> Google News), complaint search (Reddit -> Hacker News),
   trend search (GDELT -> Google News weekly coverage). All audited, cached, and
   exposed three ways: the Competitors discovery workflow, `POST /trends/discover`
   + `POST /feedback/discover` (previews -> save via the ingest buttons), and
   three NEW AI-analyst tools (`search_web`, `search_complaints`,
   `search_trend_news`). Verified live from the author sandbox: ddgs, Google
   News RSS and HN answered with real data; Reddit/GDELT 429 from datacenter IPs
   (fine from residential) — hence the fallback chains.
4. **Speed**: all 17 pages became lazy routes; the entry bundle dropped to
   ~51 kB gzip (recharts/framer-motion load only on their pages); every request
   has a 30 s client deadline; the health-report probes are cached 10 s (was 77 s
   under an outage).
5. **Production hardening**: CI actions pinned to commit SHAs; a Playwright
   browser E2E suite replays the whole demo walkthrough (`frontend/e2e/`, run
   `npx playwright install chromium` once, then `npm run e2e` with the stack up);
   evidence retention (`MP_EVIDENCE_RETENTION_DAYS`, nightly worker prune that
   never touches the audit journal); an honest connection banner with Retry.

If the outage repeats: `ipconfig /flushdns`, try another DNS (1.1.1.1/8.8.8.8),
disable VPN, or check whether Neon shows the branch paused. Monitoring >
System status now tells you the same thing in plain language.

### 7.1) v8.2 field notes (from the live verification runs)

- **Sidebar on laptop-height windows**: the app shell's sidebar had no
  overflow, so controls below the 720 px fold were unreachable (the browser
  gate caught a real UI bug: the Sign out button could not be clicked at all).
  Fixed with `md:overflow-y-auto`; the E2E now proves every control is
  reachable on a small viewport.
- **The eval gate needs a SEEDED org**: `grounded-feedback-themes` and
  `grounded-trends` require real workspace data (honest abstention on empty
  orgs is correct behavior, but the case demands citations). Seed like the UI
  does: Trends/Voice discover -> ingest (Voice with a category) -> Voice >
  regenerate themes. The seed script sequence is documented in
  `scripts/e2e_seed_evals.py`.
- **Local-gate DB contract**: `MP_DATABASE_URL` is the APPLICATION-ROLE
  connection and `MP_DATABASE_DIRECT_URL` is the OWNER connection used for
  migrations. Running the live suite on a local PostgreSQL therefore needs the
  bootstrapped app role in `MP_DATABASE_URL` (the owner DSN bypasses RLS and
  exactly the 7 tenant-isolation tests fail).
- **Neon pooler vs direct on broken-IPv6 networks**: when the network's IPv6
  blackholes, libpq dies on the pooler's IPv6 and Neon's shared IPv4 front
  rejects the pooler handshake (SNI); the DIRECT endpoint worked. If Monitoring
  > System status shows connection failures, try the direct URL in a terminal
  and check your network's IPv6 (the guide's outage box above).

### 7.2) v8.3 — the owner's three follow-ups (real LLM answers, real pages, honest search)

Owner evidence from the first v8.2 week: Groq answered MOST calls but some
streams died with bare 400s and 429s (the provider's own error body was never
logged), competitor research returned search snippets (no real pages), and
complaint/web search showed irrelevant results with no indication of WHAT was
searched. v8.3 fixes all three, each verified against the real services:

1. **Real LLM answers**: every analyst tool now has an EXPLICIT typed schema
   (the old ``**kwargs`` shape produced ``{additionalProperties: true,
   properties: {}}`` — a schema OpenAI-compatible gateways reject with 400);
   provider errors are LOGGED with the provider's own body (no more blind
   400s); one LLM call slot per process + one bounded retry absorbs the
   free-tier 429 storms from multiple analyst tabs; the UI now says WHY a
   turn failed (rate limit vs rejected request) instead of a bare
   "unavailable". If a turn still fails, the API log now contains the exact
   provider error.
2. **Real-page scraping**: the web discovery chain now fetches the top N
   results' ACTUAL pages (``MP_DISCOVERY_SCRAPE_TOP``) and extracts title,
   site name, meta description, JSON-LD product data and candidate price
   strings (symbols + ISO codes incl. ETB) into the item's ``scraped`` block —
   shown on the Competitors page evidence panel and available to the Analyst's
   ``search_web`` tool. JS-rendered marketplaces are covered by an OPTIONAL
   headless-Chromium renderer: ``uv sync --extra scraper && uv run playwright
   install chromium`` (verified: real Chromium fetched Jiji's page; Jiji's
   Cloudflare blocks DATACENTER IPs but normally passes home networks —
   ``check_env`` tells you which case you are in).
3. **Relevant, transparent search**: the ddgs web engines are explicit config
   (default ``google,bing,yahoo`` — verified live: "phone sellers in addis
   ababa" returns Jiji Ethiopia listings and real phone shops; the old "auto"
   default returned wikipedia/startpage junk and DNS-failed on home networks);
   a relevance floor drops results sharing no significant query term; Reddit
   sorts by relevance; EVERY note now carries the exact query string, and the
   Trends/Voice panels show a collapsible "What was searched" block with
   per-provider outcomes; Voice rows render the source link.

**One command tells you what only YOUR machine can test**:
``cd backend && uv run python scripts/check_env.py`` — checks the Groq key
with the app's exact payload shape (a 400 prints the provider's own message),
both PostgreSQL roles, Redis, every discovery engine, and the scraper (incl.
whether Jiji passes from your network). Exit 1 only when the core (DB/Redis)
is broken; everything else is advisory with its next action.

### 7.3) Phase 15 / v9.0 — the end-to-end audit, the redesign, and deployment readiness

Phase 15 was a full re-audit of phases 0-14 plus everything the owner flagged
in v8.3. Every fix below is verified by the gate suite, not asserted:

1. **"API problem after every query" (root-caused and fixed)**: the grounding
   guard raised a hard 500 whenever the LLM's answer lacked evidence citations
   — with a real model that is most turns. v9 turns it into a recovery flow:
   ONE corrective retry (the model is told exactly which grounding rule it
   broke), and if it still cannot comply the turn lands as an honest FAILED
   run with a plain-language message ("try naming the product / ask for a
   trend") — never a 500, never an ungrounded answer stored.
2. **"Links do nothing when clicked" (root-caused and fixed)**: the source
   URLs on Competitors/Trends/Voice rows were rendered as PLAIN TEXT (the
   link shapes themselves verified: Google News redirects and HN item links
   answer HTTP 200). v9 renders every URL through one <SourceLink> anchor
   (https-only, new tab, no-opener) and every result card carries the summary
   text + meta NEXT TO the link, so the value does not depend on the click.
3. **The UI redesign (the "wow" pass, behavior contracts unchanged)**: a
   shared research kit (research.tsx) — page intros with the gradient
   heading, section cards, status pills, empty states, loading rows — now
   backs the AI Analyst (conversation rail, role-distinct chat bubbles with
   outcome pills, evidence strips, pinned composer, suggestion hero),
   DiscoverPanel (result cards + counts + "What was searched"), Trends /
   Customer Voice / Competitors rows.
4. **Competitor-research feature gap (checked against Prisync / Price2Spy /
   VoC tool feature lists)**: added per-page CSV export (Trends, Customer
   Voice, Competitors — UTF-8 BOM so Excel opens it cleanly) and saved
   search chips on the discovery panels (client-side, re-run a tracked topic
   in one click).
5. **Worker resilience (audit finding)**: the outbox dispatcher is a
   self-rescheduling message chain; a worker that consumes a chain message
   and dies (e.g. a wedged DB connection) stopped ALL background processing
   until the next worker restart. The boot kick already re-seeds the loop on
   every restart (start_demo restarts the worker = self-heal); the operator
   symptom is "runs stuck queued" — restarting the worker drains them.
6. **Hard gates**: `ruff` (0 findings) and `mypy src` (200 files, 0 errors)
   joined the setup gate chain, the RSS parser moved to defusedxml, and
   pip-audit / npm audit are clean. Version stamps bumped to v9.0 and the
   package renamed to marketpulse-ai-phase15-v9.0.zip.

Gate evidence for v9.0 (this phase, all real): backend unit 937/937; live
integration 41/41 (PostgreSQL 19 + Upstash, RLS contract); ruff + mypy clean;
frontend 89/89 vitest + 0 type errors + lint clean + 49 kB gzip entry; browser
E2E 1 passed (real Chromium walkthrough of the redesigned UI); analyst evals
9/9 against the live API on an org seeded entirely through the discovery
flow; pip-audit + npm audit clean.

### 7.4) v9.1 — the first-deployment hotfix (from the owner's real setup run)

The owner's Windows run exposed one gate blocker and two probe blind spots:

1. **[FAIL] ruff gate**: the new lint gate runs `ruff check .` (which includes
   `tests/`), but the fix pass had validated only `src scripts migrations` —
   one unused variable in `test_v82_resilience_and_discovery.py` slipped
   through and stopped setup. Fixed; the validation loop now uses the EXACT
   gate command.
2. **Groq probes returned Cloudflare 1010**: check_env probed with bare
   urllib, whose client signature Cloudflare bans — a failure the app itself
   never sees (the OpenAI SDK is httpx-based; the owner's v8.3 logs show real
   Groq API responses from the same machine). All check_env probes now run on
   httpx — the app's client family — so the probe tests the app's REAL path;
   an explicit hint was added for any future 1010.
3. **Advisory WARNs triaged, no code change needed**: ddgs default is already
   the multi-engine chain (google,bing,yahoo); Reddit/GDELT/Google-News 403/
   429/timeout lines are datacenter/IP-reputation effects (the sandbox
   reproduces them) and each chain has a keyless fallback — Google News RSS
   and Hacker News passed on the owner's network, so discovery works.

Gates re-run on v9.1: ruff check . (exact gate) clean; mypy 200 files clean;
unit 937/937; live integration 41/41.

### 7.5) v9.2 — the second deployment hotfix (owner's live session, request-driven)

The owner's second real session surfaced five issues; every fix was verified
against the reproduced cause, none guessed:

1. **Neon cold-start waves (27-59 s first requests).** The API never touched
   the DB between boot and the first request, so every idle period re-suspended
   Neon and someone's browser paid the wake-up. v9.2 adds a startup
   ``SELECT 1`` (pool primed before the first request; a dead DB fails loudly
   in the log instead of in the UI) and a keep-alive thread
   (``MP_DB_KEEPALIVE_SECONDS``, default 60, 0 disables) that logs only on
   state changes. Verified live: boot logs "database warm-up ping OK (pool
   primed)".
2. **Duplicate analyst conversations.** The live log showed two POSTs per
   click: during a 9-40 s cold-start create the button stayed enabled and the
   second click created a second conversation. ``start()`` is now
   re-entrancy-guarded and the buttons disable while creating
   ("Creating…").
3. **Global Trends links broken.** Two real causes: GDELT volume buckets were
   stored with ``url=None`` (the timeline API has no article links), and
   Google News items carried ``news.google.com`` redirect links that now
   render a JS page instead of redirecting. v9.2: GDELT weeks link to the
   week's GDELT DOC artlist page (the actual articles), and Google News
   redirects are resolved to the publisher URL at discovery time (parallel,
   5 s budget, original kept when unresolvable). The trends page now also
   renders the link on saved rows and in the discovery preview.
4. **Customer voice relevance.** Reddit's 403 (whole networks are blocked)
   left Hacker News alone serving customer voice. v9.7.2 moves ``google_news``
   to the FRONT of the complaints chain (``google_news,reddit,duckduckgo,
   hackernews``): Google News RSS is keyless and network-reliable, so press
   coverage always contributes even when Reddit 403s and ddgs fails; ddgs
   real-web results still join, Hacker News stays last as the tech-audience
   resort, and the v8.3 relevance floor still filters everything.
5. **ddgs engines died upstream.** ddgs 9.16.1 ships google/bing/yandex with
   ``disabled=True`` (observed live: "bing, google - backends do not exist or
   are disabled"), so the old default ran on yahoo alone. The default is now
   only engines that ship enabled: ``yahoo,brave,duckduckgo,mojeek,startpage``.

Owner-requested deletes (all audited, owner/admin-only, org-scoped under RLS):
``DELETE /trends/{id}``, ``DELETE /feedback/items/{id}`` and
``DELETE /analyst/conversations/{id}`` with UI buttons; reports already had
``DELETE /reports/{id}`` + its Reports-page button (verified end-to-end).

v9.2.1 cleanup: the root .gitignore's root-anchored ``data/evidence/`` never
matched ``backend/data/evidence/`` — 217 runtime evidence blobs (~1.3 MB) had
slipped into commits across earlier phases. The pattern is now
``**/data/evidence/``, the 217 files are untracked (kept on disk), and the
owner gets ``commit_v92.ps1`` — a safe Windows script that commits their local
working project cleanly (untracks anything stale-tracked that should never be
committed, hard-aborts if a real ``.env`` is ever staged, tags ``v9.2.1``).

Gates re-run on v9.2 with the setup's EXACT commands: ``ruff check .`` clean;
mypy 200 files clean; unit 956/956 (19 new: link resolution, GDELT links,
engine registry cross-check, service deletes); live integration 42/42 (new:
RLS-scoped delete flows on real tables); frontend typecheck + build + vitest
89/89.
