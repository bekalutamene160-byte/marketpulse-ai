# MarketPulse AI v9.4.3 — Delivery & Setup Guide (VS Code, Windows PowerShell)

This archive contains the complete, production-hardened **MarketPulse AI v9.4.3** (final implementation).
Everything below is copy-paste ready for PowerShell inside VS Code.

---

## 1. Extract the archive

Open VS Code → Terminal (`Ctrl+Ö` or `Terminal → New Terminal`, PowerShell profile), then:

```powershell
# Adjust $zipPath if you saved the download elsewhere (default: your Downloads folder)
$zipPath = "$env:USERPROFILE\Downloads\MarketPulse-AI-v9.4.3-final-impl.zip"
$dest    = "$env:USERPROFILE\Desktop\marketpulse-ai"

Expand-Archive -Path $zipPath -DestinationPath $dest -Force
Set-Location "$dest\marketpulse-ai"
```

> If VS Code cannot find `Expand-Archive` (rare on very old Windows), use:
> ```powershell
> # .NET fallback (handles long paths better)
> Add-Type -AssemblyName System.IO.Compression.FileSystem
> [System.IO.Compression.ZipFile]::ExtractToDirectory($zipPath, $dest)
> ```

## 2. Verify integrity (optional but recommended)

```powershell
# Compare with MarketPulse-AI-v9.4.3-final-impl.sha256 shipped next to the zip
Get-FileHash $zipPath -Algorithm SHA256
```

## 3. Open the project in VS Code

```powershell
code .
```

## 4. Prerequisites (one time)

- **Python 3.12+ via uv** — install uv: `powershell -c "irm https://astral.sh/uv/install.ps1 | iex"`, then restart the terminal.
- **Node.js 22/24+** — `winget install OpenJS.NodeJS.LTS`.
- **PostgreSQL + Redis** — you already have Neon + Upstash from the previous setup; `backend/.env` from your old install still works as-is (see step 5).
- Verify: `uv --version` and `node --version`.

## 5. Configure the environment

```powershell
Copy-Item backend\.env.example backend\.env   # then edit, or:
notepad backend\.env
```

Reuse the `MP_DATABASE_URL`, `MP_DATABASE_DIRECT_URL`, `MP_DATABASE_PROVISION_URL`, `MP_DATABASE_WEBHOOK_URL`, and `MP_REDIS_URL` values from your v9.4.2 `.env` — nothing changed in how they work. New optional keys (S3 evidence storage) are documented in the file; leave them empty for local use.

Optional — configure the AI Analyst's LLM (Groq/OpenAI-compatible):

```powershell
Set-Location backend
uv run python scripts/configure_llm.py    # hidden key prompt; preserves all other settings
Set-Location ..
```

## 6. Install + migrate + verify (the one-block setup)

```powershell
# Backend
Set-Location backend
uv sync
uv run python scripts/check_setup.py        # doctor: environment + DB/Redis reachability

# One-time role bootstrap (idempotent — skip ONLY if you ran it on this database before)
$env:MP_DATABASE_DIRECT_URL    = "<your owner URL>"
$env:MP_DATABASE_PROVISION_URL = "<provisioner URL>"
$env:MP_DATABASE_WEBHOOK_URL   = "<webhook URL>"
$env:MP_DB_APP_PASSWORD        = "<app role password>"
uv run python scripts/db/bootstrap_runtime_roles.py
uv run python scripts/db/bootstrap_app_role.py
Remove-Item Env:MP_DATABASE_DIRECT_URL, Env:MP_DATABASE_PROVISION_URL, Env:MP_DATABASE_WEBHOOK_URL, Env:MP_DB_APP_PASSWORD

uv run alembic upgrade head

# Quality gates (everything should be green)
uv run pytest                                # 1043 unit tests
uv run ruff check src tests scripts          # clean
uv run mypy src                              # clean

# Frontend
Set-Location ..\frontend
npm ci
npm run typecheck ; npm run lint             # clean
npm run test                                 # 93 tests
npm run build                                # production build

Set-Location ..
```

## 7. Run it

```powershell
.\start_demo.cmd     # API :8000, worker, Vite :5173, NexaTech demo store :8901
```

Then open **http://localhost:5173**. First user registration creates your organization.

## 8. Verify the new v9.4.3 capabilities

| What | Where |
|---|---|
| Business Overview dashboard (counts + data freshness) | **Overview** page |
| Research provider health (who answered, who's blocked and why) | **Monitoring** → *Research provider health* |
| Wikipedia results in discovery | **Competitors** → discover (web chain now includes Wikipedia) |
| Analyst evals (109 cases) | `backend`: `uv run python scripts/evals/run_analyst_evals.py --api http://127.0.0.1:8000 --email <you> --password <pw>` |
| S3 evidence storage | set `MP_EVIDENCE_S3_*` keys in `.env` (optional; required in production) |

## 9. If something goes wrong

- `docs/RUNBOOK.md` — incident procedures (source failures, outbox backlog, stuck workflows, Redis down, migrations, backups, secret rotation).
- `docs/DEPLOYMENT.md` — environment matrix and hardening.
- `scripts/check_setup.py` — the doctor; run it first, always.
- Integration tests (live DB): `uv run pytest -m integration` from `backend/`.

## 10. What's inside

```
marketpulse-ai/
├── backend/          FastAPI + SQLAlchemy + Alembic + Dramatiq worker (uv)
├── frontend/         React 19 + TypeScript + Vite + Tailwind 4 (npm)
├── nexatech-store/   The fictional demo retailer (separate app)
├── docs/             45+ docs incl. the new INTEGRATIONS / AGENT / EVALUATIONS /
│                     OBSERVABILITY / RUNBOOK + FINAL_IMPLEMENTATION_* reports
├── docker-compose.yml, setup.ps1, start_demo.cmd/ps1
└── MARKETPULSE_AI_SYSTEM_DESIGN.md   (the product blueprint)
```

Full git history (baseline v9.4.2 → final): `marketpulse-final-impl-history.bundle` (shipped next to the zip; `git clone marketpulse-final-impl-history.bundle repo` restores everything, including the `v9.4.2-baseline` tag).
