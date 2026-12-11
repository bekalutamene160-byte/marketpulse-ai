# MarketPulse AI

**A production-grade market-intelligence platform for electronics retailers:**
connect your storefront and competitor websites, collect real price/availability
observations, analyze global trends and public customer voice, and get answers
from an AI analyst that is grounded in cited, permission-checked workspace data.

Built as a single coherent system — not a demo — with row-level multi-tenancy,
an auditable agent tool gateway, evidence retention, and an honest-answers
contract enforced by tests (1,150+ backend tests, live-PostgreSQL integration
suite included).

---

## What it does

| Surface | Capability |
| --- | --- |
| **Overview** | Live business snapshot: products, competitors, observations, alerts, source health, per-surface freshness |
| **Catalogue** | Versioned category schemas; product identity keys; central validated import path (CSV, API, web, webhook) |
| **Local Competitors** | Registration, verified web inspection, discovery pipeline with owner-approved candidate queue |
| **Price Intelligence** | Comparable-set construction, position bands, price history — never mixes incomparable currencies/units |
| **Global Trends** | Free providers (GDELT, Google News RSS, Wikipedia); strict measure/unit honesty (no "interest ≠ sales" masquerade) |
| **Customer Voice** | Ingest + discovery of public feedback, privacy-filtered storage, deterministic theme extraction |
| **Product Opportunities** | Reproducible, explainable scoring over signals + voice + price position |
| **Sources & Website Integration** | WooCommerce-style API stores and public website sources: connect → inspect → approve → collect, with bounded probes, SSRF protection, and evidence capture |
| **Monitoring** | Ops overview, workflow runs, scheduler leases, audit history, usage/quota tracking |
| **AI Analyst** | Hybrid agent: deterministic instant lookups + LLM reasoning over gateway-guarded tools; every claim cited or explicitly abstained |

The demonstration workspace is **NexaTech**, a fictional electronics retailer.
The platform is built around configurable retailers, markets, currencies, and
product categories; NexaTech is sample data, not a claim of live market coverage.

## Architecture

```
┌────────────────┐   HTTPS + session cookies   ┌─────────────────────────┐
│ React + Vite   │ ───────────────────────────▶│ FastAPI (marketpulse)   │
│ (static site)  │      /api/v1 (OpenAPI)      │  - tenant context + RLS │
└────────────────┘                             │  - tool gateway (audit) │
                                               │  - analyst (hybrid AI)  │
      ┌───────────────────────────────────────▶│  - workflows engine     │
      │            webhooks (signed)           └───────────┬─────────────┘
      │                                                    │ outbox
┌─────┴──────────┐                              ┌──────────▼─────────────┐
│ WooCommerce-   │                              │ Worker (thread mode:   │
│ style stores   │◀── bounded API probes ───────│ no broker; PostgreSQL- │
│ + public sites │                              │ driven outbox/leases)  │
└────────────────┘                              └──────────┬─────────────┘
                                                           │
                                                ┌──────────▼─────────────┐
                                                │ PostgreSQL             │
                                                │ organizations/         │
                                                │ products/observations/ │
                                                │ workflows/audit/...    │
                                                └────────────────────────┘
```

**Grounding contract (the important part).** The AI analyst cannot browse
arbitrary URLs or invent facts: every tool call passes a gateway with a domain
allowlist and audit trail; every answer is validated against citations that
resolve to records the tools actually returned; otherwise it abstains with a
reason. When an LLM provider is configured the agent routes per question
(instant deterministic lookups, LLM reasoning for analysis), and a provider
outage degrades to the deterministic capability with the handoff recorded in
the run — never a dead turn.

## Repository layout

```
backend/      FastAPI service + worker + Alembic migrations (Python 3.12, uv)
frontend/     React + TypeScript SPA (Vite; TanStack Query; Tailwind)
nexatech-store/  self-contained demo storefront (WooCommerce-style API) for end-to-end demos
docs/         architecture, data model, deployment, runbooks, ADRs, phase history
docs/history/ release and delivery notes from earlier versions
scripts/      local setup helpers
render.yaml   one-command Render deployment (API + worker + static frontend)
```

## Quickstart (local)

Windows demo (local PostgreSQL, no cloud accounts needed):

```powershell
.\setup.ps1          # one-time: deps, local DB, generated secrets
.\start_demo.ps1     # API + worker + frontend + demo store, capability banner included
```

Linux/macOS development:

```bash
cd backend
uv sync --extra localdb
python scripts/db/local_postgres.py start --env   # embedded PostgreSQL
uv run python scripts/e2e_create_schema.py        # or: uv run alembic upgrade head
uv run uvicorn marketpulse.main:create_app --factory --reload
cd ../frontend && npm ci && npm run dev
```

Then open the frontend (Vite prints the URL) and register your owner account.

## Quality gates

```bash
cd backend  && uv run pytest -q                  # 1,150+ tests (incl. live-PostgreSQL integration)
cd backend  && uv run ruff check src tests       # lint: zero warnings
cd frontend && npm run build && npx vitest run   # type-checked build + 107 tests
```

## Configuration

Every setting is an `MP_*` environment variable (see
[`backend/.env.example`](backend/.env.example) for the full annotated reference):

| Variable | Purpose |
| --- | --- |
| `MP_ENVIRONMENT` | `development` / `staging` / `production` (production disables dev conveniences and refuses wildcard CORS) |
| `MP_DATABASE_URL` | Application-role pooled connection (row-level security scoped) |
| `MP_DATABASE_PROVISION_URL` / `MP_DATABASE_WEBHOOK_URL` | Narrow-role connections for signup and webhook signature lookups |
| `MP_DATABASE_DIRECT_URL` | Owner role, migrations only |
| `MP_AUTO_MIGRATE` | `true` = run `alembic upgrade head` once at boot before serving (Render blueprint sets it on the API service) |
| `MP_CREDENTIALS_KEY` | Fernet key encrypting stored store credentials at rest |
| `MP_CORS_ORIGINS` | JSON array of allowed frontend origins |
| `MP_LLM_PROVIDER` / `MP_LLM_API_KEY` | `auto` + key activates the LLM reasoning capability (Groq-compatible by default) |
| `MP_EVIDENCE_DIR` | Where uploaded/collected evidence bytes are stored (persistent disk on Render) |
| `MP_REDIS_URL` | Optional: leave unset for thread-mode worker (no broker) |

## Deploying to Render

`render.yaml` is a complete Blueprint for the **$0 free tier**: one **static
frontend** + **one web service** that runs the API *and* the thread-mode
worker in-process (`MP_WORKER_INPROCESS=true` — Render Free has no separate
worker product; the PostgreSQL outbox/leases keep job semantics identical).
No persistent disks: evidence metadata lives in PostgreSQL; raw bytes are
ephemeral unless you configure S3-compatible storage (Cloudflare R2 works).

1. Push this repository to GitHub.
2. In Render: **New → Blueprint** → select the repo.
3. Fill the `sync: false` variables when prompted (see
   [`docs/DEPLOY_RENDER.md`](docs/DEPLOY_RENDER.md) for meanings and guardrails):
   your PostgreSQL URLs (Supabase free tier recommended), a generated `MP_CREDENTIALS_KEY`,
   `MP_CORS_ORIGINS`, `MP_PUBLIC_BASE_URL`, and optionally `MP_LLM_API_KEY`.
4. Apply the blueprint — the API migrates the schema on first boot
   (`MP_AUTO_MIGRATE=true`), then serves with the in-process worker running;
   the frontend builds with `VITE_API_BASE_URL` pointing at the API URL.
5. Health check: `GET /api/v1/health/live`, then sign up your first owner
   account and connect the demo store (`nexatech-store/`) or a real one.

Full runbook — including the Supabase setup (roles + pooled/direct URL
mapping), evidence storage sizing and scaling out to Redis/dramatiq:
[`docs/DEPLOY_RENDER.md`](docs/DEPLOY_RENDER.md).

**Known demonstration limitations (stated honestly):** the free web service
sleeps after inactivity (first visitors pay a cold start) and background jobs
pause while it sleeps; evidence bytes are ephemeral unless S3 storage is
configured; there is no guaranteed uptime — this is a portfolio demonstration,
not a production SaaS launch.

## Security model (summary)

- Row-level multi-tenancy enforced in PostgreSQL; every session is tenant-scoped.
- Store credentials encrypted at rest (`MP_CREDENTIALS_KEY`); plaintext never persisted or logged.
- Outbound collection: scheme/host/IP policy (SSRF-safe), bounded pages/bytes/time, redirect-hop re-validation.
- Webhooks: HMAC-signed, replay-protected, topic allowlist, narrow-role DB lookups.
- Agent: closed tool allowlist, gateway-audited calls, citation-or-abstain answers, no arbitrary fetches.
- Sessions: HttpOnly cookies + CSRF echo; no tokens in localStorage; secrets never committed (`.env` ignored; `.env.example` is the template).

Deeper detail: [`docs/SECURITY.md`](docs/SECURITY.md), [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md), [`docs/DATA_MODEL.md`](docs/DATA_MODEL.md), and the ADRs in [`docs/adr/`](docs/adr/).
#   m a r k e t p u l s e - a i  
 