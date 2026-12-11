# Phase 4 Guide — CSV import, explained in plain language

This guide explains what the app does now, what every folder and file is for, and
exactly which commands to run. No jargon without a translation.

## 1. What your app can do now (the story)

You run a shop. You have a price list as a CSV file. In MarketPulse AI you:

1. Pick (or create) a **source** — a label for where this data comes from, e.g. "Feed CSV".
2. Pick the **category** the products belong to (e.g. Laptops) — the category defines which
   attribute fields exist (RAM, storage, screen size...).
3. **Upload the CSV**. The server checks it is safe (right type, right size, valid UTF-8,
   no zip/xlsx tricks), stores the raw file on disk, and answers with the column names and
   a sample row.
4. **Map the columns**: for each thing the app needs (product name, brand, price, RAM...)
   you pick which CSV column it comes from. Good guesses are pre-filled; you adjust.
5. **Preview**: the server validates EVERY row without saving anything, then shows you
   "X of Y rows would be accepted" plus the exact reason for every rejected row
   ("availability must be one of: in_stock, out_of_stock...").
6. **Commit**: only now does anything get saved. Products, their source listings, and one
   price/availability observation per product are created. Upload the same file again with
   the same mapping and the server answers "Already imported (idempotent)" — nothing
   changes. Upload a CHANGED file and you get a new batch with new observations, while all
   old observations stay in history.

The batch history table at the bottom of the Import page shows every past import with its
accepted/rejected counts, and every rejected row is stored with its reason — nothing is
swallowed silently.

## 2. How the project is organized (and why)

```
marketpulse-ai/
├── MARKETPULSE_AI_SYSTEM_DESIGN.md   The full design document (the "law" of the project)
├── README.md                         Quick overview + status
├── docker-compose.yml                Optional local PostgreSQL + Redis for development
├── backend/                          The Python API server (FastAPI + uv)
│   ├── .env.example                  Copy to .env and fill in your database URLs
│   ├── pyproject.toml                Dependencies + test/lint/type-check settings
│   ├── alembic.ini, migrations/      Database schema changes, versioned like git commits
│   ├── scripts/db/                   One-off helpers (create the least-privilege DB role)
│   ├── src/marketpulse/
│   │   ├── config.py                 Reads environment variables, validates them at startup
│   │   ├── main.py                   The composition root: wires concrete parts together
│   │   ├── core/                     Small pure helpers: errors, ids, clock, logging, security
│   │   ├── domain/                   The BUSINESS RULES. Pure Python, no database, no web.
│   │   ├── application/              The USE CASES ("import a CSV", "create a product") and
│   │   │   ├── ports/                ...the CONTRACTS the outside world must fulfil
│   │   │   └── services/             ...their implementations
│   │   ├── infrastructure/           Concrete adapters: PostgreSQL repositories, file storage
│   │   ├── api/                      The HTTP layer: routes, request/response shapes, auth
│   │   └── worker/                   Background-job entry point (used from Phase 5 on)
│   └── tests/
│       ├── unit/                     Fast tests with in-memory doubles (no database)
│       ├── integration/              Real-Neon tests (run with -m integration)
│       ├── fakes.py                  The in-memory doubles used by unit tests
│       └── fixtures_config.py        The sample laptop/smartphone/monitor configurations
└── frontend/                         The browser app (React + TypeScript + Vite)
    ├── src/lib/api.ts                The one module that talks to the backend
    ├── src/app/                      Router, navigation shell, session hooks
    ├── src/features/                 One folder per screen (auth, catalogue, imports, ...)
    └── src/components/ui/            Shared building blocks (cards, buttons, badges)
```

The layering rule (enforced by a test!): **domain and application never import the web
framework or the database**. That is why the business rules stay fast to test and easy to
reason about — `tests/unit/test_architecture.py` fails the build if anyone violates it.

## 3. What Phase 4 added, file by file (plain words)

### The rules and the contracts (backend, inner layers)

| File | What it is, in one sentence |
|---|---|
| `domain/csv_import.py` | The safe CSV brain: reads uploaded bytes under strict limits, sniffs the delimiter, rejects anything that is not a plain UTF-8 CSV, maps columns to fields, converts cell text to the category's types ("16" → integer 16), and builds the idempotency fingerprint. |
| `domain/entities.py` (extended) | Three new data records: `EvidenceItem` (a stored file's metadata), `CollectionRun` (one import batch), `CollectionRunItem` (one row's accepted/rejected outcome). |
| `domain/audit.py` (extended) | Three new audit actions: a file was uploaded, an import completed, a duplicate commit was skipped. |
| `application/ports/evidence.py` | The contract for "where raw files live" — local disk today, cloud storage later, the rest of the app never cares. |
| `application/ports/imports.py` | The contracts for saving/reading evidence metadata and import batches. |
| `application/services/imports.py` | The import workflow: upload → preview → commit → history, including the idempotency check and the audit trail. |
| `application/services/fixtures.py` (extended) | The existing per-row import engine gained two abilities: `dry_run` (validate everything, save nothing — that is what preview uses) and importing into an existing source by id. |

### The concrete machinery (backend, outer layers)

| File | What it is, in one sentence |
|---|---|
| `infrastructure/db/models/evidence_item.py` | The database row shape for file metadata. |
| `infrastructure/db/models/collection_run.py` | The database row shape for an import batch. |
| `infrastructure/db/models/collection_run_item.py` | The database row shape for one row's outcome. |
| `infrastructure/db/import_repositories.py` | The SQL code that saves/reads those rows — always filtered by tenant, always flushing inside the current transaction. |
| `infrastructure/storage/local_evidence.py` | Puts uploaded files on disk under keys it generates itself and refuses to read any key outside its folder. |
| `infrastructure/connectors/csv_connector.py` | The first real "connector" (the plug-in shape every data source will use): it maps raw CSV rows into normalized records; it can never save anything itself. |
| `api/v1/routers/imports.py` | The five HTTP endpoints (upload, preview, commit, list batches, batch detail) and their request/response shapes. |
| `api/deps.py` (extended) | Wires the import service + storage into each request, with the caller's tenant and role. |
| `config.py` / `.env.example` (extended) | Three new settings: where to store evidence, the max upload size (5 MB), the max row count (5000). |
| `migrations/versions/0004_imports.py` | Creates the three new tables with tenant isolation, indexes, and strict permissions (evidence and row outcomes can never be updated or deleted). |

### The browser side (frontend)

| File | What it is, in one sentence |
|---|---|
| `src/features/imports/ImportPage.tsx` | The import screen: the 4-step wizard plus the batch-history table. |
| `src/lib/api.ts` (extended) | The typed client functions for the five import endpoints; file upload sends raw bytes. |
| `src/app/router.tsx`, `src/app/AppShell.tsx` (changed) | The `/imports` route and the "Import" sidebar item. |

### The proof (tests)

| File | What it proves |
|---|---|
| `tests/unit/test_csv_import.py` | Malicious/broken files are rejected with clear reasons; values are coerced per category schema; the idempotency fingerprint changes with any input change. |
| `tests/unit/test_local_evidence.py` | Files round-trip exactly, checksums match, weird keys are refused. |
| `tests/unit/test_imports_service.py` | The whole story: upload → preview saves NOTHING → commit saves products+observations → same file again saves NOTHING (idempotent) → changed file adds observations and keeps history → rejected rows are stored with reasons → other tenants see nothing. |
| `tests/unit/test_imports_api.py` | The HTTP contracts: correct status codes (201/200/403/404/413/422), owner-only writes, error messages that make sense. |
| `tests/integration/test_import_live.py` | All of the above AGAIN, on your real Neon database, including the permission checks (UPDATE/DELETE denied at the database level). |
| `frontend/src/features/imports/ImportPage.test.tsx` | The browser flow: upload → prefilled mapping → preview with reasons → commit → idempotent message → history table. |

## 4. Step-by-step: from zero to a working import

You need: **Python 3.12+**, **[uv](https://docs.astral.sh/uv/)** (`pip install uv`),
**Node.js 22.22.2+**, and your Neon database URLs (see `docs/DEPLOYMENT.md` if you do not have
them yet). Commands below are PowerShell (Windows).

```powershell
# 1) Unpack the code (or reuse your folder) and enter the backend
Expand-Archive "$env:USERPROFILE\Downloads\marketpulse-ai-phase4-v5.zip" "$env:USERPROFILE\Desktop\marketpulse-ai-p4" -Force
cd "$env:USERPROFILE\Desktop\marketpulse-ai-p4\marketpulse-ai\backend"

# 2) Configure: ONE command — it prompts for the values and writes .env safely
uv run python scripts/make_env.py
#    Paste the DIRECT (owner) Neon URL, the POOLED (app) Neon URL, the app password
#    (hidden), and optionally your Upstash redis URL. The script strips wrapping
#    quotes, validates the shapes, writes plain UTF-8 without BOM (no editor, no
#    encoding risk, no console paste of a multi-line block), never echoes secrets,
#    and can simply be re-run to rebuild the file. Hand-editing .env.example is
#    still possible — but if you do, the file MUST be saved as UTF-8, and any .env
#    value that never takes effect (a stale MP_ environment variable shadowing it,
#    or an unparseable line) makes v5 refuse to start with the exact mechanism named.

# 3) Install dependencies
uv sync

# 4) Run the setup doctor — it verifies .env (existence, encoding, required keys), both
#    URLs, connectivity, the app role, the migration head and the evidence folder in ONE
#    command, with next-step hints.
uv run python scripts/check_setup.py   # expect: all [ OK ], exit code 0

# 5) Create the Phase 4 tables (0003 -> 0004). Safe to re-run.
uv run alembic upgrade head          # expect: Running upgrade 0003 -> 0004

# 6) Fast tests, no database needed
uv run pytest                        # expect: 269 passed, 12 deselected

# 7) The real-database tests (the exit gate)
uv run pytest -m integration         # expect: 12 passed
#    "12 skipped" means the .env URLs are still empty or unread — run the doctor (step 4).

# 8) Start the backend (keep this window open)
uv run uvicorn marketpulse.main:create_app --factory --reload

# 9) In a SECOND window: start the frontend
cd ..\frontend
npm ci
npm run dev                          # open http://localhost:5173
```

### Using the UI

1. Sign in (your Phase 2 account), click **Import** in the sidebar.
2. **Source**: pick one, or create one first on any page that offers sources
   (the catalogue page) — or create one via API (below).
3. **Category**: pick e.g. Laptops. The attribute dropdowns below will follow this schema.
4. Choose a `.csv` file (UTF-8). Click **Upload & inspect** — you will see the row/column
   counts and a checksum.
5. Check the **column mapping** — every field gets a dropdown; product name and brand are
   required.
6. Click **Preview (validate all rows)**. Fix anything the report rejects and preview again.
7. Click **Commit import**. The catalogue now shows your products with prices; the history
   table shows the batch. Commit the same file again → "Already imported (idempotent)".

### Trying the API directly (optional)

```powershell
$base = "http://localhost:8000/api/v1"
# after logging in via the UI (the browser holds your session cookie), from the SAME
# browser session use the dev tools; from a terminal use your session cookie:
$session = "PASTE-YOUR-mp-session-COOKIE-VALUE"

# create a CSV source
curl.exe -s -X POST "$base/sources" -H "Content-Type: application/json" `
  -b "mp_session=$session" -d '{"name":"Feed CSV","source_type":"csv"}'

# upload a file (raw bytes + filename)
curl.exe -s -X POST "$base/sources/<SOURCE-ID>/import/upload?filename=feed.csv" `
  -H "Content-Type: application/octet-stream" -b "mp_session=$session" `
  --data-binary "@C:\path\to\feed.csv"

# preview, then commit (JSON bodies with evidence_id from the upload answer)
curl.exe -s -X POST "$base/sources/<SOURCE-ID>/import/preview" `
  -H "Content-Type: application/json" -b "mp_session=$session" `
  -d '{"evidence_id":"<EVIDENCE-ID>","category_slug":"laptops","mapping":{"display_name":"Product Name","brand":"Brand","price":"Price","attributes.ram_gb":"RAM (GB)"}}'
```

## 5. The safety rails, in plain words

- **Nothing executes from your file.** The parser only reads text. A cell containing
  `=cmd()` or a formula is stored as text, never run.
- **Limits everywhere.** 5 MB, 5000 rows, 200 columns, 10 000 characters per cell — the
  server refuses anything bigger with a clear message, before doing any work.
- **Wrong category/encoding is caught early.** Zip/xlsx bytes, non-UTF-8 text, duplicate
  column names, rows with too many values — all rejected at upload with reasons.
- **You see the future before it happens.** Preview runs the exact same validation as the
  commit, minus the saving. There is no way the preview says "fine" and the commit fails
  differently — one code path.
- **Idempotency is enforced, not hoped for.** The fingerprint (file checksum + mapping +
  source + category) is stored with each batch; committing the same thing again returns the
  old batch instead of creating duplicate observations. Only an explicit
  "force re-import" creates new rows from the same file.
- **Your file's bytes never live in the database.** Postgres stores only metadata and a
  server-generated key; the bytes live in a dedicated folder that refuses path tricks.
- **History cannot be rewritten.** Evidence rows and per-row outcomes have no
  UPDATE/DELETE permission at all — the database itself refuses (tested live).
- **Tenants are isolated twice.** Every query filters by organization AND the database's
  row-level security filters again underneath; another tenant gets 404s, not your data.

## 6. When something goes wrong

First rule: **run the doctor** — `uv run python scripts/check_setup.py`. It names the
exact problem and the exact next command. The classics:

| Symptom | Meaning | Fix |
|---|---|---|
| Doctor says `.env content — saved as UTF-16 …` | The file was saved with an editor's "Unicode"/"UTF-16" encoding; every value in it is unreadable to the app | Re-save as UTF-8 (Notepad: Save as → Encoding "UTF-8"; VS Code: "Save with Encoding" → "UTF-8"), keeping the same content |
| `alembic` says "No database URL configured … Config layer said: …" | The .env still holds the EMPTY template values (an empty value deliberately means "not configured"), or the encoding made the config layer refuse it | Follow the "Config layer said" line; paste your two Neon URLs into `.env` (SAVE as UTF-8), then re-run the doctor |
| Integration tests report **12 skipped** | Not an error — without DB URLs the suite refuses to pretend | Same fix as above; the doctor tells you when it is right |
| `GET /` returned 404 in an earlier zip | The API lives under `/api/v1`; root had no route | Fixed since v2: `/` returns a service banner. API routes: `/api/v1/...`, docs at `/docs` |
| `alembic upgrade head` says nothing to do | Already at head (fine) | none |
| Upload answers 413 | File over the size limit | Export fewer rows or raise `MP_IMPORT_MAX_UPLOAD_MB` |
| Upload answers 422 "not valid UTF-8" | The file was saved as e.g. Excel-Latin-1 | Re-export as "CSV UTF-8" |
| 422 "Unknown attribute 'x'" | A mapped attribute does not exist in this category | Remove the mapping row or pick another category |
| Preview rejects rows with "must be an integer" | The column has text like "sixteen" | Fix the CSV or map a numeric column |
| "Already imported (idempotent)" but you WANT to import again | Same file + same mapping | Tick/enable `force_reimport` (API body) |
| Integration tests fail with a connection error | The URLs are set but unreachable / wrong role | The doctor's connectivity lines show the provider's own error text |
| Import page empty dropdowns | No categories/sources yet | Create a category and a source first (catalogue page or API) |
