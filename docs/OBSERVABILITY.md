# Observability — MarketPulse AI

## Principles

- Dashboards that *explain*: every signal carries what it means and what to do (the `/ops/health-report` pattern).
- Source health is separate from platform health: a competitor site failing is data, not an outage.
- No secrets, tokens, or raw credentials in logs, alerts, or health payloads — ever.
- Uncertainty is exposed, never hidden (freshness states, degraded providers, skipped deliveries).

## Signals

| Signal | Where | Notes |
|---|---|---|
| Liveness / readiness | `GET /api/v1/health/live`, `/health/ready` | Readiness checks DB + essential config; no internal exception detail in responses |
| Platform snapshot | `GET /api/v1/ops/overview` (Monitoring page) | Outbox backlog, run counters by status, scheduler lease freshness (worker heartbeat), source fleet state |
| Plain-language health report | `GET /api/v1/ops/health-report` | Every check: status + what_it_means + what_to_do |
| **Research provider health** | `GET /api/v1/ops/provider-health` (v9.4.3) | Per provider: attempts, success rate, last success/failure, failure category (timeout / blocked / unreachable / parse_error), state ok/degraded/failing |
| Usage | `GET /api/v1/usage/summary` | Today's agent runs, workflows, collections, reports + analyst quota |
| Business overview | `GET /api/v1/overview` (v9.4.3) | Counts + freshness states per surface (§13.2 dashboard) |
| Audit journal | `audit_events` table, hash-chained | Every material action (who/what/when), queryable via API |
| Structured logs | JSON lines, request ids | Correlate an API request → outbox event → worker step via request id / run id |

## Freshness model (§9.5)

Every surface reports `fresh` / `aging` / `stale` / `empty` against per-surface windows (e.g. observations 48 h, trends 7 d). "Yesterday's price" is never labeled live; a failed check reports `failed`, not stale-zero.

## Worker & queue

- Workflow runs are PostgreSQL-canonical (status, attempts, lease, step outputs) — the Redis/Dramatiq queue is transport only.
- Worker heartbeat = scheduler lease freshness; a stale lease shows on the Monitoring page.
- Retries are DB-driven with exponential backoff + jitter; permanent errors never retry (stable error codes, blueprint §18.2).
- The transactional outbox keeps a pending row until publish succeeds; the dispatcher loop is lease-protected against duplicates, and the worker claim guard makes duplicate delivery a no-op.

## Tracing (design status)

ADR-0013 targets OpenTelemetry spans across API → outbox → worker → tool calls. What ships today: structured JSON logs with request ids that thread the same journey, and the audit journal as the durable trace of decisions. Full OTel export is a documented deployment-side enhancement; no fake traces are emitted.

## Failure honesty examples

- Email unconfigured → delivery recorded *skipped* with `ALERT_EMAIL_UNCONFIGURED` (never "sent").
- Discovery provider blocked → noted per provider, others still answer, provider-health shows the category.
- LLM absent → deterministic analyst answers with citations (ADR-0018), capabilities endpoint reports the real provider (`stub`).
