# Phase 12 Report — AI Analyst, memory, provider adapters, guardrails

**Status: implemented and PROVEN on real infrastructure (embedded real PostgreSQL with
the production role topology + RLS, cross-tenant tested) + the frontend suite.**

> **v1 scope:** migration `0012`, the pure analyst domain (budgets, abstention,
> memory rules, the closed tool sets), the Tool Gateway (§11.4's ordered checks),
> twelve read tools over the existing repositories, the deterministic grounded
> analyst, the AnalystService pipeline (§11.2's ten steps), two real LLM provider
> adapters + a capability registry, the optional PydanticAI path, conversation/run
> persistence with RLS, workspace memories, eight API routes (the §14 contract +
> detail/capabilities/memory), and the §13.8 Analyst page.

## The exit gate, proven item by item

1. **"Agent answers catalogue/price/competitor questions with evidence"** — the
   deterministic analyst answers those question classes by calling the SAME
   gateway-guarded tools and citing the REAL stored rows; the live test asserts the
   citation's entity id equals the imported product's id and carries the observation
   timestamp (FR-073).
2. **"Prompt injection cannot expand tools or expose data"** — three layers, all
   tested: the domain's closed tool sets (`FORBIDDEN_TOOLS` can never join
   `ALLOWED_TOOLS`), the gateway's §11.4 order (unregistered/forbidden names →
   `TOOL_NOT_ALLOWED`, audited, nothing executed; unknown/oversized arguments
   refused; viewers denied; quota enforced; malformed outputs rejected), and the
   deterministic analyst's explicit injection refusal (`out_of_scope`) for
   SQL/URL/code/prompt-reveal/other-tenant asks. The PydanticAI system prompt
   carries the same rules; the framework is hidden behind `AnalystAgent` (§10.6).
3. **"Cross-tenant tests pass"** — the live vertical provisions TWO tenants:
   tenant B sees none of A's conversations, runs, or memories (RLS; `get_run`
   raises 404), and B asking about A's product gets an honest abstention, never
   the data.
4. **"LLM outage leaves core system operational"** (ADR-018) — ANY agent failure
   records an `unavailable` run (error class captured, `LLM_PROVIDER_UNAVAILABLE`
   semantics), the user sees "AI Analyst temporarily unavailable", and the live
   test then asserts the catalogue STILL serves rows in the same database.
5. **"Two provider adapters pass contract tests"** (FR-076) — `OpenAICompatibleProvider`
   and `AnthropicCompatibleProvider` are contract-tested against canned payloads
   (no network): identical `LLMResponse` shape, transient-vs-permanent failure
   classification (500/429/timeout → `ProviderUnavailable`; invalid JSON / wrong
   shape → `ProviderInvalidAnswer`, never retried), keyless construction refused.
   The capability registry states FACTS (streaming is `false` in this build — the
   registry caught lying about it and was fixed).

## What was built

- **`domain/analyst.py`** — budgets (max 8 tool calls / 200 rows / wall clock),
  `ALLOWED_TOOLS` (exactly §11.3's 12 read tools) vs `FORBIDDEN_TOOLS` (browse/SQL/
  python/shell/email — never callable), abstention vocabulary, citation shape, the
  §11.7 memory rules (key vocabulary, length caps, secret-looking content refused),
  the question guardrails, and the four row snapshots.
- **`application/services/tool_gateway.py`** — the injection boundary: identity →
  org scope (server-side only) → allowlist → role → argument bounds → quota →
  audit (every call/refusal lands in the audit trail) → output validation.
- **`infrastructure/db/analyst_tool_catalog.py`** — the twelve tools as tenant-scoped
  queries over the existing ORM models (the architecture tests FORCED this into
  infrastructure when my first draft violated the layering — the hierarchy holds).
- **`application/services/deterministic_analyst.py`** — the default agent: routes a
  question to ONE tool, composes the answer from returned rows with citations,
  confidence, freshness, and honest abstention; never free-text-generates facts.
- **`application/services/analyst.py`** — §11.2's ten steps with the grounding check
  before storage (a factual answer MUST cite; an abstention MUST carry a reason and
  MUST NOT claim confidence), the FR-075 run record, conversations, and memories.
- **`infrastructure/llm/`** — `StubProvider`, the two real adapters, the capability
  registry, and the optional `PydanticAIAnalyst` (pydantic-ai-slim as an optional
  dependency, version-tolerant model resolution, same gateway).
- **Migration 0012** — `conversations`, `conversation_messages`, `agent_runs`,
  `workspace_memories`; RLS + grants + §7.5 indexes. Additive only.
- **API** — §14's four verbatim + conversation detail + capabilities +
  memory list/update/delete. Viewer read-only; member+ writes; audited.
- **Frontend** — AnalystPage (§13.8): suggested questions, conversation list, ask
  box, cited answers with timestamps, abstention card, tool trail on the run,
  workspace-memory editor.

## Bugs the verification caught (all fixed before ship)

1. **FK ordering** in migration 0012 (messages before runs) — caught by review of
   my own splice; the table order is now conversations → agent_runs → messages →
   memories, and the migration chain applies cleanly to 0012.
2. **Layer violation** — the tool catalog originally lived in the application layer
   and imported SQLAlchemy + ORM models; the architecture tests refused it. Moved
   to `infrastructure/db/analyst_tool_catalog.py` (application keeps only the
   Protocol). The hierarchy the previous eleven phases built is intact.
3. **The capability registry lied** about streaming (`true` while the adapters
   refuse it) — now states facts; the contract tests pin it.
4. **The question-as-filter bug** — the deterministic analyst passed the whole raw
   question as the catalogue search term (zero rows, live test failed); listing
   tools now take no query from raw questions (only precise ids/names are
   extracted).
5. **Injection fell through to the generic clarification** — now an explicit
   `out_of_scope` refusal with the guardrail text, tested live.
6. **pydantic-ai v2 renamed `OpenAIModel` → `OpenAIChatModel`** — model resolution
   is now version-tolerant (mypy caught the drift against the installed version).
7. The usual mechanical pass: `dict` parameterization, `list`-method shadowing,
   line wraps, the jsdom `scrollIntoView` gap in the frontend test.

## Verification (all green, zero errors)

- `ruff check src tests` clean · `ruff format` clean · `mypy src` — **172 files, no
  issues**.
- Unit: **725 passed** (Phase 12 added 50: domain 7, gateway 10, service 11,
  provider contracts 14, API 8).
- Integration (real PostgreSQL, migration chain to 0012): **34 passed, 1 skipped**
  (the Redis probe; green on your Upstash). The Phase 12 vertical proves the five
  exit-gate clauses on real data, cross-tenant, under RLS.
- Doctor: **all 10 checks OK** at migration head `0012` ("database is at 0012 (head)").
- Frontend: **68 passed** (15 files), `tsc` clean, `eslint` clean.

## Honest limits (reported, not hidden)

- **Streaming answers are not implemented** (§13.8 lists it): v1 returns the
  complete answer + the run record; the registry says `streaming: false`; the UI
  shows a "Thinking…" state. SSE/polling fits the Phase 13 ops polish.
- **The four §11.3 write/workflow tools are deferred** (report drafts and alert-rule
  proposals belong with Phase 13; discovery/source-inspection requests stay owner
  flows in their pages). The gateway refuses their names regardless.
- **The LLM path is wired but optional**: without a provider key the deterministic
  analyst answers everything the tools can ground; the two real adapters are proven
  by contract tests against canned payloads, not live network calls (keys/cost/
  retention review per §11.6 happens before enabling them for real customers).
- **Conversation summaries** (§11.7's fourth memory layer) are not auto-generated in
  v1 — messages persist verbatim and only recent turns are loaded as bounded
  context; summaries arrive with the reports phase.
- **Tool quota is in-process** (per-org sliding window) — a deployment-wide rate
  limiter belongs to Phase 13's ops polish.
