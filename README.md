<div align="center">

# MarketPulse AI

**A production-grade, evidence-first market-intelligence platform for independent retailers.**

Connect your storefront and competitor websites, collect real price & availability
observations, analyze global trends and public customer voice, and ask an AI analyst
that answers **only from cited workspace evidence** — or says honestly why it can't.

[![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-API-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![React](https://img.shields.io/badge/React-19-61DAFB?logo=react&logoColor=white)](https://react.dev/)
[![TypeScript](https://img.shields.io/badge/TypeScript-strict-3178C6?logo=typescript&logoColor=white)](https://www.typescriptlang.org/)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL-RLS%20multi--tenant-4169E1?logo=postgresql&logoColor=white)](https://www.postgresql.org/)
[![Backend tests](https://img.shields.io/badge/backend%20tests-1%2C170%2B%20passing-22c55e)](backend/tests)
[![Frontend tests](https://img.shields.io/badge/frontend%20tests-107%20passing-22c55e)](frontend/src)
[![Deploy](https://img.shields.io/badge/Render-Blueprint%20ready-46E3B7?logo=render&logoColor=white)](#deploying-to-render)

</div>

---

> **Why this project is different.** Most "AI dashboards" let the model make things up.
> MarketPulse AI inverts that: the LLM is a *reasoning layer over an audited tool
> gateway*, every tool call is domain-checked and audit-logged, and every answer is
> **schema-validated against citations that resolve to records the tools actually
> returned**. No citation → no answer → an honest abstention with a reason. The
> contract is enforced by tests, not vibes.

## What it does

| Surface | Capability |
| --- | --- |
| **Overview** | Live business snapshot: products, competitors, observations, alerts, source health, per-surface freshness |
| **Catalogue** | Versioned category schemas, product identity keys, one central validated import path (CSV, API, web, webhook) |
| **Local Competitors** | Registration, verified web inspection, discovery pipeline with an owner-approved candidate queue |
| **Price Intelligence** | Comparable-set construction, position bands, price history — never mixes incomparable currencies/units |
| **Global Trends** | Free providers (GDELT, Google News RSS, HackerNews, DuckDuckGo); strict measure/unit honesty ("interest ≠ sales") |
| **Customer Voice** | Discover public complaints on free APIs, review previews, then deliberately save them as evidence; deterministic theme extraction |
| **Product Opportunities** | Reproducible, explainable scoring over signals + voice + price position |
| **Sources & Website Integration** | WooCommerce-style API stores and public websites: connect → inspect → approve → collect, with bounded probes and SSRF protection |
| **Monitoring** | Ops overview, workflow runs, scheduler leases, audit history, usage/quota tracking |
| **AI Analyst** | Hybrid agent: instant deterministic lookups **+** LLM reasoning with citations; friendly small-talk handling; every factual claim cited or explicitly abstained |

The demonstration workspace is **NexaTech**, a fictional electronics retailer
([`nexatech-store/`](nexatech-store) ships a self-contained demo storefront). The
platform itself is retailer-agnostic: markets, currencies, and category schemas are
configuration, not code.

## Architecture

```mermaid
flowchart LR
    UI["Browser SPA<br/>React 19 · TypeScript · Tailwind<br/>TanStack Query"]

    subgraph RENDER["Render"]
        direction TB
        STATIC["marketpulse-frontend<br/>static site · SPA rewrites"]
        API["marketpulse-api (uvicorn)<br/>tenant context + RLS<br/>tool gateway (audited)<br/>hybrid AI analyst<br/>in-process worker (thread mode)"]
    end

    DB[("Supabase PostgreSQL<br/>orgs · catalogue · observations<br/>workflows · audit · agent runs<br/>outbox · leases")]

    STORE["WooCommerce-style<br/>store API"]
    WEB["Public websites,<br/>news & forum APIs"]

    STATIC --- UI
    UI -- "HTTPS · SameSite=None; Secure session cookies<br/>+ X-CSRF-Token echo" --> API
    API -- "3 runtime roles, least privilege" --> DB
    API -- "bounded, SSRF-safe probes" --> STORE
    API -- "free keyless discovery" --> WEB
```

**The grounding contract (the part that matters).** The analyst cannot browse
arbitrary URLs or invent facts:

1. every tool call passes a gateway with a closed allowlist, domain policy, and an audit trail;
2. every answer is schema-validated — a factual answer **must** cite entities the tools returned *this turn*; an abstention **must** carry its reason;
3. one corrective retry is allowed; if the model still can't comply, the turn is stored as an honest failure — never a 500, never an ungrounded claim;
4. routing is per task: deterministic keyword-routed lookups cost zero tokens and survive provider outages; analysis, comparison, and "why/how" questions get LLM reasoning; a provider failure degrades to the deterministic capability with the handoff recorded in the run.

## Security model

| Layer | Guarantee |
| --- | --- |
| **Tenancy** | Row-level security in PostgreSQL; every session resolves to one tenant; org switching re-scopes every query |
| **Sessions** | HttpOnly `mp_session` cookie + readable `mp_csrf` echoed in `X-CSRF-Token`; server stores only SHA-256 digests; production sets `SameSite=None; Secure` (cross-site SPA ↔ API) and **deletes with the identical flag set** |
| **Transport split** | Four least-privilege DB roles: app (RLS-scoped runtime), provisioner (signup), webhook (signature lookups), owner (migrations only) |
| **Secrets** | Store credentials encrypted at rest with a Fernet key (`MP_CREDENTIALS_KEY`); plaintext never persisted or logged; `.env` git-ignored |
| **Outbound** | Scheme/host/IP policy (SSRF-safe), bounded pages/bytes/time, redirect-hop re-validation, evidence capture |
| **Webhooks** | HMAC-signed, replay-protected, topic allowlist, narrow-role DB lookups |
| **Agent** | Closed tool allowlist, gateway-audited calls, citation-or-abstain, prompt never echoed or client-overridable |

Deeper detail: [`docs/SECURITY.md`](docs/SECURITY.md) · [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) · [`docs/DATA_MODEL.md`](docs/DATA_MODEL.md) · ADRs in [`docs/adr/`](docs/adr).

## Quickstart (local)

**Windows demo** (embedded local PostgreSQL, no cloud accounts):

```powershell
.\setup.ps1          # one-time: deps, local DB cluster, generated secrets
.\start_demo.ps1     # API + worker + frontend + demo store, capability banner included
```

**Linux / macOS development:**

```bash
cd backend
uv sync --extra localdb
python scripts/db/local_postgres.py start --env   # embedded PostgreSQL
uv run alembic upgrade head
uv run uvicorn marketpulse.main:create_app --factory --reload

cd ../frontend
npm ci && npm run dev                              # Vite proxies /api → 127.0.0.1:8000
```

Then open the frontend and **register the owner account** — signup provisions the
organization, roles, and demo wiring in one transactional flow.

## Configuration

Every setting is an `MP_*` environment variable. The full annotated reference is
[`backend/.env.example`](backend/.env.example); the highlights:

| Variable | Purpose |
| --- | --- |
| `MP_ENVIRONMENT` | `local` / `test` / `staging` / `production` — production disables dev conveniences and refuses wildcard CORS |
| `MP_DATABASE_URL` | Application-role **pooled** connection (row-level-security scoped) |
| `MP_DATABASE_PROVISION_URL` / `MP_DATABASE_WEBHOOK_URL` | Narrow-role connections for signup and webhook signature lookups |
| `MP_DATABASE_DIRECT_URL` | Owner role — boot migrations only (`MP_AUTO_MIGRATE=true` fails fast without it) |
| `MP_CREDENTIALS_KEY` | Fernet key encrypting stored store credentials at rest |
| `MP_CORS_ORIGINS` | **JSON array** of exact frontend origins, e.g. `["https://marketpulse-frontend.onrender.com"]` |
| `MP_PUBLIC_BASE_URL` | The API's own URL (used to stamp absolute webhook/evidence links) |
| `MP_LLM_PROVIDER` / `MP_LLM_API_KEY` | `auto` + any non-blank key activates the LLM reasoning capability (OpenAI-compatible; Groq's `openai/gpt-oss-120b` ships as default) |
| `MP_WORKER_INPROCESS` | `true` = dispatcher + consumers run inside the API process (free-tier shape; mutually exclusive with `MP_REDIS_URL` by config validation) |
| `MP_REDIS_URL` | Optional broker for the scaled-out worker path; leave unset for thread mode |

## Deploying to Render

[`render.yaml`](render.yaml) is a complete Blueprint for the **$0 free tier**:
one static frontend + one web service that runs the API *and* the thread-mode
worker in-process (`MP_WORKER_INPROCESS=true`). The PostgreSQL outbox/leases keep
job semantics identical to the brokered path.

1. Push this repository to GitHub.
2. Render → **New → Blueprint** → select the repo.
3. Fill the `sync: false` prompts — see [`docs/DEPLOY_RENDER.md`](docs/DEPLOY_RENDER.md)
   for the full paste sheet and guardrails: your PostgreSQL URLs
   (**Supabase session-pooler host**, `...pooler.supabase.com:5432` — Render Free
   has no reliable IPv6 for Supabase's direct endpoint), a generated
   `MP_CREDENTIALS_KEY`, `MP_CORS_ORIGINS`, `MP_PUBLIC_BASE_URL`, and optionally
   `MP_LLM_API_KEY`.
4. **After the first deploy, copy Render's *actual* assigned URLs** (they get
   suffixes when names collide) into `MP_CORS_ORIGINS`, `MP_PUBLIC_BASE_URL`, and
   the frontend's `VITE_API_BASE_URL` — Vite bakes that one in **at build time**,
   so changing it triggers a rebuild.
5. Verify: `GET /api/v1/health/live` → `{"status":"alive"}`, then register the
   first owner account, connect [`nexatech-store/`](nexatech-store) or a real
   store, and check **Monitoring**.

> **Free-tier honesty:** the web service sleeps after ~15 min idle (first visitor
> pays a ~50 s cold start; the DB keep-alive thread then primes the pool), evidence
> bytes are ephemeral unless S3/R2 storage is configured, and there is no uptime
> guarantee. This is a portfolio-grade deployment, not a production SaaS launch.

## Quality gates

```bash
cd backend  && uv run pytest -q                  # 1,190+ unit tests + live-PostgreSQL integration suite
cd backend  && uv run ruff check src tests       # lint: zero warnings
cd backend  && uv run mypy src                   # strict typing
cd frontend && npm run build                     # tsc -b (strict) + Vite production build
cd frontend && npx vitest run                    # 107 component/API tests
```

CI runs the full chain on every push; the e2e Playwright walkthrough
([`frontend/e2e/walkthrough.spec.ts`](frontend/e2e/walkthrough.spec.ts)) exercises
register → catalogue → sources → analyst on a live boot.

## Recent hardening (v10.4)

- **The deterministic analyst is the shipped mode.** Live probes through
  December 2026 plus the provider's own notices settled it: Groq's free tier
  fails most reasoning turns (llama models decommissioned 2026-08-16,
  Enterprise-only after; tighter TPM/RPD caps), and the v10.3 fallback chain's
  IDs were among the dead. A professional product must not lean on a provider
  it cannot rely on. The new master switch `MP_ANALYST_LLM_ENABLED` ships
  `false`: every question is answered instantly from stored evidence with
  citations — no provider, no waiting, no "unavailable" anything. The hybrid
  routing, model fallback chain (now pointing at surviving IDs:
  `openai/gpt-oss-20b`, `qwen/qwen3.8-27b`), and never-raise guarantees stay
  intact behind the flag for funded providers. Page AI summaries follow the
  same switch (deterministic templates when off).
- **Overview is the report, not a link directory.** The quick-action strip and
  the surface bento are gone. In their place: per-domain report panels with
  working charts over REAL rows — the catalogue's price landscape (histogram
  of recorded prices, one currency per chart, honest exclusions) and the
  opportunities score board (top factor scores). Empty domains say so instead
  of showing a placeholder.

## Recent hardening (v10.3)

- **The AI Analyst can no longer fail a turn into an error wall.** Live probes
  against production pinned the failure taxonomy (~75% of reasoning turns on the
  free Groq tier): HTTP 400 `tool_use_failed`, structured-output rejections, and
  rate-limit storms — all *model-shaped*. Three fixes, all regression-tested:
  a same-provider **model fallback chain** (configured model →
  `llama-3.3-70b-versatile` → `llama-3.1-8b-instant`, each with the full
  native→prompted→freeform attempt loop; a schema-invalid answer stays
  permanent per §11.6); a **never-raise hybrid** (when neither capability can
  answer, the turn ends in an honest, friendly `provider_unavailable`
  abstention with next steps — never the old "temporarily unavailable" text);
  and a **deterministic rescue** (an uncited LLM answer no longer dies as
  `ANALYST_NOT_GROUNDED` when the deterministic router can answer with real
  citations).
- **Command palette (Ctrl/⌘+K)** across every surface, with toasts, shimmer
  skeletons, delta chips and a client-side CSV export on Catalogue (with a
  local watchlist lens), Price Intelligence, and Opportunities.
- **Overview is now the command center**: quick-action tiles plus an
  "every surface, integrated" bento — all 14 destinations one click away, with
  live counts only where the same endpoints already provide real numbers.

## Recent hardening (v10.2)

- **Analyst small talk fixed end-to-end.** The server prompt used to instruct the
  model to answer greetings *"with status succeeded and no citations"* while the
  grounding validator rejects every citation-free succeeded answer — so "hello"
  died twice and surfaced as an error wall. Greetings now resolve on a
  deterministic fast path (zero tokens, honest `small_talk` abstention) and the
  prompt/validator contract agrees; pinned by regression tests.
- **Cross-site sign-out repaired.** Logout now deletes `mp_session`/`mp_csrf`
  with the *same* `SameSite=None; Secure` flags login set — Chrome and Safari
  refuse to delete a Secure cookie with a flag-mismatched header, which made
  sign-out look like a no-op on the live deployment.
- **Customer Voice save made visible.** Discovery previews were always savable
  server-side (verified live: discover → ingest → persisted), but the panel
  silently cleared after saving and only errored on a missing category scope
  *after* the click. Saving is now scope-gated with an inline hint and confirms
  with "✓ Saved N results to your evidence library".

Full release history: [`docs/history/`](docs/history) and the phase reports in
[`docs/`](docs).

## Repository layout

```
backend/          FastAPI service + worker + Alembic migrations (Python 3.12, uv)
  src/marketpulse/        api/ · application/ · domain/ · infrastructure/ · core/
  migrations/             0015 creates the runtime roles; grants are conditional
  tests/unit/             1,170+ hermetic tests · tests/integration/ live-PostgreSQL
frontend/         React + TypeScript SPA (Vite; TanStack Query; Tailwind)
  e2e/                    Playwright walkthrough gate
nexatech-store/   self-contained demo storefront (WooCommerce-style API)
docs/             architecture, data model, deployment, runbooks, ADRs, phase history
scripts/          local setup helpers (setup.ps1, start_demo.ps1, make_env_existing_roles.ps1)
render.yaml       one-command Render deployment (API + static frontend, free tier)
```
