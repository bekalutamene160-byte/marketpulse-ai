# =============================================================================
# MarketPulse AI - start the four demo processes, each in its own window
#
# Run it from the extracted zip root (same folder as setup.ps1):
#     .\start_demo.cmd
#     powershell -ExecutionPolicy Bypass -File .\start_demo.ps1
#
# Prerequisite: .\setup.ps1 has completed (backend\.env exists).
#
# Windows opened:
#   1. API       uv run --no-sync uvicorn ... --reload --reload-dir src (v9.7.2)
#   2. Worker    uv run --no-sync python -m marketpulse.worker.app (thread mode when no Redis)
#   3. Store     .venv\Scripts\python.exe -m uvicorn nexatech_store.main:app --port 8901
#   4. Frontend  npm run dev
#
# Then open http://localhost:5173 and follow docs\LIVE_DEMO_GUIDE.md from
# step 3 (create the 'Laptops' category, connect the store, run the gate).
# =============================================================================

$ErrorActionPreference = 'Stop'
$Root = $PSScriptRoot
if (-not $Root) {
    Write-Host "[FAIL] Run from its own folder: powershell -ExecutionPolicy Bypass -File .\start_demo.ps1" -ForegroundColor Red
    exit 1
}

$backend  = Join-Path $Root 'backend'
$frontend = Join-Path $Root 'frontend'
$store    = Join-Path $Root 'nexatech-store'

if (-not (Test-Path -LiteralPath (Join-Path $backend '.env'))) {
    Write-Host "[FAIL] backend\.env not found - run .\setup.cmd first." -ForegroundColor Red
    exit 1
}

# v9.7: when .env points at the LOCAL embedded PostgreSQL (setup's default),
# make sure it is running BEFORE the API/worker windows open - otherwise both
# boot into a dead-database state. The start command is idempotent: if the
# server is already up it just verifies it and exits in about a second.
$envUrl = $null
foreach ($line in [System.IO.File]::ReadAllLines((Join-Path $backend '.env'))) {
    if ($line -match '^MP_DATABASE_URL=postgresql://[^@]+@127\.0\.0\.1:(\d+)/') {
        $envUrl = $Matches[0]
        break
    }
}
if ($envUrl) {
    Write-Host "[ .. ] ensuring the LOCAL PostgreSQL database is running ..."
    Push-Location -LiteralPath $backend
    try {
        & uv run --no-sync python scripts/db/local_postgres.py start | Out-Null
        if ($LASTEXITCODE -eq 0) {
            Write-Host "[ OK ] local PostgreSQL is running" -ForegroundColor Green
        } else {
            Write-Host "[WARN] the local database did not answer - the API window will show the error." -ForegroundColor Yellow
        }
    } finally { Pop-Location }
}

function Start-Window([string]$title, [string]$cwd, [string]$command) {
    $inner = "`$Host.UI.RawUI.WindowTitle = '" + $title + "'; " +
             "Set-Location -LiteralPath '" + $cwd + "'; " + $command
    Start-Process powershell -ArgumentList @('-NoExit', '-ExecutionPolicy', 'Bypass', '-Command', $inner) | Out-Null
    Write-Host ("[ OK ] opened process window: " + $title)
}

# Generate and persist a unique local-only NexaTech admin password. The demo
# store's admin routes are disabled by default; only this local launcher opts in.
$storeEnvPath = Join-Path $store '.env'
$storeAdminPassword = $null
if (Test-Path -LiteralPath $storeEnvPath) {
    foreach ($line in [System.IO.File]::ReadAllLines($storeEnvPath)) {
        if ($line -match '^NEXATECH_ADMIN_PASSWORD=(.+)$') {
            $storeAdminPassword = $Matches[1].Trim()
            break
        }
    }
}
if (-not $storeAdminPassword -or $storeAdminPassword.Length -lt 20) {
    $randomBytes = New-Object byte[] 36
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($randomBytes) } finally { $rng.Dispose() }
    $storeAdminPassword = [Convert]::ToBase64String($randomBytes).TrimEnd('=').Replace('+','-').Replace('/','_')
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($storeEnvPath, "NEXATECH_ADMIN_PASSWORD=$storeAdminPassword`r`n", $utf8NoBom)
}

# v9.7.2: --reload now watches ONLY src\ (--reload-dir src). The live 01:09
# session showed WatchFiles restarting the API on '.venv\Lib\site-packages\...'
# churn - uv/virus-scan writes inside .venv and data\localdb logs killed
# in-flight requests (Vite then logged ECONNREFUSED 127.0.0.1:8000 in the
# browser). Scoping the watcher to src\ removes .venv, data\, .env and tests
# from its sight entirely - a demo server must only restart when the
# APPLICATION's own source changes. No quoted glob flags are used on purpose:
# embedded double quotes inside Start-Window's powershell -Command string are
# re-parsed by CommandLineToArgvW and can silently split the arguments.
# v9.8: say WHICH analyst capability will serve BEFORE the windows open.
# The top owner complaint was "the AI is strictly deterministic" when the
# real cause was simply no MP_LLM_API_KEY in backend/.env (plus, fixed in
# v9.8, structured-output failures silently falling back). This banner makes
# the state impossible to miss and tells the owner exactly what to do.
$envPath = Join-Path $backend '.env'
$envText = if (Test-Path -LiteralPath $envPath) { Get-Content -LiteralPath $envPath -Raw } else { '' }
$llmKey = ''
foreach ($line in ($envText -split "`n")) {
    if ($line -match '^\s*MP_LLM_API_KEY\s*=\s*(.+?)\s*$' -and $Matches[1] -notmatch '^(|#.*)$' -and $Matches[1] -notmatch '^gsk_paste_yours_here') {
        $llmKey = $Matches[1]
        break
    }
}
$pydanticAiOk = $false
try { & uv run --no-sync python -c 'import pydantic_ai' ; $pydanticAiOk = ($LASTEXITCODE -eq 0) } catch { $pydanticAiOk = $false }
if ($llmKey -and $pydanticAiOk) {
    Write-Host '[ANALYST] Hybrid capability READY - deterministic lookups + LLM reasoning (key + pydantic-ai detected).' -ForegroundColor Green
} elseif ($llmKey -and -not $pydanticAiOk) {
    Write-Host '[ANALYST] MP_LLM_API_KEY is set but pydantic-ai is missing - run: uv sync  (deterministic fallback will serve).' -ForegroundColor Yellow
} else {
    Write-Host '[ANALYST] No MP_LLM_API_KEY in backend/.env - the analyst runs deterministic (lookups work; reasoning/analysis needs a key).' -ForegroundColor Yellow
    Write-Host '          Enable reasoning: paste an API key into MP_LLM_API_KEY in backend/.env (Groq works out of the box), then restart.'
}

Start-Window 'MarketPulse API' $backend ('uv run --no-sync uvicorn marketpulse.main:create_app --factory --reload ' +
    '--reload-dir src --port 8000')

# v9.6.1: ONE worker entrypoint for both modes - `python -m marketpulse.worker.app`.
# It runs thread mode in-process when MP_REDIS_URL is empty AND self-heals to
# thread mode at boot when the configured Redis is quota-dead/unreachable (the
# live incident: an over-quota Upstash free tier silently starved every
# workflow feature). Broker mode hands off to the dramatiq CLI internally.
Start-Window 'MarketPulse Worker' $backend 'uv run --no-sync python -m marketpulse.worker.app'
# Launch the store through its environment's Python module entrypoint. Calling
# the uvicorn console script directly through `uv run --no-sync` can fail on
# Windows when the generated Scripts\uvicorn.exe entrypoint is missing/stale,
# even though the module dependency is installed. The module invocation avoids
# that PATH/console-script lookup and fails with a precise import error instead.
$storePython = Join-Path $store '.venv\Scripts\python.exe'
$storeEnvironmentReady = $false
if (Test-Path -LiteralPath $storePython) {
    & $storePython -c 'import uvicorn'
    $storeEnvironmentReady = ($LASTEXITCODE -eq 0)
}
if (-not $storeEnvironmentReady) {
    Write-Host '[INFO] NexaTech store environment is missing or incomplete; preparing it now...' -ForegroundColor Yellow
    Push-Location -LiteralPath $store
    try { & uv sync } finally { Pop-Location }
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $storePython)) {
        throw 'Could not prepare nexatech-store\.venv. Run .\setup.ps1 again and inspect its store dependency step.'
    }
    & $storePython -c 'import uvicorn'
    if ($LASTEXITCODE -ne 0) {
        throw 'NexaTech store dependencies are incomplete: uvicorn could not be imported after uv sync.'
    }
}
$escapedStorePassword = $storeAdminPassword.Replace("'", "''")
$escapedStorePython = $storePython.Replace("'", "''")
$storeCommand = "`$env:NEXATECH_ADMIN_ENABLED='true'; `$env:NEXATECH_ADMIN_PASSWORD='$escapedStorePassword'; `$env:NEXATECH_ADMIN_ALLOW_LOCAL_WEBHOOKS='true'; `$env:NEXATECH_WEBHOOK_ALLOWED_HOSTS='127.0.0.1,localhost,::1'; & '$escapedStorePython' -m uvicorn nexatech_store.main:app --host 127.0.0.1 --port 8901"
Start-Window 'NexaTech Store' $store $storeCommand

# Frontend dependencies: install whenever node_modules is missing OR any
# package.json dependency is absent. The v8 lesson: extracting a new build over
# an old folder keeps the STALE node_modules, and a bare "node_modules exists"
# check silently skipped the install -> Vite crashed on unresolvable new
# imports (framer-motion/recharts). This scan makes that impossible: ANY dep
# (including scoped names like @vitejs/plugin-react) missing on disk forces an
# incremental `npm install`; a totally missing node_modules gets a clean `npm ci`.
$feInstallCmd = ''
if (-not (Test-Path (Join-Path $frontend 'node_modules'))) {
    $feInstallCmd = 'npm ci'
} else {
    $pkg = Get-Content (Join-Path $frontend 'package.json') -Raw | ConvertFrom-Json
    $depNames = @($pkg.dependencies.PSObject.Properties.Name) +
                @($pkg.devDependencies.PSObject.Properties.Name) |
        Where-Object { $_ }
    foreach ($depName in $depNames) {
        $depDir = Join-Path $frontend (Join-Path 'node_modules' ($depName -replace '/', '\'))
        if (-not (Test-Path (Join-Path $depDir 'package.json'))) {
            $feInstallCmd = 'npm install'
            break
        }
    }
}
$fePrefix = if ($feInstallCmd) { "Write-Host 'Frontend dependencies missing or stale - running $feInstallCmd (one-time, may take a minute)...'; $feInstallCmd; " } else { '' }
$feCmd = $fePrefix + 'npm run dev'
Start-Window 'MarketPulse Frontend' $frontend $feCmd

function Wait-Endpoint([string]$name, [string]$url, [int]$seconds = 360, [int]$quietAfter = 30) {
    # v9.7.4: 6-minute budget, was 180 s. The owner's 2026-12-10 boot shows
    # WHY 180 s is no longer enough: the API's LLM warm-up import took 71 s
    # on their machine and uvicorn startup completed at 11:25:27 - seconds
    # AFTER the 3-minute window expired, so start_demo printed a false
    # "[WARN] not healthy yet: API" while the app was finishing its boot.
    # The NexaTech store venv install (5m10s live) is the same class of slow
    # first run. 360 s covers both; the still-waiting heartbeat every 30 s
    # proves the script did not hang.
    $deadline = (Get-Date).AddSeconds($seconds)
    $nextHeartbeat = (Get-Date).AddSeconds($quietAfter)
    while ((Get-Date) -lt $deadline) {
        try {
            $response = Invoke-WebRequest -UseBasicParsing -Uri $url -TimeoutSec 2
            if ($response.StatusCode -ge 200 -and $response.StatusCode -lt 400) {
                Write-Host ("[ OK ] healthy: " + $name + " (HTTP " + $response.StatusCode + ")") -ForegroundColor Green
                return $true
            }
        } catch {
            if ((Get-Date) -ge $nextHeartbeat) {
                Write-Host ("      still waiting for " + $name + " (first run installs dependencies / LLM warm-up - up to 6 minutes)...") -ForegroundColor DarkGray
                $nextHeartbeat = $nextHeartbeat.AddSeconds($quietAfter)
            }
            Start-Sleep -Seconds 1
        }
    }
    Write-Host ("[WARN] not healthy yet: " + $name + " - inspect its process window") -ForegroundColor Yellow
    return $false
}

Write-Host ""
Write-Host "Process windows opened. Checking HTTP readiness (up to 6 minutes each -"
Write-Host "the FIRST run installs dependencies and the API warms its LLM stack)..."
# v9.7.4: probe 127.0.0.1, NOT localhost. The owner's 12:46 boot shows the API
# serving requests (auth/me, analyst streams, health/live 200s) for the whole
# 6-minute window while the probe kept failing: PowerShell 5.1 resolves
# 'localhost' to ::1 FIRST and uvicorn binds 127.0.0.1 only, so the probe
# connected to nothing while the app was demonstrably up. Explicit IPv4 fixes
# the false "[WARN] not healthy yet" for the API and the store (vite binds
# both stacks, which is why the Frontend check always passed).
[void](Wait-Endpoint 'API' 'http://127.0.0.1:8000/api/v1/health/live')
[void](Wait-Endpoint 'NexaTech Store' 'http://127.0.0.1:8901/healthz')
[void](Wait-Endpoint 'Frontend' 'http://127.0.0.1:5173')
Write-Host "Worker process was launched separately; verify its queue/heartbeat in Monitoring."
Write-Host "    API       http://localhost:8000/api/v1/health/live"
Write-Host "    Store     http://localhost:8901/healthz"
Write-Host "    Frontend  http://localhost:5173"
Write-Host "    Store admin http://localhost:8901/admin (username: admin)"
Write-Host "    Store admin password is saved in nexatech-store\.env (git-ignored)."
Write-Host ""
Write-Host "Demo path (docs\LIVE_DEMO_GUIDE.md has every detail):" -ForegroundColor Green
Write-Host "  1. Register the owner account at http://localhost:5173"
Write-Host "  2. Catalogue -> create category 'Laptops' (slug laptops)"
Write-Host "  3. Sources -> 'Connect an API store': name 'NexaTech demo store',"
Write-Host "     URL http://localhost:8901, key ck_nexatech_demo, secret cs_nexatech_demo"
Write-Host "  4. Copy the ONE-TIME webhook secret, Inspect store, pick Laptops, Approve"
Write-Host "  5. http://localhost:8901/admin -> register the webhook (delivery URL +"
Write-Host "     secret + topic product.updated)"
Write-Host "  6. THE GATE: change NexaBook Pro 15 to 1080.00 -> alert, price history,"
Write-Host "     api.reconcile run, delivery receipts - all within a second or two."
