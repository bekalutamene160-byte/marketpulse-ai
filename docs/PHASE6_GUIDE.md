# Phase 6 Guide — universal public website connector (upgrade from phase5-v2 to phase6-v1)

Everything below is single-line PowerShell, paste-safe (no multi-line blocks — that is what
corrupted the .env during Phase 4). Your `.env` survives unpacking and needs **NO changes**:
all Phase 6 settings have safe defaults (page budget 25, 3 for inspection, 1 MiB/page,
10 s timeout, 2 s per-domain pacing, 3 redirects).

```powershell
# 1) Unpack the new code over your folder and enter the backend
Expand-Archive "$env:USERPROFILE\Downloads\marketpulse-ai-phase6-v1.zip" "$env:USERPROFILE\Desktop\marketpulse-ai-p4" -Force
cd "$env:USERPROFILE\Desktop\marketpulse-ai-p4\marketpulse-ai\backend"

# 2) Verify the environment (the same doctor; it now expects migration head 0006)
uv run python scripts/check_setup.py

# 3) Apply the new migration (0005 -> 0006: web source lifecycle columns)
uv run alembic upgrade head
uv run python scripts/check_setup.py

# 4) The full unit suite (expect 428 passed, 24 deselected)
uv run pytest

# 5) The live suite against YOUR Neon + Upstash (expect 26 passed)
uv run pytest -m integration
```

## First web source (the UI path, or curl)

1. Open the app → **Sources** → register a public catalogue URL, e.g. `https://example.com/catalog`.
   It starts **pending** — nothing runs until you approve it.
2. **Inspect**: a bounded crawl (3 pages max, tight budgets) fetches the page through the
   SSRF/robots-checked fetcher and reports capabilities HONESTLY — `verified` only where
   structured data (JSON-LD) was actually seen, `not_verified` for heuristic hints,
   `unknown` when the page showed nothing. Forbidden destinations (internal/private/
   metadata addresses) block the source permanently; robots denials and network failures
   are reported without blocking.
3. **Approve**: pick the category the records validate against (required) and an optional
   cadence (hourly..weekly). Approved + cadence = the dispatcher sweep enqueues a durable
   `web.collect` run when the source is due; approved without cadence = sync only on demand.
4. **Sync now**: one durable run via `POST /api/v1/sources/{id}/sync` with an
   `Idempotency-Key` (202; the same key answers `duplicate: true`).
5. Watch the run in **Workflows**; after it completes, the source shows last-sync health,
   and every fetched page is stored as evidence (raw HTML never lives in relational rows).

## What changed since phase5-v2 (headline only)

- `backend/migrations/versions/0006_web_sources.py` (new migration).
- `backend/src/marketpulse/domain/web_collection.py` — policy + vocabularies + backoff math.
- `backend/src/marketpulse/infrastructure/connectors/` — `http_fetcher.py`,
  `html_extract.py`, `domain_rate_limiter.py`, `web_connector.py` (new); shared domain
  vocabulary moved OUT of the connectors into the domain module (import paths for
  `ExtractedProduct`/`ExtractedPage`/`TransientFetchError`/`failure_backoff_seconds`
  now come from `marketpulse.domain.web_collection`).
- `backend/src/marketpulse/application/ports/web_collection.py` (ports + protocols),
  `application/services/web_sources.py`, `application/services/web_collection.py` (new).
- `backend/src/marketpulse/api/v1/routers/sources.py` + `api/deps.py` (web lifecycle endpoints).
- `backend/src/marketpulse/worker/` — `web_collect` executor + dispatcher due sweep.
- `backend/tests/` — 119 new tests (policy, extraction, fetcher on a real local HTTP
  server, pacing, intake, collection, API, and the live vertical).
- `frontend/src/` — Sources page, api client additions, route + nav.
- `docs/adr/0027-stdlib-http-fetcher-and-html-parser.md` (new decision record).

## Rollback

The migration is additive (new columns, no destructive change): `uv run alembic downgrade 0005`
returns the schema to Phase 5; the Phase 6 code paths simply never trigger.
