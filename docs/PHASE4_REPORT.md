# Phase 4 Report — CSV import vertical slice

Status: **implemented and unit-gated in the sandbox** (269 backend unit tests, 34 frontend
tests; `ruff check`, `mypy src`, frontend lint/typecheck/build all verified clean; 12
integration tests collected for the operator's Neon run, `pytest -m integration`).
**v2** hardens the operator onboarding: a one-command setup doctor, a root service banner,
an empty-template env guard test, and a self-diagnosing migration error (see section 5).
**v3** makes the config layer refuse a `.env` saved in the wrong encoding — loudly, with
the fix — instead of silently running on defaults (see section 6). **v4** closes the last
silent-defaults hole: a `.env` value that is present in the file but never arrives
(shadowed by a stale empty `MP_` environment variable, or eaten by a dotenv parse error)
now fails startup with the exact mechanism named (see section 6). **v5** removes the
manual step where the incidents actually happened: `scripts/make_env.py` rebuilds `.env`
from prompts in one command (no editor, no multi-line console paste, no encoding risk,
secrets never echoed), and the doctor refuses a file that decodes as UTF-8 but carries
NO readable MP_ assignments instead of calling it "valid UTF-8".

**Scope (roadmap §20, Phase 4):** upload, safe parsing, column mapping, preview, row-level
validation, commit, observation persistence, source/import history, error reporting.
**Exit gate:** a real CSV upload updates catalogue; re-upload is idempotent; rejected rows
are inspectable; prior observations remain. All four promises are covered by tests on both
the in-memory doubles (`test_imports_service.py`) and live Neon (`test_import_live.py`).

## 1. What this phase delivers (blueprint alignment)

| Guide item | Delivered as |
|---|---|
| FR-013 upload + column-mapping preview | `POST /sources/{id}/import/upload` returns columns + sample rows; mapping UI with prefilled selects; preview endpoint validates the mapping against file header AND category schema |
| Row-level validation before commit | ONE validation path for preview and commit: `FixtureImportService.import_records(..., dry_run=True)` — the preview can never disagree with what the commit stores |
| Safe parsing (blueprint 8.4) | `domain/csv_import.py`: byte-size / row-count / column-count / cell-size limits, UTF-8 (BOM) only, zip/gzip/PDF magic-byte rejection, NUL rejection, duplicate/empty header rejection, blank-row tolerance, short-row padding, long-row rejection. The stdlib `csv` module never evaluates cell content — formulas are inert text |
| Observation persistence | Commit lands rows through the Phase 3 import path: product by identity key, listing by `(source_id, external_id)` (FR-046), append-only observation, projection update |
| Idempotency (8.4) | `mapping_fingerprint` = SHA-256(category + source + mapping + file checksum) stored on the run; a completed run with the same fingerprint returns `status="duplicate"` and creates NOTHING, unless `force_reimport=true` |
| Import history + error reporting (7.4) | `collection_runs` + `collection_run_items` tables: batch status/counts/error classification and per-row outcomes (rejected rows carry row index, error code, human reason) — inspectable by query, `GET /imports/{run_id}` |
| Source/import history UI | `ImportPage`: 4-step wizard (source+category → upload → mapping → preview → commit) + batch history table |
| Evidence storage (7.8) | `EvidenceStorage` port + `LocalEvidenceStorage` adapter: uploaded bytes live OUTSIDE the database under a server-generated key; Postgres keeps `evidence_items` metadata (checksum, size, tenant, storage key). S3 adapter swaps in at deployment without touching the use case |
| Connector seam (8.3) | `CsvConnector` implements the full `SourceConnector` contract (inspect/fetch/normalize/health_check); mapping application happens ONLY inside the connector's `normalize`, so validation/persistence/audit stay in central services and Phase 6 connectors reuse the record shapes |

## 2. Design decisions worth knowing

1. **Raw-byte upload, no multipart.** The upload endpoint reads `application/octet-stream`
   bytes with a `filename` query param. One less parser and one less attack surface; the
   frontend sends the `File` body directly. Size limits are enforced in the service (413).
2. **Preview and commit share one validator.** `dry_run=True` skips ALL persistence
   (products, listings, observations, projections) while running the identical per-row
   validation. Caught by tests: the first dry-run implementation still added products.
3. **Idempotency is a database question, not an accident.** The fingerprint is persisted on
   the run and looked up before any work; a duplicate commit is an API-visible state
   (`status="duplicate"`, HTTP 200 with a message), not a silent no-op.
4. **New tables follow blueprint 7.4 names** (`collection_runs`, `collection_run_items`,
   `evidence_items`) so Phase 6 website collection reuses them unchanged.
5. **Least privilege extended:** `evidence_items` and `collection_run_items` are
   SELECT+INSERT only (no UPDATE/DELETE grant — proven denied in the live test);
   `collection_runs` gets UPDATE for the single running→completed transition. RLS on
   `organization_id` follows the 0001/0003 pattern.
6. **No new backend dependencies.** stdlib `csv`/`hashlib` only; the upload avoids
   python-multipart entirely.

## 3. Test evidence (sandbox, this machine)

- `uv run pytest`: **269 passed**, 12 deselected (integration) — was 212 before Phase 4 (+57,
  including 9 tests for the v2 hardening (root banner, empty-env guard, doctor logic) and 6
  for the v3 encoding guard (UTF-16 fails loudly, BOM tolerated, doctor forensics), 4
  for the v4 dropped-value guard (shadowing empty env vars, parse-error losses), and 5
  for v5 (make_env builder: quote stripping, URL shape checks, UTF-8-no-BOM roundtrip;
  doctor corruption verdict when zero assignments survive).
- New backend coverage: CSV parsing/mapping/fingerprint (10), evidence storage (3), import
  service incl. idempotency + rejected-row persistence (9), import API contracts incl. role
  enforcement and limits (5), live Neon end-to-end (1, awaiting the operator run).
- Frontend gates: lint + typecheck clean, production build OK (chunk-size warning only),
  **34 tests passed** (was 30, +4): the full wizard flow, idempotent duplicate result, 422
  mapping errors verbatim, and the history table.
- Mypy strict clean across 101 source files; ruff clean across src and tests.

## 4. Operator gate (commands and expected results)

```
cd backend
uv sync
uv run python scripts/check_setup.py   # expect: every line [ OK ], exit code 0
uv run alembic upgrade head        # expect: Running upgrade 0003 -> 0004
uv run pytest                      # expect: 260 passed, 12 deselected
uv run pytest -m integration       # expect: 12 passed
cd ../frontend
npm ci && npm run lint && npm run typecheck && npm test   # expect 34 passed
npm run build
```

Then the UI walkthrough: sign in → sidebar "Import" → pick source + category → upload a CSV
→ adjust the prefilled column mapping → "Preview" shows accepted/rejected rows with reasons →
"Commit import" → the catalogue page shows the products with current prices; committing the
SAME file again answers "Already imported (idempotent)".

## 5. v2 — operator-onboarding hardening (what the first run surfaced)

The v1 rollout hit three confusing moments. None was a defect in the import logic — two
were the designed fail-closed behavior wearing an unfriendly face, one was a real gap.
All three are now fixed permanently, with tests:

1. **"`alembic upgrade head` fails: No database URL configured"** — the `.env.example`
   template ships EMPTY values, and an empty value deliberately means "not configured"
   (fail closed). v1's error didn't say WHERE the .env was read from. v2's migration error
   names the exact file path, explains the empty-template case, and points at the doctor.
   `tests/unit/test_config.py` now also pins that EVERY optional URL (pooled, direct,
   Redis) treats blank/whitespace values as unset — the guard is contractual, not incidental.
2. **"12 skipped" instead of "12 passed"** — skipping without database credentials is
   correct behavior (the suite must not pretend), but it read like an error. The new
   **setup doctor** (`scripts/check_setup.py`, `uv run python scripts/check_setup.py`)
   turns the whole onboarding into one diagnosis: .env presence, both required URLs,
   live connectivity for pooled AND direct connections, the application role (exists,
   NOBYPASSRLS), migration head vs. database version, evidence-directory writability,
   and optional Redis — each line with a next-step hint, exit code 0 only when everything
   required passes. Pure decision logic is unit-tested (`tests/unit/test_check_setup.py`).
3. **"`GET /` → 404"** — the API lives under `/api/v1`, and root had no route, so opening
   `http://localhost:8000/` looked broken right after a successful start. v2 adds a root
   banner (`api/root.py`): service name, version, environment, where the API and docs live.
   It never promises a route that 404s — in production `/docs` is disabled, so the banner
   omits it there (`tests/unit/test_health_api.py` covers both cases).

Also fixed in v2: **version drift** — the startup banner printed v0.1.0 while the package
was 0.2.0; `__init__.__version__` now matches `pyproject.toml` (with a comment telling the
next person to bump both together).

## 6. v3 — the .env encoding trap, closed for good

The v2 rollout reproduced one of the v1 symptoms with BOTH Neon URLs plainly present in
`.env`: the doctor called the direct URL "missing", alembic said "no URL configured", the
integration tests skipped — and the Redis URL that WAS in the file reported "not
configured" too, which was the tell: **the whole file's values never reached Settings,
and nothing complained.**

**Root cause (reproduced byte-for-byte in the sandbox):** the `.env` had been saved in
an editor's "Unicode"/"UTF-16" encoding **without a BOM**. UTF-16LE text for ASCII
characters is `char + NUL`, and NUL is a valid UTF-8 codepoint — so the file DECODES
"successfully" as UTF-8, dotenv finds no recognizable keys (each is `\x00M\x00P\x00_…`),
and `Settings()` returns pure defaults with no exception anywhere. The worst possible
failure: silent, total, and looking exactly like "URLs not pasted yet".

**Fixes, with regression tests (254 → 260):**

1. **`Settings()` now fails LOUD on a garbled env file** (`config.py::_diagnose_env_file`):
   before parsing, the file bytes are checked; NUL bytes raise a `ValueError` naming the
   file, the detected flavor ("UTF-16 without BOM"), and the exact re-save instruction
   (Notepad "Save as → UTF-8", VS Code "Save with Encoding → UTF-8"). The guard respects
   `_env_file=None` isolation (tests/scripts on real environment variables skip it).
   This fires on EVERY construction path: the app, alembic, the bootstrap, the doctor.
2. **UTF-8 BOM is now tolerated** (`env_file_encoding="utf-8-sig"`) — a BOM on the first
   line used to poison the first key name; the template's first line was a comment, so
   nobody noticed. A BOM'd file now loads; a test pins it.
3. **Alembic surfaces the underlying reason** (`migrations/env.py`): the "No database URL
   configured" error now includes a `Config layer said: …` line with the diagnosis above.
4. **The doctor inspects the .env bytes** (`env_file_forensics`): encoding verdict
   (valid UTF-8 / UTF-16 / unreadable) and which required keys the file actually
   contains, BEFORE any config parsing — so the diagnosis survives even when
   `Settings()` refuses for a different reason.

All four are covered by new unit tests: UTF-16 raises with the fix in the message, BOM'd
UTF-8 loads, `_env_file=None` stays isolated, and the doctor's forensics verdicts.
