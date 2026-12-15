# MarketPulse AI — v10.2 Fix Bundle

Three production issues, root-caused against the LIVE deployment
(https://marketpulse-api-dv38.onrender.com), fixed surgically, and pinned by
regression tests. Nothing else was touched.

---

## Fix 1 — AI Analyst: greetings no longer look like errors

**Symptom (reproduced live):** asking the analyst "hello" returned
*"The AI Analyst could not produce a properly cited answer for this question,
so nothing was accepted…"* — an error-looking wall of text.

**Root cause (a contract contradiction inside the backend):** the server's own
system prompt told the model to answer greetings *"with status succeeded and no
citations"*, while the grounding validator rejects EVERY citation-free
`succeeded` answer. The model obeyed the prompt → the validator killed the turn
→ the corrective retry obeyed the same prompt → killed again → user saw the
failure text. The LLM itself was already working (live probe:
`mode: hybrid`, `openai/gpt-oss-120b` answered in ~10 s).

**Fix:**
- `domain/analyst.py`: new honest abstention reason `small_talk`.
- `infrastructure/llm/hybrid_agent.py`: a **greeting fast path** — pure
  greetings ("hello", "thanks", "who are you", …) answer instantly with a
  friendly capabilities reply: zero tokens, zero tool calls, no provider
  dependency, works even during a provider outage. Task-bearing questions
  ("hello, compare my competitors' prices") still route to the LLM.
- `infrastructure/llm/pydantic_ai_agent.py`: the system prompt now instructs
  greetings → `abstained` + `small_talk` (no tools, no citations), so the
  prompt and the validator finally agree.

**What you get:** relevant questions → deterministic instant lookups + accurate
cited LLM reasoning (unchanged hybrid behavior); pure greetings → a friendly
one-liner, never an error.

## Fix 2 — Sign-out now actually signs out (all browsers)

**Verified live:** the API correctly destroyed the session (logout → 204, replayed
old cookie → 401). The browser-side gap: login SETS `mp_session` /
`mp_csrf` with `SameSite=None; Secure` in production, but logout DELETED them
with Starlette's default `SameSite=lax`, no `Secure`. Chrome and Safari refuse to
delete a Secure cookie with a flag-mismatched header — so in those browsers the
session cookie survived sign-out even though the server had already revoked it.

**Fix:** `api/v1/routers/auth.py` — logout now emits deletion cookies with the
IDENTICAL flag set (`_clear_session_cookies`, mirroring `_set_session_cookies`).
Regression test asserts the exact flags for staging/production and local.

## Fix 3 — Customer Voice: saving is now visible (and works)

**Verified live end-to-end:** `POST /feedback/discover` returned 5 real payloads
(HackerNews + Google News; Reddit 403s Render's shared IP and DuckDuckGo hit the
8 s time budget — both keyless free providers, both honestly reported in the
provenance panel), `POST /feedback/ingest` created 2 items, and
`GET /feedback/items` listed them persisted. **The backend chain always worked.**

The UX trap: previews are review-only by design ("not yet saved"), and clicking
**Save** while on the "All categories" scope threw "Choose a category scope
first…" *after* the click. Fix in `frontend/src/components/DiscoverPanel.tsx`:
- the Save button is now scope-gated with an inline hint BEFORE you waste a click;
- after a successful save you see "✓ Saved N results to your evidence library —
  they now appear in the stored-evidence list below and survive reloads."
  (previously the panel silently cleared, which read as "nothing saved").

## Other pages — verified, untouched

Register/sign-in, `/auth/me`, org scoping, catalogue category create (correct
JSON-schema payloads), feedback discover/ingest/persistence, analyst
capabilities + ask, health endpoints: all probed live and passing. The remaining
surfaces (Overview, Reports, Monitoring, Notifications, Opportunities, Sources,
website/store integration) are guarded by the 1,170+ unit tests, 107 frontend
tests, the strict `tsc -b` build, and the Playwright e2e walkthrough — all green
in this bundle's CI run. **No working code was modified.**

## Version

`__version__` / `__build__` bumped to **10.2.0** — after you deploy, the first
line of proof is `GET /api/v1/health/live` → `"build":"v10.2.0"`.

## Deploy checklist (after `git push`)

1. Render auto-deploys both services (blueprint `autoDeploy: true`).
2. API Events → wait for **"Your service is live"**; confirm the boot log shows
   `v10.2.0`.
3. Frontend Events → confirm a new build ran (the DiscoverPanel change ships
   with the bundle).
4. Verify in the browser: sign out → sign in → sign out (must land on /login and
   stay out); ask the analyst "hello" (friendly reply); search Customer Voice
   WITH a category selected → Save → see the confirmation and the evidence count
   rise.
