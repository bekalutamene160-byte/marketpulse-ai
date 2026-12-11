# MarketPulse AI — current architecture

**Current build:** v9.4.2  
**Status:** development/release candidate; not production-certified.

This document describes the architecture currently represented in the repository. The detailed product requirements and long-term roadmap remain in [`MARKETPULSE_AI_SYSTEM_DESIGN.md`](../MARKETPULSE_AI_SYSTEM_DESIGN.md). Release blockers are tracked in [`PRODUCTION_READINESS_REMAINING.md`](PRODUCTION_READINESS_REMAINING.md).

## 1. System boundaries

MarketPulse has one retailer workspace per tenant and one **Market Intelligence Agent**. Competitor analysis, customer-feedback analysis, trend analysis, product matching, price intelligence, and opportunity scoring are services/tools used by that agent; they are not separate agents.

```text
React + TypeScript dashboard
        │ HTTPS / JSON / SSE
        ▼
FastAPI API ──────────────── Auth / session / tenant context / audit
        │
        ├── Application services and ports
        │       ├── Competitor lifecycle and discovery
        │       ├── Catalogue / imports / source ingestion
        │       ├── Product matching and price intelligence
        │       ├── Customer Voice theme derivation
        │       ├── Global trend ingestion
        │       ├── Deterministic opportunity scoring
        │       ├── Reports / alerts / monitoring
        │       └── Analyst service and Tool Gateway
        │
        ├── PostgreSQL + SQLAlchemy + Alembic + RLS
        │
        └── Redis job transport ── Dramatiq worker
                                  ├── scheduled collection
                                  ├── imports / reconciliation
                                  ├── source health and retries
                                  └── alert evaluation / dispatch

External boundary: permitted public web/news/forum sources and retailer APIs
```

PostgreSQL is the system of record. Redis transports jobs; it does not store business state. API request handling and background collection run in separate processes.

## 2. Backend layering

```text
backend/src/marketpulse/
  domain/          Pure domain rules, value objects, enums, policies
  application/     Use cases, service orchestration, repository/tool ports
  infrastructure/  SQLAlchemy repositories, public discovery, LLM and queue adapters
  api/             FastAPI routers, schemas, dependencies, middleware
  worker/          Dramatiq broker, task entrypoints and worker composition
  core/            Cross-cutting configuration, logging, security, tenancy and errors
  config.py        Typed and validated runtime settings
  main.py          API composition root

backend/migrations/  Alembic migrations and database role/RLS changes
```

Dependency direction is `API/worker → application → domain`. Infrastructure implements application ports. Domain and application code must not import FastAPI, SQLAlchemy ORM models, or vendor SDKs. Architecture tests enforce the inner-layer import boundary.

## 3. Tenant isolation and persistence

- Authenticated session/Bearer credentials are resolved server-side into a tenant context.
- Tenant-scoped repository queries include explicit organization predicates.
- PostgreSQL row-level security provides a second tenant boundary using transaction-local tenant context.
- Production configuration requires distinct least-privilege runtime roles for application, provisioning, and webhook lookup paths.
- Historical product observations are append-only records; new observations do not erase earlier prices or availability text.
- Source URLs, collection timestamps, currency, market/geography, matching status, evidence metadata, and run history are retained where the relevant ingestion path provides them.

The local evidence adapter currently writes to the local filesystem. A production S3-compatible adapter, retention policy, and multi-instance recovery plan remain release work.

## 4. Local and global intelligence

### Local market layer

The local layer works with configured retailer-owned catalogue data and registered competitors. Competitor discovery creates candidates; owner verification and approval are separate lifecycle steps. Product-level comparisons require collected observations, compatible currencies/variants, and a sufficiently reliable product match.

A verified competitor website does not imply that its entire catalogue has been collected. A visible stock label is not a warehouse quantity. Missing scraped data is not proof that a competitor does not sell a product.

### Global intelligence layer

Global trend ingestion preserves the source's measure and unit. For example, relative search interest and weekly news-article coverage must not be compared as if they were the same metric. The system stores geography, period, source, methodology, limitations, and sample metadata when supplied.

Customer Voice stores permitted public feedback evidence and derives themes from linked records. The current theme extractor is deterministic keyword/lexicon matching. It does not produce representative survey statistics or prove local customer demand.

## 5. Market Intelligence Agent

The Analyst service owns conversation state, run history, evidence citations, abstention, and execution metadata. Every tool call passes through the Tool Gateway, which checks:

1. authenticated tenant context;
2. registered/allowlisted tool name;
3. role authorization;
4. argument schema and size bounds;
5. row and execution budgets;
6. rate/quota limits;
7. audit logging;
8. output schema and provenance expectations.

The tool catalogue exposes read-only workspace operations and public discovery operations. Report creation is a separate bounded internal action. The agent cannot execute arbitrary SQL/Python/shell, access another tenant, send arbitrary email, or browse arbitrary user-supplied URLs.

### Deterministic mode

When no LLM provider is configured, the Analyst uses deterministic keyword routing and approved tools. It can retrieve saved catalogue, competitor, source-health, feedback-theme, trend, opportunity, and alert records. It asks for clarification when a product or competitor cannot be identified safely. It is not a general-purpose language model.

### LLM mode

When configured, PydanticAI calls an OpenAI-compatible provider with structured output and approved tool definitions. The LLM interprets the question and synthesizes tool results; the Tool Gateway remains the security boundary. The Analyst service rejects ungrounded factual answers and allows one corrective retry before recording an honest failed run.

The LLM is optional. Deterministic calculations, persistence, monitoring, and evidence capture must continue when the provider is unavailable.

## 6. Evidence briefs and reporting

Competitors, Global Trends, and Customer Voice pages create deterministic summaries from saved page data. These briefs and their Markdown exports are intentionally separate from raw evidence. They include counts, coverage, findings that can be calculated from the loaded records, limitations, and original source links.

The page-level brief does not fetch every source page and is not an LLM-generated deep-research report. A claim requiring unavailable source content is not generated. Users can inspect the underlying saved records and follow the original citations.

The Reports workspace uses the backend report service for evidence-backed report drafts. Export formats and report types are bounded by the current report service; PDF export remains unimplemented.

## 7. Frontend structure

```text
frontend/src/
  app/           Router, protected shell, providers, connection state
  components/    Shared UI, research cards, source links, charts
  features/      Overview, catalogue, imports, sources, competitors, trends,
                 customer voice, price intelligence, opportunities, analyst,
                 reports, notifications, monitoring, members, status
  lib/           API client, query helpers, CSV/Markdown export, utilities
  styles/        Design tokens and application styles
```

TanStack Query owns server-state fetching and invalidation. Pages must distinguish loading, empty, and failed requests; an API error must not be rendered as a valid empty result. External links are validated and opened with `noopener noreferrer`.

## 8. Collection and external-source policy

Public search/news/forum providers are discovery sources, not authoritative records of retail sales. Provider chains are bounded and merged with provenance. Page collection uses the shared public HTTP policy layer. Respect robots directives, source terms, request intervals, access restrictions, and privacy requirements. Do not bypass logins, CAPTCHAs, or anti-bot protections. If automated collection is blocked, use manual entry or CSV import rather than bypassing access controls.

## 9. Current deployment gaps

The repository is not yet certified for public production data. The remaining work includes live restricted-role migration verification, S3-compatible evidence storage, distributed rate limiting, isolated browser-worker topology, production deployment manifests, OpenTelemetry coverage, email/account lifecycle, durable scheduling/recovery proof, backup/restore, real competitor collection proof, two permitted Customer Voice source types, expanded Analyst evaluation, complete frontend release gates, and load testing.

See [`PRODUCTION_READINESS_REMAINING.md`](PRODUCTION_READINESS_REMAINING.md) for the release decision checklist.
