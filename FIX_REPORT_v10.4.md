# Fix report v10.4 — deterministic is the default; Overview is the report

## Evidence first (production probe, 2026-12-16)

`scripts/probe_analyst.py` against `https://marketpulse-api-dv38.onrender.com`
after the v10.3 deploy:

| Question | Result | Latency | What happened |
| --- | --- | --- | --- |
| "How many products are in my catalogue?" | degraded abstention | 8.5 s | deterministic standby abstained (empty probe org) → LLM failed fast → friendly degraded answer |
| "Why did my prices shift…" | degraded abstention | 21.3 s | primary timed out (~20 s) → both fallbacks failed fast |
| "Compare my competitors and recommend actions." | degraded abstention | 21.3 s | same shape |
| "What insights do you see…?" | **succeeded** | 22.0 s | the same provider, same key, worked |

Plus the provider's own 2026 record (console.groq.com/docs/deprecations and
coverage of the free-tier cuts): **`llama-3.1-8b-instant` and
`llama-3.3-70b-versatile` were decommissioned on 2026-08-16** and moved behind
Enterprise access — both of the v10.3 chain's fallback IDs were dead on the
wire. The free/Developer tier now ships only `openai/gpt-oss-120b`,
`openai/gpt-oss-20b`, `qwen/qwen3.8-27b`, with 8,000 TPM / 1,000 RPD caps
(and tighter caps reported by some developers from 2026-12-14).

Conclusion: this is a PROVIDER problem, not a code bug. Per the owner's
directive — "if it is model problem make it only deterministic in a highly
professional way" — v10.4 makes the deterministic analyst the shipped default.

## Fix 1 — the master switch (`MP_ANALYST_LLM_ENABLED`, default `false`)

- `backend/src/marketpulse/config.py`: new `analyst_llm_enabled: bool = False`.
- `backend/src/marketpulse/api/deps.py`:
  - `_resolve_analyst_agent(..., llm_enabled=True)` — with the switch OFF the
    deterministic analyst serves EVERY turn, labeled honestly:
    "deterministic (LLM reasoning disabled by configuration)".
  - `get_analyst_service` passes `settings.analyst_llm_enabled`.
  - `get_insights_service` follows the same switch: page AI summaries use the
    deterministic templates when the capability is off (one consistent story).
- `backend/.env.example`: the switch ships active and OFF, with the exact
  re-enable recipe in the comment (`MP_ANALYST_LLM_ENABLED=true` + key).

What the user experiences now: every analyst answer is instant and cited from
stored evidence (catalogue, price history, competitors, feedback themes,
trends, opportunities, alerts, sources, monitoring, reports). No 20-second
waits, no provider errors, no "unavailable" anything. The AnalystPage banner
presents deterministic as the first-class mode it is — "Deterministic analyst ·
instant evidence-grounded answers" — not a "fallback".

The professional LLM path is preserved behind the flag: hybrid per-task
routing, the v10.3 never-raise guarantees, and the fallback chain — now
pointing at SURVIVING model IDs (`openai/gpt-oss-20b`, `qwen/qwen3.8-27b`).

## Fix 2 — Overview is the report, not a link directory

`frontend/src/features/overview/OverviewPage.tsx` (+ `styles/app.css` cleanup):

- REMOVED: the quick-action strip and the 14-tile surface bento (the owner's
  "too many links" call), and their now-dead CSS.
- KEPT: KPI row, platform-activity chart, source-health radial gauge, alert
  severity meters, competitor-register chart, data-freshness meters, top
  opportunities score bars, workspaces.
- ADDED (both fed by REAL tenant rows):
  - **Catalogue · price landscape** — histogram of recorded prices from
    `GET /api/v1/products` (first 100 rows, largest currency group, honest
    exclusion note; one currency per chart because a mixed-currency axis lies).
  - **Opportunities · score board** — top-8 factor scores from
    `GET /api/v1/opportunities`, with the "reproducible scores, not forecasts"
    note.
- Empty domains show an honest one-line "no data yet + how to fill it" — never
  a placeholder graphic.

## Tests

- New `backend/tests/unit/test_v104_deterministic_default.py` (7 tests):
  Settings default, template ships the switch off, resolver serves
  deterministic even with a key when disabled (and builds the hybrid when
  enabled), fallback IDs are the surviving ones (dead IDs pinned out),
  insights follow the switch both ways, describe() stays honest.
- `frontend/src/features/analyst/AnalystPage.test.tsx`: banner copy updated to
  the v10.4 deterministic-mode presentation.

## Verification (all green)

- backend: `uv run pytest -q` → **1191 passed**; `mypy` clean; `ruff` clean.
- frontend: `npx tsc -b` clean; `npx vitest run` → **107 passed**;
  `npm run build` succeeds.

## Render note

Nothing to configure — the switch defaults OFF in code, so the deployed
service becomes deterministic-only on the next deploy. To re-enable LLM
reasoning later: set `MP_ANALYST_LLM_ENABLED=true` in Render's environment
(the same Groq key stays as is).
