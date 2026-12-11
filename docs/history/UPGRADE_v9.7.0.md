# MarketPulse AI — v9.7.0 Upgrade Report

**Date:** 2026-12-06 · **Build:** v9.7.0 · **Supersedes:** v9.6.1

You reported three big problems: (1) the Neon/Redis database issues breaking everything,
(2) the AI agent and the page-level AI summaries not working, and (3) the project needing
to work end-to-end, tool-independent, and production-ready. This report is the full
accounting: every root cause found in your log, every fix shipped, and exactly what to
do on your machine.

---

## 1. Root causes found in your log

Your pasted API log + setup output told one consistent story — **six distinct bugs**:

### 1.1 Neon cold starts made EVERYTHING slow (your DB pain)
Every request took 1.3–2.7 s just reaching the database; after idle, the first request
took 5.7–12.9 s (`GET /api/v1/auth/me`), and the analyst pages took **76–88 seconds**.
That is Neon's free tier waking from scale-to-zero — not something the app can fix,
only something it can stop depending on.

### 1.2 The AI summary card 422'd on EVERY page (your "completely not working" report)
Every page sends its loaded data as the summary payload — and most pages load a row
**array** (`categories.data`, `trends.data`, …). The backend field was
`payload: dict[str, Any]` — **arrays are not dicts**, so every one of those requests
was rejected with 422 before any summary logic ran. Your log shows it: `POST
/api/v1/insights/summary -> 422` on catalogue, competitors, trends, notifications,
monitoring — repeatedly, all session long.

### 1.3 The AI summary summarized the WRONG data
Even where a payload passed, the Competitors page sent the *verification queue*
(`queue.data`), not your competitor list — so the card could never tell you who the
competitors are, what they sell, or how their prices sit.

### 1.4 Competitor verification dead-ended on robots.txt (your COMPETITOR_UNVERIFIED errors)
`POST /competitors/{id}/verify` scraped the competitor's site; most real marketplaces
disallow scraping in robots.txt, so verify returned `422 URL_ROBOTS_DISALLOWED`. Then
approve required a completed verification → `422 COMPETITOR_UNVERIFIED`. **Neither
button could ever succeed** for exactly the competitors discovery finds.

### 1.5 The AI Analyst 500'd in deterministic mode (a real DB bug found live)
The honest fallback provider label `"auto (no API key set - deterministic fallback)"`
is 47 characters — the `agent_runs.provider` column allowed **40**. Every no-key
analyst question failed its INSERT with `StringDataRightTruncation` and the route
answered a raw 500. This is the "AI analyst is driving me crazy / always different
errors" bug; it hid behind the Neon slowness in your log.

### 1.6 The npm EUSAGE crash killed setup step 9/9
`& npm @feInstallArgs` (array-splatting a native command) made npm print
`npm error code EUSAGE` on Windows PowerShell 5.1, so the frontend install/test step
died before a single test ran.

---

## 2. What v9.7.0 fixes

| # | Fix | Where | Verified by |
|---|-----|-------|-----------|
| 1 | **LOCAL PostgreSQL mode (embedded)**: `scripts/db/local_postgres.py` boots a REAL PostgreSQL (same engine Neon runs — RLS, JSONB, SKIP LOCKED) from pip-installable binaries (Windows/macOS/Linux, no admin rights, no Docker, no account, data under `backend/data/localdb`). Zero cold starts, zero quotas, works offline. **Neon/Supabase/RDS remain fully supported** — the app only ever sees `MP_DATABASE_URL`, so any Postgres works | `backend/scripts/db/local_postgres.py`, `pyproject.toml` (`localdb` extra), `setup.ps1` step 3 | full boot + migrations + roles + doctor + E2E on the embedded server in this sandbox |
| 2 | **setup offers LOCAL as the recommended default** (`L` = local embedded, `H` = hosted paste URLs); start_demo auto-starts the local DB before opening the API/worker windows | `setup.ps1`, `start_demo.ps1` | PowerShell parse-validated; local capture logic dry-run |
| 3 | **Runtime-role bootstrap added to setup step 6** so the provisioner/webhook roles exist before migration 0015 (required for the full local role set) | `setup.ps1` | migration + doctor green locally |
| 4 | **AI summary payload fix**: the API accepts objects, arrays (normalized to `{"items": [...]}`) and null; the card normalizes before sending. **The 422 is gone on every page** | `api/v1/routers/insights.py`, `frontend/src/components/AISummaryCard.tsx` | new regression tests (backend + frontend) |
| 5 | **The AI summary is now an analyst, not a counter**: the Competitors page sends the real competitor set (names, statuses, markets, price evidence); the deterministic writer extracts who they are, what they cover, price ranges with currency, and lifecycle distribution; the LLM prompt demands who/what-they-sell/price-positioning + one next action per page type | `insights.py`, `CompetitorsPage.tsx` | your exact scenario test: 10 competitors → "10 record(s): Competitor 0 (candidate) … and 5 more" + "Price evidence: £1,000–£1,009" + "Lifecycle: all 10 candidate" |
| 6 | **Competitor robots deadlock fixed**: robots-disallowed no longer fails verification — reaching robots.txt PROVES the site exists, so the candidate becomes `verified` with an honest `collection_restricted` marker; it can be **approved without monitoring**; approving WITH monitoring gets a clear message ("approve it without monitoring") instead of a dead end. SSRF/scheme violations remain blocked | `application/services/competitors.py` | 3 new tests + full E2E: add → verify → approve all 200 |
| 7 | **AI Analyst deterministic-mode 500 fixed**: `agent_runs.provider` widened to 100 chars (migration 0016); every possible honest label now fits, pinned by a new test | `models/analyst.py`, migration `0016_widen_agent_provider.py`, `test_env_template_gates.py` | live analyst ask 200 + label-width test |
| 8 | **npm EUSAGE fix**: `npm.cmd` with literal arguments replaces the array splat | `setup.ps1` step 9 | the failing call form is gone |
| 9 | **LLM mode unchanged and intact**: key present → PydanticAI agent with the guarded tool catalogue; no key → deterministic agent. The Neon latency that made analyst endpoints take 88 s is gone in local mode (capabilities measured at ~0.1 s locally) | — | E2E + full suites |
| 10 | Version stamps 9.7.0 everywhere (pyproject, `__init__`, package.json) | — | setup's stamp-agreement check |

**Gates re-run on v9.7.0 in this sandbox:** ruff clean · mypy clean (207 files) ·
backend unit suite green · frontend 93+3 tests green · typecheck clean · **live E2E
smoke: 19/19 steps green** (auth, category, competitor verify/approve, array-payload
summary, null payload, analyst ask deterministic, health/ready, overview, live
trend/voice discovery over the real network) — all against the LOCAL embedded
PostgreSQL.

---

## 3. What YOU need to do (10 minutes)

```powershell
# 1. Extract this build's zip next to your old one, then from its root:
powershell -ExecutionPolicy Bypass -File .\setup.ps1

# 2. At the DATABASE prompt press L (or just Enter): LOCAL PostgreSQL - embedded,
#    no account needed, no Neon, no cold starts. Setup downloads the binaries
#    once (~40 MB), boots the server, creates the roles, runs migrations.
#    (To keep using Neon instead: choose H and paste your URLs as before.)

# 3. At the Redis prompt press Enter: THREAD MODE (no Redis, no Upstash quota).

# 4. Optional: paste an LLM key at the LLM prompt for LLM-powered summaries
#    and the LLM analyst (Groq's openai/gpt-oss-120b is the default).

# 5. Start everything:
.\start_demo.cmd
```

**To bring your existing Neon data into the local database**, export from Neon
(`pg_dump`) and import locally (`psql`), or keep Neon as the database (choose H) —
both paths are supported. Nothing about Neon support was removed; local mode is the
new default because it removes every failure mode you hit (cold starts, quotas,
network outages).

**Local database lifecycle:** `uv run python scripts/db/local_postgres.py start|stop|status|reset`
(run from `backend/`). Data lives in `backend\data\localdb` (git-ignored).

### About the "AI analyst must be deterministic AND LLM-based"
It is both, per the design doc (§11.6): with `MP_LLM_API_KEY` set, questions run the
LLM agent with the guarded tool catalogue; without a key (or if the provider fails),
the deterministic agent answers from the same tools and the UI label says which mode
produced the answer. The 88-second endpoint latency you saw was Neon cold start, not
the analyst logic — on local Postgres the same endpoints answer in milliseconds.

---

## 4. Tool independence (your "easy to change any tool" requirement)

Every external tool is a settings edit, not a code change:

| Concern | Swap by editing | Options shipped |
|---|---|---|
| Database | `MP_DATABASE_URL` (+ DIRECT/PROVISION/WEBHOOK URLs) | **local embedded**, Neon, Supabase, RDS — any PostgreSQL |
| Job queue | `MP_REDIS_URL` (empty = in-process thread mode) | thread mode (default), Redis/Upstash (TLS) |
| LLM provider | `MP_LLM_PROVIDER`, `MP_LLM_MODEL`, `MP_LLM_BASE_URL`, `MP_LLM_API_KEY` | any OpenAI-compatible gateway (Groq default), Anthropic-compatible, deterministic (no key) |
| Evidence storage | `MP_EVIDENCE_S3_*` | local filesystem (default), any S3-compatible store (R2, MinIO, AWS) |
| Discovery sources | `MP_DISCOVERY_*_PROVIDERS` | Google News, GDELT, DuckDuckGo, Reddit, HN, Wikipedia — free and keyless |

## 5. Honest limits

- The frontend UI bonus pass focused on the AI summary card, the competitors page
  (rich payload + honest robots-restricted verification display). A full visual
  redesign of every page was not attempted in this pass — the design system
  (navy/gold, §13.10) is consistent across pages; a dedicated UI overhaul can be the
  next iteration if you want it.
- The 44 integration tests now run against your LOCAL database during setup (step 7)
  instead of over the public internet to Neon — faster and no network flakiness.
- Windows-specific paths (setup.ps1) were parse-validated and logic-dry-run in
  PowerShell 7, but the final full setup run happens on your machine.
