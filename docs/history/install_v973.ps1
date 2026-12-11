<#
.SYNOPSIS
  MarketPulse AI v9.7.3 - FRESH-MACHINE installer.

.DESCRIPTION
  Recreates the project from the release zip into a brand-new folder and takes
  it through a complete, verifiable setup:

    1. checks the tools (uv, Node.js) and tells you the exact winget command
       for anything missing
    2. extracts MarketPulse-AI-v9.7.3.zip cleanly into -ProjectRoot
    3. writes backend\.env with YOUR values as plain UTF-8 (no BOM, never the
       Notepad UTF-16 trap), generating the Fernet credential key for you
       (kept stable across re-runs, so stored credentials stay readable)
    4. installs dependencies EXACTLY ONCE (uv sync --frozen, npm ci) and
       reuses .venv / node_modules on every later run
    5. bootstraps the least-privilege database roles, runs all migrations
    6. runs the setup doctor (scripts/check_setup.py)
    7. runs the release gates: backend unit tests, frontend lint + typecheck
       + tests + production build

  Re-running is safe: extraction is skipped when the tree exists, installs are
  skipped when the folders exist, migrations are idempotent, tests always run.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\install_v973.ps1 `
    -ZipPath "$env:USERPROFILE\Downloads\MarketPulse-AI-v9.7.3.zip" `
    -ProjectRoot "C:\dev\MarketPulseAI" `
    -NeonPooled "postgresql://user:pass@ep-xxx-pooler.region.aws.neon.tech/neondb?sslmode=require" `
    -NeonDirect "postgresql://user:pass@ep-xxx.region.aws.neon.tech/neondb?sslmode=require"

  Optional:
    -GroqKey     "gsk_..."          (enables the LLM analyst; omit = deterministic mode)
    -ProvisionUrl "postgresql://marketpulse_provisioner:PASS@..."   (production parity)
    -WebhookUrl   "postgresql://marketpulse_webhook:PASS@..."
    -SkipTests                      (env + db + doctor still run)

.NOTES
  Build 2 - verified compatible with Windows PowerShell 5.1 AND 7.x. (Build 1
  called RandomNumberGenerator.Fill, which exists only in .NET 5+; powershell.exe
  runs on .NET Framework and crashed with "does not contain a method named 'Fill'".)

  Neon: copy BOTH strings from the Connect dialog - the POOLED string (host
  contains -pooler) for MP_DATABASE_URL and the DIRECT string for
  MP_DATABASE_DIRECT_URL. Append ?sslmode=require if not already present.
#>
[CmdletBinding()]
param(
    [string]$ZipPath = (Join-Path $env:USERPROFILE 'Downloads\MarketPulse-AI-v9.7.3.zip'),
    [string]$ProjectRoot = 'C:\dev\MarketPulseAI',
    [string]$NeonPooled = '',
    [string]$NeonDirect = '',
    [string]$ProvisionUrl = '',
    [string]$WebhookUrl = '',
    [string]$GroqKey = '',
    [switch]$UseLocalDatabase,
    [switch]$SkipTests
)
$ErrorActionPreference = 'Stop'

if ($PSVersionTable.PSVersion.Major -lt 5) {
    Write-Host "[FAIL] Windows PowerShell 5.1 or PowerShell 7.x required (found $($PSVersionTable.PSVersion))." -ForegroundColor Red
    exit 1
}

# CSPRNG bytes that work on BOTH .NET Framework (Windows PowerShell 5.1) and
# modern .NET (PowerShell 7.x): RandomNumberGenerator.Fill() exists only on
# .NET 5+, but ::Create() + GetBytes() is available on every version.
function New-RandomBytes([int]$Count) {
    $bytes = New-Object 'byte[]' $Count
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
    return ,$bytes
}

function Say([string]$m, [string]$c = 'Cyan') { Write-Host $m -ForegroundColor $c }
function Ok([string]$m)   { Write-Host "[ OK ] $m" -ForegroundColor Green }
function Warn([string]$m) { Write-Host "[WARN] $m" -ForegroundColor Yellow }
function Die([string]$m)  { Write-Host "[FAIL] $m" -ForegroundColor Red; exit 1 }
function Banner([string]$m) {
    Write-Host ""
    Write-Host ("=" * 66) -ForegroundColor DarkCyan
    Say $m
    Write-Host ("=" * 66) -ForegroundColor DarkCyan
}
# Run one external command with its own failure banner (exit code != 0 stops).
function Run-Step([string]$Name, [string]$WorkDir, [string]$Exe, [string[]]$ExeArgs) {
    Say "  > $Exe $($ExeArgs -join ' ')" DarkGray
    Push-Location $WorkDir
    try {
        & $Exe @ExeArgs
        if ($LASTEXITCODE -ne 0) { Die "$Name failed (exit $LASTEXITCODE) - fix the output above and re-run this script." }
        Ok $Name
    } finally { Pop-Location }
}
# Minimal postgres URL parser (user:pass@host/db?query) used to derive the
# least-privilege app-role URL from Neon's pasted strings.
function Parse-Postgres([string]$Url) {
    $m = [regex]::Match($Url, '^postgresql(?:\+psycopg)?://(?<user>[^:@]+):(?<password>[^@]*)@(?<host>[^/?]+)/(?<db>[^?]*)\??(?<query>.*)$')
    if (-not $m.Success) { return $null }
    return @{
        user     = $m.Groups['user'].Value
        password = $m.Groups['password'].Value
        host     = $m.Groups['host'].Value
        db       = $m.Groups['db'].Value
        query    = $m.Groups['query'].Value
    }
}

# --------------------------------------------------------------- 0. tools ---
Banner "1/7  Tools check"
Say "  installer build 2 - running under PowerShell $($PSVersionTable.PSVersion)" DarkGray
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Die "uv is not installed. Run:  winget install astral-sh.uv   then open a NEW terminal and re-run this script."
}
Ok "uv $( (uv --version) -replace 'uv ', '' )"
if (-not (Get-Command node -ErrorAction SilentlyContinue)) {
    Die "Node.js is not installed. Run:  winget install OpenJS.NodeJS.LTS   then re-run this script."
}
$nodeVersion = [version]((node --version) -replace '^v', '')
if ($nodeVersion -lt [version]'22.0') { Die "Node.js >= 22 required (found $($nodeVersion))." }
Ok "node $(node --version)"
if (-not (Get-Command npm -ErrorAction SilentlyContinue)) { Die "npm not found next to Node.js." }
Ok "npm $(npm --version)"

# ------------------------------------------------------------- 1. extract ---
Banner "2/7  Extract release zip into $ProjectRoot"
$target = Join-Path $ProjectRoot 'marketpulse-ai'
if (Test-Path -LiteralPath (Join-Path $target 'backend\pyproject.toml')) {
    Warn "project already exists at $target - skipping extraction (delete the folder to force a fresh copy)"
} else {
    if (-not (Test-Path -LiteralPath $ZipPath)) {
        Die "zip not found: $ZipPath`nDownload MarketPulse-AI-v9.7.3.zip and pass -ZipPath if it is elsewhere."
    }
    New-Item -ItemType Directory -Path $ProjectRoot -Force | Out-Null
    $tmp = Join-Path $env:TEMP ("mpinstall_" + [guid]::NewGuid().ToString('N'))
    Expand-Archive -LiteralPath $ZipPath -DestinationPath $tmp -Force
    # The zip contains a single marketpulse-ai\ top folder; move it into place.
    $src = Join-Path $tmp 'marketpulse-ai'
    if (-not (Test-Path -LiteralPath $src)) { $src = $tmp }  # tolerate a flat zip
    Move-Item -LiteralPath $src -Destination $target
    Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
    Ok "extracted to $target"
}
$backend  = Join-Path $target 'backend'
$frontend = Join-Path $target 'frontend'

# ------------------------------------------------------------ 2. write env ---
Banner "3/7  Write backend\.env (real values, plain UTF-8)"
$envPath = Join-Path $backend '.env'
if (-not $UseLocalDatabase -and ($NeonPooled -eq '' -or $NeonDirect -eq '')) {
    if (Test-Path -LiteralPath $envPath) {
        Warn ".env already exists and no -NeonPooled/-NeonDirect given - keeping the existing file"
    } else {
        Die "Provide -NeonPooled and -NeonDirect (Neon Connect dialog: POOLED + DIRECT strings), or pass -UseLocalDatabase for the embedded zero-service database."
    }
} else {
    $mpDatabaseUrl = ''; $mpDirectUrl = ''; $mpProvisionUrl = ''; $mpWebhookUrl = ''
    $mpAppRole = ''; $mpAppPassword = ''
    if ($UseLocalDatabase) {
        Say "  local mode: embedded PostgreSQL (backend\data\localdb) - no Neon needed"
        Run-Step "backend dependencies + localdb extra (uv sync)" $backend 'uv' `
            @('sync', '--frozen', '--extra', 'localdb')
        Push-Location $backend
        try {
            # stdout only - the MP_* lines are printed to stdout. Do NOT merge
            # stderr into stdout here: under Windows PowerShell 5.1, merged
            # stderr combined with $ErrorActionPreference='Stop' turns every
            # stderr line into a terminating NativeCommandError.
            $startOutput = (& uv run python scripts/db/local_postgres.py start --env)
            if ($LASTEXITCODE -ne 0) { Die "local PostgreSQL failed to start - see the output above." }
        } finally { Pop-Location }
        foreach ($line in ($startOutput | Select-Object -Last 25)) {
            if ($line -match '^MP_DATABASE_URL=(.+)$')      { $mpDatabaseUrl  = $Matches[1].Trim() }
            if ($line -match '^MP_DATABASE_DIRECT_URL=(.+)$')   { $mpDirectUrl    = $Matches[1].Trim() }
            if ($line -match '^MP_DATABASE_PROVISION_URL=(.+)$'){ $mpProvisionUrl = $Matches[1].Trim() }
            if ($line -match '^MP_DATABASE_WEBHOOK_URL=(.+)$')  { $mpWebhookUrl   = $Matches[1].Trim() }
            if ($line -match '^MP_DB_APP_ROLE=(.+)$')           { $mpAppRole      = $Matches[1].Trim() }
            if ($line -match '^MP_DB_APP_PASSWORD=(.+)$')       { $mpAppPassword  = $Matches[1].Trim() }
        }
        if ($mpDatabaseUrl -eq '' -or $mpDirectUrl -eq '') {
            Die "local_postgres.py did not print the expected MP_DATABASE_URL / MP_DATABASE_DIRECT_URL lines."
        }
        Ok "embedded PostgreSQL running (data under backend\data\localdb)"
    } else {
        foreach ($pair in @(@('pooled', $NeonPooled), @('direct', $NeonDirect))) {
            if ($pair[1] -notmatch '^\s*postgresql(\+psycopg)?://') { Die "-Neon$($pair[0]) must be a postgresql:// URL" }
            if ($pair[1] -notmatch 'sslmode=') {
                Warn "no sslmode in the $($pair[0]) URL - Neon requires TLS; appending sslmode=require"
                $joiner = if ($pair[1].Contains('?')) { '&' } else { '?' }
                if ($pair[0] -eq 'pooled') { $NeonPooled = $NeonPooled + $joiner + 'sslmode=require' }
                else { $NeonDirect = $NeonDirect + $joiner + 'sslmode=require' }
            }
        }
        $pP = Parse-Postgres $NeonPooled
        $pD = Parse-Postgres $NeonDirect
        if (-not $pP -or -not $pD) { Die "could not parse the Neon URLs (user:pass@host/db shape required)." }
        if ($pP.host -notmatch 'pooler') { Warn "pooled host has no '-pooler' - double-check you copied Neon's POOLED string" }
        if ($pD.host -match 'pooler')    { Warn "direct host contains '-pooler' - migrations need the DIRECT (owner) string" }
        $mpDirectUrl = $NeonDirect
        if ($pP.user -eq 'marketpulse_app') {
            # The pasted pooled string already connects as the least-privilege role.
            $mpDatabaseUrl = $NeonPooled
            $mpAppRole = $pP.user
            $mpAppPassword = $pP.password
        } else {
            # The pasted strings connect as the OWNER. The API must run as the
            # narrow NOBYPASSRLS marketpulse_app role, so derive the pooled app
            # URL from the same host/db and let bootstrap_app_role.py create the
            # role with this fresh password (owner URL stays migrations-only).
            $pwBytes = New-RandomBytes 24
            $mpAppPassword = [Convert]::ToBase64String($pwBytes).Replace('+', 'A').Replace('/', 'B')
            $mpAppRole = 'marketpulse_app'
            $query = if ($pP.query) { '?' + $pP.query } else { '' }
            $mpDatabaseUrl = "postgresql://$mpAppRole`:$mpAppPassword@$($pP.host)/$($pP.db)$query"
            Say "  deriving MP_DATABASE_URL as the marketpulse_app role (owner URL kept for migrations only)"
        }
        $mpProvisionUrl = $ProvisionUrl
        $mpWebhookUrl = $WebhookUrl
    }

    # Values that must NEVER rotate across re-runs (read from an existing .env
    # if present): rotating MP_CREDENTIALS_KEY makes credentials already stored
    # in the database unreadable, and dropping MP_LLM_API_KEY would silently
    # turn the AI Analyst back into deterministic mode. (.env.example lines
    # 99-103 document the key-stability requirement.)
    $existingKey = ''; $existingGroq = ''
    if (Test-Path -LiteralPath $envPath) {
        foreach ($line in [System.IO.File]::ReadAllLines($envPath)) {
            if ($line -match '^MP_CREDENTIALS_KEY=(\S+)\s*$') { $existingKey  = $Matches[1].Trim() }
            if ($line -match '^MP_LLM_API_KEY=(\S+)\s*$')     { $existingGroq = $Matches[1].Trim() }
        }
    }

    # Fernet key = 32 random bytes, url-safe base64 (identical to
    # cryptography.fernet.Fernet.generate_key()), generated with the OS CSPRNG
    # so no dependency ordering matters. Reused when the file already has one.
    $fernetKey = $existingKey
    if (-not $fernetKey) {
        $keyBytes = New-RandomBytes 32
        $fernetKey = [Convert]::ToBase64String($keyBytes).Replace('+', '-').Replace('/', '_')
    } else {
        Warn "reusing the existing MP_CREDENTIALS_KEY (rotating it would break stored credentials)"
    }
    if ($fernetKey.Length -ne 44) { Die "Fernet key has unexpected length $($fernetKey.Length) (expected 44)." }
    if ($GroqKey -eq '' -and $existingGroq -ne '') {
        Warn "keeping the existing MP_LLM_API_KEY (pass -GroqKey to change it)"
        $GroqKey = $existingGroq
    }

    # Build the file content from the shipped template so every documented key
    # exists, then override the values we manage. Written as UTF-8 WITHOUT BOM:
    # a UTF-16 or BOM-poisoned .env is the classic Windows silent failure.
    $examplePath = Join-Path $backend '.env.example'
    $lines = New-Object 'System.Collections.Generic.List[string]'
    if (Test-Path -LiteralPath $examplePath) {
        foreach ($line in [System.IO.File]::ReadAllLines($examplePath)) {
            if ($line -match '^(MP_DATABASE_URL|MP_DATABASE_DIRECT_URL|MP_DATABASE_PROVISION_URL|MP_DATABASE_WEBHOOK_URL|MP_DB_APP_ROLE|MP_DB_APP_PASSWORD|MP_LLM_API_KEY|MP_CREDENTIALS_KEY)\s*=') { continue }
            $lines.Add($line)
        }
    }
    $lines.Add("MP_DATABASE_URL=$mpDatabaseUrl")
    $lines.Add("MP_DATABASE_DIRECT_URL=$mpDirectUrl")
    if ($mpProvisionUrl -ne '') { $lines.Add("MP_DATABASE_PROVISION_URL=$mpProvisionUrl") }
    if ($mpWebhookUrl   -ne '') { $lines.Add("MP_DATABASE_WEBHOOK_URL=$mpWebhookUrl") }
    if ($mpAppRole -ne '')      { $lines.Add("MP_DB_APP_ROLE=$mpAppRole") }
    if ($mpAppPassword -ne '')  { $lines.Add("MP_DB_APP_PASSWORD=$mpAppPassword") }
    $lines.Add("MP_CREDENTIALS_KEY=$fernetKey")
    if ($GroqKey -ne '') { $lines.Add("MP_LLM_API_KEY=$GroqKey") }
    $lines.Add("MP_DB_KEEPALIVE_SECONDS=60")
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($envPath, ($lines -join "`r`n") + "`r`n", $utf8NoBom)
    Ok ".env written ($((Get-Item $envPath).Length) bytes, UTF-8 no BOM)"
}

# -------------------------------------------------------------- 3. install ---
Banner "4/7  Install dependencies (exactly once; reused on every re-run)"
if (Test-Path -LiteralPath (Join-Path $backend '.venv')) {
    Warn "backend\.venv exists - uv sync re-verifies quickly against uv.lock"
}
# Local mode needs the bundled-postgres extra; hosted mode does not. The same
# extra set is used on every re-run so a later plain sync can never strip it.
if ($UseLocalDatabase) {
    Run-Step "backend dependencies (uv sync --extra localdb)" $backend 'uv' `
        @('sync', '--frozen', '--extra', 'localdb')
} else {
    Run-Step "backend dependencies (uv sync --frozen)" $backend 'uv' @('sync', '--frozen')
}
if (Test-Path -LiteralPath (Join-Path $frontend 'node_modules')) {
    Warn "frontend\node_modules exists - npm ci would rebuild it; skipping (delete node_modules to force)"
} else {
    Run-Step "frontend dependencies (npm ci)" $frontend 'npm' @('ci')
}

# ---------------------------------------------------- 4. database bootstrap --
Banner "5/7  Database: roles + migrations"
Run-Step "app-role bootstrap (creates the NOBYPASSRLS marketpulse_app role)" $backend 'uv' `
    @('run', 'python', 'scripts/db/bootstrap_app_role.py')
if ($ProvisionUrl -ne '' -and $WebhookUrl -ne '') {
    Run-Step "runtime-role bootstrap (marketpulse_provisioner + marketpulse_webhook)" $backend 'uv' `
        @('run', 'python', 'scripts/db/bootstrap_runtime_roles.py')
}
Run-Step "migrations (alembic upgrade head)" $backend 'uv' @('run', 'alembic', 'upgrade', 'head')

# ------------------------------------------------------------- 5. doctor -----
Banner "6/7  Setup doctor"
Run-Step "scripts/check_setup.py (env, connectivity, roles, schema head)" $backend 'uv' `
    @('run', 'python', 'scripts/check_setup.py')

# ------------------------------------------------------------- 6. tests ------
Banner "7/7  Release gates"
if ($SkipTests) {
    Warn "tests skipped (-SkipTests); the stack itself was verified by the doctor"
} else {
    Run-Step "backend unit suite (uv run pytest)" $backend 'uv' @('run', 'pytest', '-q')
    Run-Step "frontend lint" $frontend 'npm' @('run', 'lint')
    Run-Step "frontend typecheck" $frontend 'npm' @('run', 'typecheck')
    Run-Step "frontend tests (vitest)" $frontend 'npm' @('test')
    Run-Step "frontend production build" $frontend 'npm' @('run', 'build')
}

# ------------------------------------------------------------- 7. summary ----
Write-Host ""
Say "INSTALL COMPLETE" Green
Say "  project : $target"
Say "  env     : $envPath"
Write-Host ""
Say "Start the stack (four windows):"
Say "    cd $target"
Say "    .\start_demo.cmd"
Say "Then open http://localhost:5173 and register your workspace owner."
Write-Host ""
Say "Useful verification commands (never reinstall):"
Say "    cd $backend   ; uv run pytest            # backend unit tests"
Say "    cd $backend   ; uv run python scripts/check_setup.py"
Say "    cd $frontend  ; npm test                 # frontend tests"
Say "    cd $frontend  ; npm run build"
Write-Host ""
Say "Deploy to Render: commit the folder to GitHub, then Render dashboard ->"
Say "New -> Blueprint, and fill the sync:false secrets (see README.md)."
