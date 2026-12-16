# Fix report v10.3 — the analyst never fails a turn, every page gets the advanced layer

## Evidence first (production probes, 2026-12-15)

`scripts/probe_live.py` + `scripts/probe_analyst.py` against
`https://marketpulse-api-dv38.onrender.com` pinned the real failure modes:

| Question | Run status | `error_code` | What actually happened |
| --- | --- | --- | --- |
| "How many products are in my catalogue?" (lookup) | `unavailable` | `ProviderRejectedRequest` | Groq 400 in ~1.8 s, zero tool calls |
| "Why did my prices shift…?" (reasoning) | `failed` | `ANALYST_NOT_GROUNDED` | model answered twice with no citations, 30 s |
| "Compare my competitors and recommend actions." | `unavailable` | `RuntimeError` | structured-output rejection → freeform salvage also failed — **this produced the exact "The AI Analyst is temporarily unavailable (the configured LLM provider did not answer)" wall** |
| "What insights do you see in my workspace right now?" | `succeeded` | — | the same provider, same key, works sometimes |

Roughly 3 of 4 turns failed; every failure had `tool_calls = 0`, i.e. the
configured reasoning model (`openai/gpt-oss-120b` on Groq's free tier) fails
to call tools / emit schema-valid output on whole classes of turns. The
v10.2 fixes (greeting fast path, logout cookie flags, Customer Voice save UX)
were all verified LIVE and are untouched by this release.

## Fix 1 — same-provider model fallback chain

`backend/src/marketpulse/infrastructure/llm/pydantic_ai_agent.py`

- `PydanticAIAnalyst` now takes `fallback_models` and runs a **chain**:
  configured model → `llama-3.3-70b-versatile` → `llama-3.1-8b-instant`
  (same Groq key, same wire; `backend/src/marketpulse/api/deps.py` wires it).
- Each model gets the FULL bounded attempt loop (native structured output →
  prompted output → freeform capture, 429/413 backoffs, tool_use_failed
  salvage). A failed model is a routed event, not a dead turn.
- §11.6 is preserved: a schema-invalid answer (`ProviderInvalidAnswer`) is
  PERMANENT and is never retried on any model. The chain re-raises the LAST
  model's own error class so run records keep honest per-failure wording.

## Fix 2 — the hybrid never raises (no more error walls)

`backend/src/marketpulse/infrastructure/llm/hybrid_agent.py`

- When the LLM capability fails AND the deterministic standby cannot answer,
  the hybrid used to re-raise → the service produced the "temporarily
  unavailable" wall. It now returns an honest, user-friendly **degraded
  abstention**: plain-language cause ("the AI reasoning engine is briefly
  unavailable…"), the deterministic standby's own data context when present,
  and two concrete next steps (retry in a moment / ask a direct data
  question). Status `abstained`, reason `provider_unavailable` (new
  `AbstentionReason` value in `domain/analyst.py`), zero fabricated
  citations.

## Fix 3 — deterministic rescue for ungrounded LLM answers

`backend/src/marketpulse/application/services/analyst.py` (+ `api/deps.py`)

- New optional `rescue_agent` on `AnalystService` (the deterministic router).
  After the corrective retry still fails the grounding check, the rescue gets
  one shot: a cited deterministic answer is served with a limitations note;
  a rescue abstention is served honestly (its unblock hints are real
  workspace truth); a rescue failure keeps the new friendly
  next-steps failure text. `UNAVAILABLE_TEXT` itself was rewritten to be
  human, actionable, and honest.

## UI/UX layer (v10.3, additive only)

- `frontend/src/components/ui/Advanced.tsx` (new): command palette
  (Ctrl/⌘+K, keyboard-first, all 14 surfaces), toast stack (`pushToast`),
  real-data `Sparkline` (renders nothing without ≥2 points — never invented
  numbers), `DeltaBadge` (▲/▼ chips), shimmer `Skeleton`/`SkeletonCards`.
- `frontend/src/lib/export.ts` (new): `downloadCsv` — real rows, quoted
  cells, UTF-8 BOM, browser-side only.
- AppShell: palette + toasts mounted globally; "Search · Ctrl K" in the
  topbar and mobile bar.
- Overview: quick-action tiles (ask analyst / discover competitors /
  connect source / import catalogue / review alerts) + the "every surface,
  integrated" bento with live counts only from already-provided endpoints.
- Catalogue: watchlist stars (localStorage lens) + "Export CSV".
- Price Intelligence: ▲/▼ delta chips vs median + "Export CSV".
- Opportunities: "Export CSV" of the shortlist.
- Notifications: severity chip filter + "Mark all read" with an honest toast.
- `app.css`: v10.3 additive section (palette, toasts, kbd, quick-action
  tiles, surface bento, watchlist star; reduced-motion respected).

## Tests added / updated

- `backend/tests/unit/test_v103_analyst_persistence.py` (new, 9 tests):
  chain routing, permanence of invalid answers, exhausted-chain re-raise,
  hybrid never-raises (incl. context carry-over), service rescue (serves /
  abstains / explodes), and the end-to-end "provider outage on a reasoning
  question still answers" scenario.
- `test_v976_hybrid_analyst.py`: the old "error still propagates" gate now
  pins the new never-raise contract.
- `test_analyst_service.py` + `test_llm_providers.py`: adapted to the new
  failure copy and the `_resolve_model(model_name)` signature.

## Verification (all green)

- backend: `uv run pytest -q` → **1183 passed**; `mypy` clean; `ruff check`
  + `ruff format` clean.
- frontend: `npx tsc -b` clean; `npx vitest run` → **107 passed**;
  `npm run build` succeeds.

## No new environment variables

Nothing to configure on Render. The fallback models ride the SAME
`MP_LLM_API_KEY` / `MP_LLM_BASE_URL`; `MP_LLM_MODEL` stays whatever it is
(or unset for the shipped default).
