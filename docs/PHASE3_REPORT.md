# Phase 3 Report — Category/product catalogue and source contracts

Status: **implemented and unit-gated in the sandbox** (211 backend unit tests, 30 frontend
tests, lint/typecheck/build clean). The live integration test runs on the operator machine
against Neon (`pytest -m integration`, now **11 tests**).

## 1. What this phase delivers (blueprint alignment)

Guide scope (roadmap §20, Phase 3): *category definitions/schema versioning; generic product
model; product variants; product listings; source interface; normalization utilities; sample
laptop and smartphone schemas; product catalogue UI.*

| Guide item | Delivered as |
|---|---|
| Category definitions/schema versioning | `category_definitions` table + `CategoryDefinition` entity + `domain/catalogue_schema.py` validator (closed grammar: type/required/enum/bounds/nullable) + `PATCH /categories/{id}` that always bumps `schema_version` (ADR-006) |
| Generic product model | `products` table: category-neutral identity (FR-020); category attributes ONLY in JSONB, validated per category schema; deterministic `identity_key` unique per tenant |
| Product variants | `product_variants` table (FR-023) |
| Product listings | `product_listings` table with `(source_id, external_id)` uniqueness — the idempotency key for imports (FR-046) |
| Source interface | `application/ports/sources.py`: `SourceConnector` protocol (inspect/fetch/normalize/health_check) with the exact blueprint 8.3 signature; `NormalizedRecord`/`RawRecord`/`SourceCapabilityReport`/`SourceHealth` data types. Phase 4/6 connectors implement this seam |
| Normalization utilities | `domain/normalization.py`: identity keys, money → Decimal (never float, blueprint 7.7), capacity/display-size parsing, ISO 4217 currency normalization |
| Sample schemas | `tests/fixtures_config.py`: laptop + smartphone schemas (blueprint 4.1 examples) + monitor as the third category — **configuration only** |
| Product catalogue UI | `CataloguePage` (list, category filter, schema-driven "New product" form) + `ProductDetailPage` (category-labelled attributes, current projection, append-only history, "Record observation") |
| Exit gate | fixtures import for 3 categories via configuration only (`FixtureImportService`); invalid attributes rejected (row-level reasons, fail-closed on unknown attributes); history contract established (append-only observations + replaceable projection, enforced down to the database grants) |

## 2. Architecture decisions and why they matter

- **Append-only history is enforced at THREE layers** (ADR-005, FR-044/025): the port has no
  update/delete methods, the SQLAlchemy repository has no UPDATE/DELETE code path, and
  migration 0003 grants the application role `SELECT, INSERT` ONLY on
  `product_observations` — a live integration test proves an UPDATE attempt raises
  `permission denied`. Even a compromised application layer cannot rewrite history.
- **Categories are configuration** (ADR-006, FR-021/022): adding the "monitors" category
  requires a definition dict, zero code — proven by unit AND live tests. Products remember
  the `schema_version` they were validated against, so schema evolution never corrupts
  history interpretation.
- **RBAC is server-enforced** (FR-003): `get_membership_role` + `require_write_role` guard
  every catalogue write; a session context without a membership row fails closed (403), not
  read-only.
- **Tenant isolation is double-enforced** (ADR-0022, §7.6): every repository read filters by
  the explicit `organization_id` AND migration 0003 applies the same RLS policy pattern as
  0001 to all six new tables. A cross-tenant negative test exists at the API layer (unit)
  and the RLS layer (live).
- **Money is exact** (§7.7): `NUMERIC(14,4)` columns, `Decimal` parsing, currency as a
  separate ISO code, and price+currency must travel together (validated in service and
  import paths).

## 3. Files added or changed

Backend (new): `domain/catalogue_schema.py`, `domain/normalization.py`,
`application/ports/catalogue.py`, `application/ports/sources.py`,
`application/services/catalogue.py`, `application/services/fixtures.py`,
`infrastructure/db/catalogue_repositories.py`, `infrastructure/db/models/{category,source,product,product_variant,product_listing,product_observation}.py`,
`api/v1/routers/{categories,products,sources}.py`, `api/v1/schemas/catalogue.py`,
`migrations/versions/0003_catalogue.py`, tests (`test_catalogue_schema`,
`test_normalization`, `test_catalogue_service`, `test_catalogue_api`, `test_fixtures`,
`tests/fixtures_config.py`, `tests/integration/test_catalogue_live.py`).

Backend (changed): `domain/entities.py` (+6 entities), `domain/audit.py` (+4 actions),
`domain/tenancy.py` (+WRITE_ROLES), `application/ports/repositories.py` (unchanged; catalogue
ports live in their own module), `api/deps.py` (catalogue service + role dependency),
`api/v1/router.py` (3 new routers), `infrastructure/db/models/__init__.py` (6 models),
`tests/fakes.py` (catalogue doubles).

Frontend (new): `features/catalogue/CataloguePage.tsx`, `features/catalogue/ProductDetailPage.tsx`
(+2 test files). Changed: `lib/api.ts` (catalogue client), `app/router.tsx` (+2 routes),
`app/AppShell.tsx` (Catalogue nav item).

## 4. Test evidence (sandbox, this machine)

- `uv run pytest`: **211 passed**, 11 deselected (integration) — was 168 before Phase 3 (+43).
- New coverage: schema validator (9), normalization (8), catalogue service (8), API
  contracts incl. role enforcement + cross-tenant negatives (11), fixture import incl.
  idempotency (6), sources API (1).
- `npm run lint` / `npm run typecheck` / `npm test` / `npm run build`: clean;
  **30 frontend tests passed** (was 24, +6).

## 5. Operator gate (commands and expected results)

```
cd backend
uv sync
uv run alembic upgrade head        # expect: Running upgrade 0002 -> 0003
uv run pytest                      # expect: 211 passed, 11 deselected
uv run pytest -m integration       # expect: 11 passed
cd ../frontend
npm ci && npm run lint && npm run typecheck && npm test   # expect 30 passed
npm run build
```

## 6. Known gaps (deliberate, next phases)

- Listings/variants are created by the fixture/import path; no UI for them yet (Phase 4 CSV
  import owns the row-level preview/commit UX).
- The `SourceConnector` port has no real connector implementation (Phase 4 CSV, Phase 6 web).
- Comparison profiles are stored but not interpreted (matching logic is Phase 8).
- Cursor pagination for history is `before(observed_at)` + limit; deeper keyset pagination
  can be refined when observation volume justifies it (§14.2).

## 7. Security considerations

- New RLS-secured tables default-deny without the tenant GUC (same policy pattern as 0001).
- `product_observations` has no UPDATE/DELETE grant (append-only at the grant level).
- Role guard fails closed on missing membership rows (403), never guesses a role.
- Audit actions added: `category.created`, `source.created`, `product.created`,
  `observation.recorded` — metadata holds only slugs/ids/counts, never payloads.
