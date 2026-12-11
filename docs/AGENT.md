# Agent — the Market Intelligence Agent

## Architecture (ADR-0007: single agent)

One central **Market Intelligence Agent** serves every workspace question. There are no agent swarms, no planner/critic pairs — specialized deterministic services own the numbers (ADR-0009), and the agent coordinates them and explains their evidence.

```
User question
  → AnalystService (application)
      → ToolGateway  (10 ordered checks: allowlist, tenant scope, argument
                      schema, quotas, row caps, audit … every call, no bypass)
          → tool catalogue (22 read tools + create_report_draft)
      → provider adapter
          • PydanticAI (real LLM)   — budgets, structured output validation,
                                      server-resolved citations
          • DeterministicAnalyst    — keyword-routed, citation-first fallback
                                      (no LLM required; ADR-0018)
  → answer + citations + run record (persisted, audited, rate-limited)
```

## Tool catalogue

Read tools: `get_workspace_context`, `get_dashboard_overview`, `list_connected_sources`, `list_monitoring_runs`, `list_reports`, `get_report_details`, `search_catalogue`, `get_product_history`, `compare_product_prices`, `analyze_competitor`, `list_competitors`, `get_discovery_candidates`, `get_source_health`, `analyze_customer_feedback`, `search_global_trends`, `calculate_opportunities`, `get_opportunity_details`, `get_recent_alerts`, plus the keyless public-research tools `search_web`, `search_complaints`, `search_trend_news`.

Write tools (exactly one): `create_report_draft` — a reversible draft row the owner can delete; usable only when the user explicitly asks for report creation.

**Forbidden, never registered:** `browse_any_url`, `execute_sql`, `run_python`, `shell`, `send_any_email`.

Parity is enforced by tests: the domain allowlist, the SQL catalogue's handler registry, and the LLM-visible `LLM_TOOL_SPECS` must match exactly.

## Grounding rules

1. Every factual answer carries citations resolved **server-side** from gateway-approved tool results; model-generated URLs and arbitrary record IDs are not trusted.
2. Numeric confidence is accepted only when it matches a confidence value in a cited tool row.
3. No evidence → honest abstention with a reason (`no_evidence`, `ambiguous_question`, …), never invention.
4. Public-search results are labeled discovery leads, never proof of local demand or sales.
5. Injection attempts are refused (explicit patterns + the gateway as the real boundary); canary tokens never appear in answers (24 injection eval cases verify this).

## Budgets and limits

- Per-turn tool-call budget and wall-clock limit; PydanticAI-native request, tool-call, and 2,500-token output caps.
- Tool Gateway per-tool quotas and row caps.
- Analyst rate limit per org+user (`MP_ANALYST_RATE_LIMIT_ATTEMPTS`/window) and daily quota.

## Memory

Workspace memory (key ≤64 chars, content ≤2,000 chars, audited) is read via a tool like everything else; secret-like values are refused by validation. Poisoned memory cannot hijack answers (memory eval cases).

## Streaming (§13.8)

`POST /api/v1/analyst/conversations/{id}/messages/stream` streams the completed, persisted answer over SSE (honest presentation streaming). True token-by-token provider streaming is a documented future enhancement — the capability registry reports `streaming=false` rather than pretending.

## Evaluations

109 reviewed golden cases (24 injection, 21 abstention, 34 grounded, 19 tool-use, 11 scope-guard) run against a live API by `backend/scripts/evals/run_analyst_evals.py`; the report records the provider it applies to. See `docs/EVALUATIONS.md`.
