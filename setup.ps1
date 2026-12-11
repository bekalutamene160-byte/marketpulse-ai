# =============================================================================
# MarketPulse AI - one-command guided setup (Windows PowerShell 5.1 or newer)
#
# Run it from the folder that directly contains backend\, frontend\,
# nexatech-store\  (the extracted zip root):
#
#     .\setup.cmd                    (double-clickable shim, or:)
#     powershell -ExecutionPolicy Bypass -File .\setup.ps1
#
# What it does, in order:
#   1. verifies the extracted layout (catches a wrong / stale zip)
#   2. removes a stray backend\marketpulse-ai copy left by an accidental
#      re-extract INSIDE backend (it breaks pytest collection)
#   3. checks uv and Node/npm and tells you exactly how to install them
#   4. asks THREE questions and accepts the paste shapes you actually have:
#        - Neon "Pooled connection" string   (a doubled  KEY=URL  prefix is ok)
#        - Neon "Direct connection" string   (host without -pooler)
#        - Redis URL                          (a full `redis-cli --tls -u ...`
#                                              command is fine; redis:// is
#                                              switched to rediss:// for TLS)
#      If both pasted strings use the SAME role - Neon's Connect dialog default
#      (the owner role) - setup creates a dedicated least-privilege app role
#      (NOBYPASSRLS) for you and rewrites the pooled URL to use it, so no
#      manual role setup in the Neon console is ever needed. Otherwise the
#      application role and its password are DERIVED from the pooled URL, so
#      the two can never disagree. A Fernet key is generated for you.
#   5. writes backend\.env (UTF-8, no BOM) from backend\.env.example
#   6. runs the whole exit-gate chain: doctor, role bootstrap, migrations,
#      unit tests, live-database tests, the demo store suite, and the
#      frontend lint/typecheck/tests - stopping at the first failure with a
#      targeted hint.
#
# Re-running is safe: press Enter at any prompt to keep the value already
# stored in backend\.env (the Fernet key is ALWAYS kept - regenerating it
# would make already-stored store credentials unreadable).
#
# Secrets typed here go ONLY into backend\.env (git-ignored). Nothing is sent
# anywhere; no value is echoed back in full.
# =============================================================================

param(
    [switch]$SkipTests   # skip the test suites (env + bootstrap + migrations still run)
)

$ErrorActionPreference = 'Stop'
$script:anyFail = $false
$script:results = New-Object System.Collections.Generic.List[string]

function Banner([string]$text) {
    Write-Host ""
    Write-Host "=====================================================================" -ForegroundColor Cyan
    Write-Host ("  " + $text) -ForegroundColor Cyan
    Write-Host "=====================================================================" -ForegroundColor Cyan
}

function Die([string]$msg) {
    Write-Host ""
    Write-Host "[FAIL] $msg" -ForegroundColor Red
    exit 1
}

function Quote([string]$v) {
    # .env values with spaces / # / quotes need quoting for python-dotenv.
    if ($v -match "[\s#']") {
        if ($v.Contains('"')) { return "'" + $v + "'" }
        return '"' + $v + '"'
    }
    return $v
}

function Unquote([string]$v) {
    if ($v.Length -ge 2 -and $v[0] -eq $v[-1] -and ($v[0] -eq '"' -or $v[0] -eq "'")) {
        return $v.Substring(1, $v.Length - 2)
    }
    return $v
}

function Read-SecretText([string]$prompt) {
    # Read-Host without -AsSecureString echoes pasted database/Redis credentials
    # into the console transcript. Convert only in memory so secrets are not
    # displayed while the operator pastes them.
    $secure = Read-Host -Prompt $prompt -AsSecureString
    $pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try {
        return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer)
    } finally {
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer)
        if ($secure) { $secure.Dispose() }
    }
}

function Mask-Postgres([string]$url) {
    return ($url -replace '^(postgres(ql)?://[^:@/]+:)[^@]+(@.*)$', '$1***$3')
}

function Mask-Redis([string]$url) {
    return ($url -replace '^(rediss?://[^:@/]+:)[^@]+(@.*)$', '$1***$2')
}

$PG_RE = '^postgres(?:ql)?://(?<user>[^:@]+)(?::(?<password>[^@]*))?@(?<host>[^/]+)/(?<db>[^?\s]+)(?<query>\?.*)?$'

function Parse-Postgres([string]$url) {
    if ($url -match $PG_RE) { return $Matches }
    return $null
}

function Clean-PostgresPaste([string]$raw) {
    # Tolerate 'MP_DATABASE_URL=postgresql://...', psql command wrappers, quotes.
    $v = $raw.Trim().Trim('"').Trim("'")
    if ($v -notmatch $PG_RE) {
        $i = $v.ToLower().IndexOf('postgres')
        if ($i -ge 0) { $v = $v.Substring($i) }
        $v = $v.Trim().Trim('"').Trim("'")
    }
    if ($v -match $PG_RE) { return $v }
    return $null
}

# ------------------------------------------------------------------ version
# v9.5: the banner and the source-gate below are DERIVED from the extracted
# sources themselves. The v9.4.3 incident shipped setup.ps1 with a gate
# hard-coded to the 'v9' build-tag family while __init__.py carried
# 'final-impl-1' - setup refused the very zip it shipped in. The gate now
# reads backend/src/marketpulse/__init__.py and backend/pyproject.toml and
# only insists they AGREE (version lock-step) plus the three marker fixes,
# so it can never reject its own build again.
if (-not $PSScriptRoot) {
    Die "Run this script from its own folder:  powershell -ExecutionPolicy Bypass -File .\setup.ps1"
}
$buildPy  = Join-Path $PSScriptRoot 'backend\src\marketpulse\__init__.py'
$pyproject = Join-Path $PSScriptRoot 'backend\pyproject.toml'
$versionLine = (Select-String -LiteralPath $buildPy -Pattern '^__version__\s*=\s*"[^"]+"').Line
$buildLine   = (Select-String -LiteralPath $buildPy -Pattern '^__build__\s*=\s*"[^"]+"').Line
if (-not $versionLine -or -not $buildLine) {
    Die ("The extracted backend is missing its version/build stamps " +
         "(backend\src\marketpulse\__init__.py). The zip is incomplete - " +
         "re-extract it and run setup again.")
}
$appVersion = [regex]::Match($versionLine, '"([^"]+)"').Groups[1].Value
$appBuild   = [regex]::Match($buildLine,   '"([^"]+)"').Groups[1].Value
$pyVersion  = [regex]::Match(
    (Select-String -LiteralPath $pyproject -Pattern '^version\s*=\s*"[^"]+"').Line,
    '"([^"]+)"'
).Groups[1].Value
if ($appVersion -ne $pyVersion) {
    Die ("Version lock-step broken: __init__.py says '$appVersion' but pyproject.toml " +
         "says '$pyVersion'. This zip was assembled incorrectly - re-download it.")
}
Banner ("MarketPulse AI setup  v" + $appVersion + "  (build " + $appBuild + ")")
Write-Host ("  Extracted sources: MarketPulse v" + $appVersion + ", build '" + $appBuild + "' (stamps agree with pyproject.toml).") -ForegroundColor DarkCyan
Write-Host "  v9.7 highlights: LOCAL PostgreSQL mode (embedded, zero hosted services:" -ForegroundColor DarkCyan
Write-Host "  no Neon cold starts, no Upstash quotas), page AI summaries fixed and made" -ForegroundColor DarkCyan
Write-Host "  insight-rich, competitor verification no longer dead-ends on robots.txt," -ForegroundColor DarkCyan
Write-Host "  and a professionalized UI. Choose L at the database prompt for local mode." -ForegroundColor DarkCyan

# ------------------------------------------------------------------ step 1
Banner "1/9  Checking the extracted project layout"
$Root = $PSScriptRoot
if (-not $Root) {
    Die "Run this script from its own folder:  powershell -ExecutionPolicy Bypass -File .\setup.ps1"
}
$backend  = Join-Path $Root 'backend'
$frontend = Join-Path $Root 'frontend'
$store    = Join-Path $Root 'nexatech-store'
$docsDir  = Join-Path $Root 'docs'
foreach ($d in @($backend, $frontend, $store, $docsDir)) {
    if (-not (Test-Path -LiteralPath $d)) {
        Die "Missing folder: $d`nThis extraction is incomplete. Re-extract the current MarketPulse-AI zip to a clean folder (the zip already contains the project root), then run this script from that folder."
    }
}
Write-Host "[ OK ] backend\  frontend\  nexatech-store\  docs\ all present"

# v6 source markers: prove the extracted sources REALLY carry this delivery's
# fixes. The v5 incident shipped correct files whose absence on disk (a stale
# extraction) could not be detected until the API misbehaved - now setup refuses
# to run against stale code instead of debugging it three steps later.
$cookiesPy = Join-Path $backend 'src\marketpulse\core\cookies.py'
$resolverPy = Join-Path $backend 'src\marketpulse\infrastructure\tenancy\session_resolver.py'
$apiSourcesPy = Join-Path $backend 'src\marketpulse\api\v1\routers\api_sources.py'
foreach ($f in @($buildPy, $cookiesPy, $resolverPy, $apiSourcesPy)) {
    if (-not (Test-Path -LiteralPath $f)) { Die "Missing source file: $f - the zip is incomplete or an old extraction shadowed it." }
}
if (-not (Select-String -LiteralPath $cookiesPy -Pattern 'Hand-rolled' -Quiet)) {
    Die "The extracted backend lacks the v5/v6 cookie-parser fix (core\cookies.py).`nDelete the marketpulse-ai folder, re-extract the current MarketPulse-AI zip with -Force, and run setup again."
}
if (-not (Select-String -LiteralPath $resolverPy -Pattern '_bearer_header' -Quiet)) {
    Die "The extracted backend lacks the v6 Bearer-fallback resolver (tenancy\session_resolver.py).`nDelete the marketpulse-ai folder, re-extract the current MarketPulse-AI zip with -Force, and run setup again."
}
if (-not (Select-String -LiteralPath $apiSourcesPy -Pattern 'absolute_webhook_url' -Quiet)) {
    Die "The extracted backend lacks the v7 absolute-webhook-URL fix (api\v1\routers\api_sources.py).`nDelete the marketpulse-ai folder, re-extract the current MarketPulse-AI zip with -Force, and run setup again."
}
Write-Host ("[ OK ] sources verified (version " + $appVersion + " / build " + $appBuild + ", cookie parser, Bearer fallback, absolute webhook URL all present)")

$stray = Join-Path $backend 'marketpulse-ai'
if (Test-Path -LiteralPath $stray) {
    Remove-Item -LiteralPath $stray -Recurse -Force
    Write-Host "[ OK ] removed stray nested copy backend\marketpulse-ai (from an accidental re-extract inside backend)"
}

# ------------------------------------------------------------------ step 2
Banner "2/9  Checking prerequisites"
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Die ("uv was not found. Install it, then run this script again:`n" +
         "        powershell -c `"irm https://astral.sh/uv/install.ps1 | iex`"`n" +
         "    (or:  winget install astral-sh.uv )")
}
if (-not (Get-Command node -ErrorAction SilentlyContinue) -or
    -not (Get-Command npm  -ErrorAction SilentlyContinue)) {
    Die "Node.js / npm not found. Install Node 22.22.2+, 24.15.0+, or 26+ from https://nodejs.org, then run this script again."
}
$nodeVer = (& node -v)
$nodeVersion = [version]($nodeVer -replace '^v', '')
$nodeSupported = (
    ($nodeVersion.Major -eq 22 -and $nodeVersion -ge [version]'22.22.2') -or
    ($nodeVersion.Major -eq 24 -and $nodeVersion -ge [version]'24.15.0') -or
    ($nodeVersion.Major -ge 26)
)
if (-not $nodeSupported) {
    Die "Node $nodeVer is outside the locked frontend dependency range. Install Node 22.22.2+, 24.15.0+, or 26+ and re-run this script."
} else {
    Write-Host "[ OK ] uv, node $nodeVer, npm"
}

# ------------------------------------------------------------------ step 3
Banner "3/9  Collecting your connection details (Enter keeps an existing value)"
$envPath = Join-Path $backend '.env'
$existing = @{}
if (Test-Path -LiteralPath $envPath) {
    foreach ($line in [System.IO.File]::ReadAllLines($envPath)) {
        $t = $line.Trim()
        if ($t -eq '' -or $t.StartsWith('#')) { continue }
        $i = $t.IndexOf('=')
        if ($i -gt 0) { $existing[$t.Substring(0, $i).Trim()] = (Unquote $t.Substring($i + 1).Trim()) }
    }
    Write-Host "[ OK ] found existing backend\.env - press Enter at any prompt to keep its value"
}

$mpPooled   = $null
$mpDirect   = $null
$mpRole     = $null
$mpRolePw   = $null
$mpProvision = $existing['MP_DATABASE_PROVISION_URL']
$mpWebhook   = $existing['MP_DATABASE_WEBHOOK_URL']
$localDbMode = $false

# --- v9.7: the DATABASE chooser -------------------------------------------
# LOCAL mode boots a REAL PostgreSQL server on this machine using binaries the
# pgserver pip package bundles (Windows/macOS/Linux, no admin rights, no
# Docker). It is the recommended default: zero cold starts, zero quotas, zero
# hosted accounts, and the data stays on your disk. HOSTED mode keeps Neon /
# Supabase / RDS / any managed PostgreSQL: paste your URLs as before.
$localHint = if ($existing['MP_DATABASE_URL'] -match '^postgresql://[^@]+@127\.0\.0\.1:\d+/') {
    ' (your current .env points at the LOCAL database)'
} else { '' }
Write-Host ""
Write-Host "  Database backend:"
Write-Host "    [L] LOCAL PostgreSQL (embedded - recommended: no account, works offline, no cold starts)$localHint"
Write-Host "    [H] HOSTED Postgres (Neon / Supabase / RDS - paste your connection URLs)"
$dbChoice = ''
while ($dbChoice -notmatch '^[LH]$') {
    $dbChoice = (Read-Host "Choose the database [L]").Trim().ToUpper()
    if ($dbChoice -eq '') { $dbChoice = 'L' }
}
if ($dbChoice -eq 'L') {
    $localDbMode = $true
    Banner "LOCAL PostgreSQL (embedded)"
    Write-Host "  Installing the bundled PostgreSQL binaries (one-time download, ~40 MB)..."
    Push-Location -LiteralPath $backend
    try { & uv sync --frozen --extra localdb } finally { Pop-Location }
    if ($LASTEXITCODE -ne 0) {
        Die "Could not install the localdb extra. Check your internet connection and re-run .\setup.ps1 (or choose H and use a hosted database)."
    }
    Write-Host "  [ OK ] bundled PostgreSQL binaries ready (real PostgreSQL 16 - RLS, JSONB, all of it)"
    Write-Host "  Starting the local database (data lives in backend\data\localdb - git-ignored)..."
    $localEnv = @{}
    $localOut = ''
    $prevEa = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        Push-Location -LiteralPath $backend
        try { $localOut = (& uv run --no-sync python scripts/db/local_postgres.py start --env 2>$null) } finally { Pop-Location }
    } finally { $ErrorActionPreference = $prevEa }
    $localOut | Where-Object { $_ -match '^MP_' } | ForEach-Object {
        $i = $_.IndexOf('=')
        if ($i -gt 0) { $localEnv[$_.Substring(0, $i)] = $_.Substring($i + 1) }
    }
    if (-not $localEnv['MP_DATABASE_URL']) {
        Die ("The local database did not start:`n$localOut`nRe-run .\setup.ps1, or choose H to use a hosted Postgres instead.")
    }
    $mpPooled    = $localEnv['MP_DATABASE_URL']
    $mpDirect    = $localEnv['MP_DATABASE_DIRECT_URL']
    $mpProvision = $localEnv['MP_DATABASE_PROVISION_URL']
    $mpWebhook   = $localEnv['MP_DATABASE_WEBHOOK_URL']
    $mpRole      = $localEnv['MP_DB_APP_ROLE']
    $mpRolePw    = $localEnv['MP_DB_APP_PASSWORD']
    Write-Host ("  [ OK ] local PostgreSQL ready: " + (Mask-Postgres $mpPooled))
    Write-Host "        - same engine Neon runs (RLS / JSONB / SKIP LOCKED), zero cold starts"
    Write-Host "        - full role separation: marketpulse_app / provisioner / webhook (NOBYPASSRLS)"
    Write-Host "        - stop/start anytime:  uv run python scripts/db/local_postgres.py stop|start"
    Write-Host "        - to move to hosted later: re-run setup and choose H"
}

if (-not $localDbMode) {
# --- pooled URL ---
while ($true) {
    if ($existing['MP_DATABASE_URL']) {
        Write-Host ("  current pooled: " + (Mask-Postgres $existing['MP_DATABASE_URL']))
    }
    $raw = Read-SecretText "Paste the Neon POOLED connection string (input is hidden)"
    if (-not $raw -and $existing['MP_DATABASE_URL']) { $mpPooled = $existing['MP_DATABASE_URL']; break }
    $v = if ($raw) { Clean-PostgresPaste $raw } else { $null }
    if (-not $v) {
        Write-Host "  Could not find a postgresql:// URL in that. Paste the whole line - a doubled MP_DATABASE_URL= prefix is fine." -ForegroundColor Yellow
        continue
    }
    $mpPooled = $v
    break
}

# --- direct URL ---
while ($true) {
    if ($existing['MP_DATABASE_DIRECT_URL']) {
        Write-Host ("  current direct: " + (Mask-Postgres $existing['MP_DATABASE_DIRECT_URL']))
    }
    $raw = Read-SecretText "Paste the Neon DIRECT connection string (owner role; input is hidden)"
    if (-not $raw -and $existing['MP_DATABASE_DIRECT_URL']) { $mpDirect = $existing['MP_DATABASE_DIRECT_URL']; break }
    $v = if ($raw) { Clean-PostgresPaste $raw } else { $null }
    if (-not $v) {
        Write-Host "  Could not find a postgresql:// URL in that. Paste the whole line." -ForegroundColor Yellow
        continue
    }
    $mpDirect = $v
    break
}

$pP = Parse-Postgres $mpPooled
$pD = Parse-Postgres $mpDirect
if (-not $pP -or -not $pD) { Die "Internal error: collected URLs no longer parse." }

if ($pP['host'] -eq $pD['host'] -and $pP['user'] -eq $pD['user']) {
    # ------------------------------------------------ local-Postgres branch
    Banner "Local PostgreSQL detected (same URL for both)"
    Write-Host "  Both strings are the same single-URL setup. The app role and its"
    Write-Host "  password will be created for you; the pooled URL is derived automatically."
    $mpRole = Read-Host "Application role name [Enter = marketpulse_app]"
    if (-not $mpRole) { $mpRole = 'marketpulse_app' }
    $gen = $null
    if ($existing['MP_DB_APP_PASSWORD']) { $gen = $existing['MP_DB_APP_PASSWORD'] } else {
        $bytes = New-Object byte[] 24
        for ($i = 0; $i -lt 24; $i++) { $bytes[$i] = (Get-Random -Minimum 0 -Maximum 256) }
        $gen = [Convert]::ToBase64String($bytes).Replace('+','A').Replace('/','B')
    }
    $pw = Read-SecretText "Application role password [Enter = keep/generate one; input is hidden]"
    if (-not $pw) { $pw = $gen }
    $mpRolePw = $pw
    $q = $pD['query']
    if (-not $q) { $q = '' }
    $mpPooled = ("postgresql://" + $mpRole + ":" + $pw + "@" + $pD['host'] + "/" + $pD['db'] + $q)
} else {
    # ------------------------------------------------ Neon branch
    if ($pP['host'] -notmatch 'pooler' -and $pP['host'] -notmatch 'localhost|127\.0\.0\.1') {
        Write-Host "  [WARN] pooled host does not contain '-pooler' - is this really Neon's POOLED string?" -ForegroundColor Yellow
        if ((Read-Host "  Use it anyway? y/n") -notmatch '^(y|yes)$') { Die "Re-run and paste the 'Pooled connection' string from the Neon Connect dialog." }
    }
    if ($pD['host'] -match 'pooler') {
        Write-Host "  [WARN] direct host contains '-pooler' - migrations need the DIRECT string (no -pooler)." -ForegroundColor Yellow
        if ((Read-Host "  Use it anyway? y/n") -notmatch '^(y|yes)$') { Die "Re-run and paste the 'Direct connection' string from the Neon Connect dialog." }
    }
    # Neon databases created through the console dashboard can be owned by Neon's
    # internal 'authenticator' role: the pasted strings connect fine, but every
    # CREATE fails and nothing can repair that from our side. Probe writability
    # and, if needed, switch both URLs to the branch's default database (neondb).
    Write-Host "  [i] checking that the target database accepts table creation (first run prepares the backend venv - can take a minute)..."
    Push-Location -LiteralPath $backend
    $prevEa = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $probeOut = (& uv run python scripts/db/probe_schema.py $mpDirect 'neondb' |
                     Select-Object -Last 1)
    } finally {
        $ErrorActionPreference = $prevEa
        Pop-Location
    }
    $probe = $null
    try { $probe = ("$probeOut" | ConvertFrom-Json) } catch { $probe = $null }
    if ($probe -and (-not $probe.ok)) {
        if ($probe.switch_to) {
            Write-Host ("  [i] database '" + $pD['db'] + "' does not allow this role to create tables -") -ForegroundColor Yellow
            Write-Host "      a Neon dashboard-created database is owned by Neon's internal role." -ForegroundColor Yellow
            Write-Host ("      Switching both URLs to the default database '" + $probe.switch_to + "'.") -ForegroundColor Yellow
            $mpPooled = ($mpPooled -replace '(?<=/)[^/?]+(?=\?|$)', $probe.switch_to)
            $mpDirect = ($mpDirect -replace '(?<=/)[^/?]+(?=\?|$)', $probe.switch_to)
            $pP = Parse-Postgres $mpPooled
            $pD = Parse-Postgres $mpDirect
            if (-not $pP -or -not $pD) { Die "Internal error: URL rewrite after the database probe failed." }
        } else {
            Die ("The database '" + $pD['db'] + "' does not allow this role to create tables (" + $probe.reason + ").`n" +
                 "On Neon: open your project -> Connect -> copy the strings for the branch's DEFAULT database" + "`n" +
                 "(usually 'neondb') from the 'Pooled connection' and 'Direct connection' tabs, then re-run.")
        }
    }
    if ($pP['user'] -eq $pD['user']) {
        # Both strings use the SAME role - Neon's Connect dialog default (the
        # owner role). The app must never run as the owner (BYPASSRLS would
        # void tenant isolation), so setup switches to a dedicated least-
        # privilege role: bootstrap_app_role.py (step 6) creates it against the
        # direct (owner) connection, and the pooled URL is rewritten to use it.
        Write-Host ("  [i] both strings use role '" + $pP['user'] + "' - the owner role (Neon's default).") -ForegroundColor Yellow
        Write-Host "      The app gets its own NOBYPASSRLS role instead - created automatically." -ForegroundColor Yellow
        $mpRole = 'marketpulse_app'
        $entered = Read-Host "Application role name to create [Enter = marketpulse_app]"
        if ($entered) { $mpRole = $entered }
        $bytes = New-Object byte[] 24
        for ($i = 0; $i -lt 24; $i++) { $bytes[$i] = (Get-Random -Minimum 0 -Maximum 256) }
        $mpRolePw = [Convert]::ToBase64String($bytes).Replace('+','A').Replace('/','B')
        $q = $pP['query']
        if (-not $q) { $q = '' }
        $mpPooled = ("postgresql://" + $mpRole + ":" + $mpRolePw + "@" + $pP['host'] + "/" + $pP['db'] + $q)
        Write-Host ("  [ OK ] pooled URL rewritten for role '" + $mpRole + "' (host and database unchanged)")
    } else {
        # role + password DERIVED from the pooled URL: they can never disagree.
        $mpRole = $pP['user']
        $mpRolePw = $pP['password']
        Write-Host ("  [ OK ] app role '" + $mpRole + "' and its password derived from the pooled URL")
    }
}  # closes the pooled==direct if/else

}  # end HOSTED database prompts (the if (-not $localDbMode) wrapper)

# --- Redis URL (OPTIONAL since v9.6) ---
# Enter with no URL = thread mode: the worker runs without any Redis (the
# dispatcher + consumers live in the worker process, durable state is all in
# PostgreSQL). That is the recommended default for the demo and single-box
# deployments - free-tier command quotas can never be exhausted again.
# Enter KEEPS an existing value, exactly like every other prompt here.
$mpRedis = $existing['MP_REDIS_URL']
if (-not $mpRedis) { $mpRedis = $null }
if ($mpRedis) {
    Write-Host ("  current redis: " + (Mask-Redis $mpRedis))
}
$raw = Read-SecretText 'Redis URL (input is hidden; Enter = keep current / thread mode)'
if ($raw) {
    $m = [regex]::Match($raw, '(rediss?://\S+)')
    while ($raw -and -not $m.Success) {
        Write-Host "  Could not find a redis:// or rediss:// URL in that - paste the whole line." -ForegroundColor Yellow
        $raw = Read-SecretText 'Redis URL (input is hidden; Enter = keep current / thread mode)'
        if ($raw) { $m = [regex]::Match($raw, '(rediss?://\S+)') }
    }
    if ($m.Success) {
        $v = $m.Groups[1].Value.TrimEnd('.', ')', ',', '"', "'")
        if ($v.StartsWith('redis://') -and $v -notmatch '^rediss?://(localhost|127\.0\.0\.1)') {
            $v = 'rediss://' + $v.Substring(8)
            Write-Host "  [i] switched scheme to rediss:// (TLS - required by Upstash / Redis Cloud)"
        }
        $mpRedis = $v
    }
}
if ("$mpRedis" -eq '') {
    Write-Host "  [ OK ] no Redis - the worker will run in THREAD MODE (in-process queue against" -ForegroundColor DarkCyan
    Write-Host "        PostgreSQL; zero external brokers, zero command quotas). To use Redis" -ForegroundColor DarkCyan
    Write-Host "        later, re-run setup and paste a URL." -ForegroundColor DarkCyan
} else {
    # v9.6.1: probe the Redis BEFORE writing it into .env. The live incident:
    # an Upstash free tier already over quota (Usage 500002 > Limit 500000)
    # was kept at the prompt, the worker then sat on a dead broker and every
    # workflow feature silently stopped. One PING via the backend venv turns
    # that into a clear recommendation up front. (The worker ALSO self-heals
    # to thread mode at boot now - this just avoids the surprise entirely.)
    Write-Host "  [i] checking that Redis answers PING (up to 10 seconds)..."
    $probeScript = @'
import sys
from urllib.parse import urlparse, unquote
import redis
url = sys.argv[1]
password = unquote(urlparse(url).password or "") or None
client = redis.Redis(
    host=urlparse(url).hostname or "localhost",
    port=urlparse(url).port or 6379,
    username=urlparse(url).username,
    password=password,
    ssl=url.startswith("rediss://"),
    socket_connect_timeout=5,
    socket_timeout=5,
)
try:
    client.ping()
    print("OK")
except redis.exceptions.ResponseError as exc:
    print("QUOTA:" + str(exc)[:300])
except Exception as exc:  # DNS, TLS, timeout, auth: the URL is unusable
    print("UNREACHABLE:" + type(exc).__name__)
'@
    $probeFile = Join-Path $env:TEMP 'mp_redis_probe.py'
    [System.IO.File]::WriteAllText($probeFile, $probeScript)
    $probeOut = ''
    try {
        Push-Location -LiteralPath $backend
        try { $probeOut = (& uv run --no-sync python $probeFile $mpRedis 2>$null | Select-Object -First 1) } finally { Pop-Location }
    } catch { $probeOut = 'UNREACHABLE:probe-launch-failed' }
    Remove-Item -LiteralPath $probeFile -Force -ErrorAction SilentlyContinue
    if ("$probeOut" -like 'OK') {
        Write-Host "  [ OK ] Redis answered PING - the worker will use the broker (Redis transport)." -ForegroundColor Green
    } else {
        if ("$probeOut" -like 'QUOTA:*') {
            Write-Host ("  [WARN] Redis is OVER QUOTA and refused the command: " + $probeOut.Substring(6)) -ForegroundColor Yellow
        } else {
            Write-Host ("  [WARN] Redis did not answer PING (" + $probeOut + ").") -ForegroundColor Yellow
        }
        Write-Host "        A dead/quota-exhausted Redis means the worker would sit idle:" -ForegroundColor Yellow
        Write-Host "        trends, customer voice, competitor discovery and AI analyst tools" -ForegroundColor Yellow
        Write-Host "        would all stop processing. The worker self-heals to THREAD MODE at" -ForegroundColor Yellow
        Write-Host "        boot in that case, but we can just configure it now." -ForegroundColor Yellow
        $answer = Read-Host "Switch to THREAD MODE (no Redis needed; recommended) [Y/n]"
        if ($answer -eq '' -or $answer -match '^[Yy]') {
            $mpRedis = $null
            Write-Host "  [ OK ] THREAD MODE it is - zero external brokers, zero command quotas." -ForegroundColor DarkCyan
            Write-Host "        (To move back to Redis later: re-run setup, paste a working URL.)" -ForegroundColor DarkCyan
        } else {
            Write-Host "  [i] keeping the Redis URL - the worker will fall back to thread mode by" -ForegroundColor DarkCyan
            Write-Host "      itself if Redis is still dead when it boots." -ForegroundColor DarkCyan
        }
    }
}

# --- v9.5: AI Analyst LLM key (optional; Enter keeps the existing value) ---
# A pasted key makes the analyst LLM-powered (provider 'auto' upgrades at
# boot); no key keeps the honest deterministic mode. This is the owner's
# "make the analyst truly LLM-based" directive made one prompt long.
$mpLlmKey = $existing['MP_LLM_API_KEY']
$mpLlmModel = $existing['MP_LLM_MODEL']
$mpLlmBase = $existing['MP_LLM_BASE_URL']
# v9.5.1 repair: the v9.5.0 setup wrote the boolean '$true' (string 'True')
# into MP_LLM_MODEL / MP_LLM_BASE_URL - a PowerShell '-or' is not a '||'.
# Treat the sentinel like a missing value so a re-run heals the file.
if ("$mpLlmModel" -eq 'True' -or "$mpLlmModel" -eq 'False') { $mpLlmModel = $null }
if ("$mpLlmBase" -eq 'True' -or "$mpLlmBase" -eq 'False') { $mpLlmBase = $null }
$rawKey = Read-SecretText 'AI Analyst LLM API key (input is hidden; Enter = keep current/skip - e.g. a Groq gsk_... key)'
if ($rawKey) {
    $mpLlmKey = $rawKey.Trim()
    if (-not $mpLlmModel -or $mpLlmModel -eq 'deterministic-stub') { $mpLlmModel = 'openai/gpt-oss-120b' }
    if (-not $mpLlmBase) { $mpLlmBase = 'https://api.groq.com/openai/v1' }
    $enteredModel = Read-Host "LLM model [Enter = $mpLlmModel]"
    if ($enteredModel) { $mpLlmModel = $enteredModel }
    $enteredBase = Read-Host "OpenAI-compatible base URL [Enter = $mpLlmBase]"
    if ($enteredBase) { $mpLlmBase = $enteredBase }
    if ($mpLlmBase -and -not $mpLlmBase.StartsWith('https://')) {
        Write-Host "  [WARN] base URL must use https:// - ignoring it and keeping $mpLlmBase" -ForegroundColor Yellow
    }
} else {
    # Kept the existing key (or none). Still normalize model/base so a healed
    # or fresh .env carries the real defaults instead of blanks.
    if (-not $mpLlmModel -or $mpLlmModel -eq 'deterministic-stub' -or "$mpLlmModel" -eq 'True' -or "$mpLlmModel" -eq 'False') { $mpLlmModel = 'openai/gpt-oss-120b' }
    if (-not $mpLlmBase -or "$mpLlmBase" -eq 'True' -or "$mpLlmBase" -eq 'False') { $mpLlmBase = 'https://api.groq.com/openai/v1' }
    if ("$mpLlmKey" -ne '') {
        Write-Host "  [ OK ] keeping the stored MP_LLM_API_KEY - the AI Analyst stays in LLM mode"
    } else {
        Write-Host "  [ OK ] no key pasted - the AI Analyst stays in deterministic mode (paste a key anytime: backend\scripts\configure_llm.py)"
    }
}

# ------------------------------------------------------------------ step 4
Banner "4/9  Installing backend dependencies (uv sync --frozen)"
# v9.7: LOCAL mode also installs the bundled PostgreSQL binaries (localdb extra).
Push-Location -LiteralPath $backend
try {
    if ($localDbMode) { & uv sync --frozen --extra localdb } else { & uv sync --frozen }
} finally { Pop-Location }
if ($LASTEXITCODE -ne 0) {
    # v8.1: Windows (Defender/OneDrive/search indexer) sometimes holds a lock on
    # a .venv path mid-sync ("failed to remove directory ... os error 2") even
    # though nothing is wrong. One retry clears it; only a second failure is real.
    Write-Host "[ WARN ] uv sync failed once - retrying (Windows sometimes holds a transient lock on .venv files)" -ForegroundColor Yellow
    Start-Sleep -Seconds 2
    Push-Location -LiteralPath $backend
    try {
        if ($localDbMode) { & uv sync --frozen --extra localdb } else { & uv sync --frozen }
    } finally { Pop-Location }
}
if ($LASTEXITCODE -ne 0) { Die "uv sync failed twice. Close any running MarketPulse windows (they hold the .venv), check your internet connection, and re-run .\setup.ps1" }
Write-Host "[ OK ] backend venv ready"

# ------------------------------------------------------------------ step 5
Banner "5/9  Writing backend\.env"
if ($existing['MP_CREDENTIALS_KEY'] -and $existing['MP_CREDENTIALS_KEY'].Trim() -ne '') {
    $mpKey = $existing['MP_CREDENTIALS_KEY']
    Write-Host "[ OK ] keeping the existing MP_CREDENTIALS_KEY (existing store credentials stay readable)"
} else {
    Push-Location -LiteralPath $backend
    try {
        $mpKey = (& uv run --no-sync python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())" |
                  Select-Object -Last 1)
    } finally { Pop-Location }
    $mpKey = ("$mpKey").Trim()
    if ($mpKey -notmatch '^[A-Za-z0-9_-]{40,}={0,2}$') { Die "failed to generate MP_CREDENTIALS_KEY - re-run .\setup.ps1" }
    Write-Host "[ OK ] generated MP_CREDENTIALS_KEY"
}

$templatePath = Join-Path $backend '.env.example'
if (-not (Test-Path -LiteralPath $templatePath)) { Die "backend\.env.example is missing - the zip is incomplete." }
$map = @{
    'MP_DATABASE_URL'         = (Quote $mpPooled)
    'MP_DATABASE_DIRECT_URL'  = (Quote $mpDirect)
    'MP_DATABASE_PROVISION_URL' = (Quote ([string]$mpProvision))
    'MP_DATABASE_WEBHOOK_URL'   = (Quote ([string]$mpWebhook))
    'MP_DB_APP_ROLE'          = (Quote $mpRole)
    'MP_DB_APP_PASSWORD'      = (Quote $mpRolePw)
    'MP_REDIS_URL'            = (Quote $mpRedis)
    'MP_CREDENTIALS_KEY'      = (Quote $mpKey)
    'MP_LLM_PROVIDER'         = 'auto'
    'MP_LLM_MODEL'            = (Quote ([string]$mpLlmModel))
    'MP_LLM_BASE_URL'         = (Quote ([string]$mpLlmBase))
    'MP_LLM_API_KEY'          = (Quote ([string]$mpLlmKey))
}
$templateKeys = @('MP_ENVIRONMENT','MP_LOG_LEVEL','MP_LOG_JSON','MP_DATABASE_URL','MP_DATABASE_DIRECT_URL','MP_DATABASE_PROVISION_URL','MP_DATABASE_WEBHOOK_URL',
    'MP_DB_APP_ROLE','MP_DB_APP_PASSWORD','MP_REDIS_URL','MP_PROBE_TIMEOUT_SECONDS',
    'MP_ENABLE_DEV_TENANT_HEADER','MP_EXPOSE_SESSION_TOKEN','MP_CORS_ORIGINS','MP_EVIDENCE_DIR','MP_IMPORT_MAX_UPLOAD_MB',
    'MP_IMPORT_MAX_ROWS','MP_JOB_MAX_ATTEMPTS','MP_JOB_TIME_LIMIT_SECONDS','MP_JOB_LEASE_SECONDS',
    'MP_JOB_BACKOFF_BASE_SECONDS','MP_OUTBOX_POLL_MILLISECONDS','MP_OUTBOX_BATCH_SIZE',
    'MP_WEB_MAX_PAGES','MP_WEB_INSPECT_MAX_PAGES','MP_WEB_MAX_PAGE_BYTES','MP_WEB_TIMEOUT_SECONDS',
    'MP_WEB_PER_DOMAIN_INTERVAL_SECONDS','MP_WEB_MAX_REDIRECTS','MP_WEB_USER_AGENT',
    'MP_CREDENTIALS_KEY','MP_WEBHOOK_REPLAY_WINDOW_SECONDS',
    'MP_LLM_PROVIDER','MP_LLM_MODEL','MP_LLM_BASE_URL','MP_LLM_API_KEY')

$out = New-Object System.Collections.Generic.List[string]
foreach ($line in [System.IO.File]::ReadAllLines($templatePath)) {
    $t = $line.TrimStart()
    if ($t.StartsWith('#') -or (-not $t.Contains('='))) {
        # v9.5.1 fix: MP_LLM_API_KEY is COMMENTED in .env.example (a key is
        # optional). A commented line passed through unchanged DROPPED the
        # pasted key on the floor - the .env never carried it even though the
        # prompt said it was set (found by the pwsh dry-run). If a commented
        # line is exactly '# KEY=<anything>' and we HAVE that value, emit the
        # active line instead.
        $c = $t.TrimStart('#').TrimStart()
        if ($c.Contains('=') -and ($map.ContainsKey($c.Substring(0, $c.IndexOf('=')).Trim()))) {
            $ck = $c.Substring(0, $c.IndexOf('=')).Trim()
            $mapVal = [string]$map[$ck]
            if ($mapVal -ne '') {
                $out.Add("$ck=" + $mapVal)
                continue
            }
        }
        $out.Add($line); continue
    }
    $k = $t.Substring(0, $t.IndexOf('=')).Trim()
    if ($map.ContainsKey($k)) { $out.Add("$k=" + $map[$k]) } else { $out.Add($line) }
}
foreach ($k in $existing.Keys) {
    if (-not $templateKeys.Contains($k) -and -not $map.ContainsKey($k)) {
        $out.Add("# kept from previous .env")
        $out.Add("$k=" + (Quote $existing[$k]))
    }
}
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
[System.IO.File]::WriteAllText($envPath, (($out -join "`r`n") + "`r`n"), $utf8NoBom)
Write-Host "[ OK ] wrote backend\.env (UTF-8 without BOM - the encoding python-dotenv needs)"

# v6 guard: the dev tenant-header resolver bypasses real session authentication.
# main.py now gives the session resolver precedence over it whenever a database is
# configured, but a stray 'true' here still means local tooling runs around auth -
# refuse it outright instead of debugging 401s three steps later (the v6 incident).
if (Select-String -LiteralPath $envPath -Pattern '^MP_ENABLE_DEV_TENANT_HEADER\s*=\s*true' -Quiet) {
    Die "backend\.env has MP_ENABLE_DEV_TENANT_HEADER=true - that disables real session authentication. Set it to false (setup normally writes it for you) and re-run."
}
if ("$mpLlmKey" -ne '') {
    Write-Host ("[ OK ] MP_LLM_API_KEY set - the AI Analyst runs in LLM mode (" + $mpLlmModel + " via " + $mpLlmBase + ")") -ForegroundColor DarkCyan
} else {
    Write-Host "[ OK ] AI Analyst: deterministic mode (no MP_LLM_API_KEY) - paste a key later with backend\scripts\configure_llm.py" -ForegroundColor DarkCyan
}
if (Select-String -LiteralPath $envPath -Pattern '^MP_EXPOSE_SESSION_TOKEN\s*=\s*true' -Quiet) {
    Write-Host "[ OK ] MP_EXPOSE_SESSION_TOKEN=true - dual-mode auth on (Bearer fallback + HttpOnly cookie)" -ForegroundColor DarkCyan
} else {
    Write-Host "[ WARN ] MP_EXPOSE_SESSION_TOKEN not set - dual-mode auth OFF; if the browser cannot hold the session cookie, login will not stick." -ForegroundColor Yellow
}

# ------------------------------------------------------------------ gate runner
# Streams the step's output live to the console; stores the outcome in
# $script:lastOk (a return value would mix with the streamed output pipeline).
function Run-Step([string]$name, [string]$cwd, [string]$exe, [string[]]$stepArgs, [string]$hint) {
    Write-Host ""
    Write-Host ("  > " + $exe + " " + ($stepArgs -join ' ') + "    (in " + $cwd + ")") -ForegroundColor DarkGray
    Push-Location -LiteralPath $cwd
    try { & $exe @stepArgs } finally { Pop-Location }
    if ($LASTEXITCODE -eq 0) {
        $script:results.Add(("[ PASS ] " + $name))
        Write-Host ("[ PASS ] " + $name) -ForegroundColor Green
        $script:lastOk = $true
        return
    }
    $script:results.Add(("[ FAIL ] " + $name))
    Write-Host ("[ FAIL ] " + $name) -ForegroundColor Red
    if ($hint) { Write-Host $hint -ForegroundColor Yellow }
    $script:anyFail = $true
    $script:lastOk = $false
}

$script:doctorOutput = ''
function Run-Doctor() {
    Write-Host ""
    Write-Host "  > uv run python scripts/check_setup.py    (in $backend)" -ForegroundColor DarkGray
    Push-Location -LiteralPath $backend
    # PS 5.1: with $ErrorActionPreference='Stop', 2>&1 on a native command makes
    # every stderr line throw - capture with 'Continue' and render records as text.
    $prevEa = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $script:doctorOutput = (& uv run python scripts/check_setup.py 2>&1 |
            ForEach-Object { "$_" }) -join "`n"
    } finally {
        $ErrorActionPreference = $prevEa
        Pop-Location
    }
    Write-Host $script:doctorOutput
    if ($LASTEXITCODE -eq 0) {
        $script:results.Add("[ PASS ] setup doctor (check_setup)")
        Write-Host "[ PASS ] setup doctor (check_setup)" -ForegroundColor Green
        return $true
    }
    $script:results.Add("[ FAIL ] setup doctor (check_setup)")
    Write-Host "[ FAIL ] setup doctor (check_setup)" -ForegroundColor Red
    if ($script:doctorOutput -match 'password authentication failed for user [''"](?<u>[^''"]+)[''"]') {
        Write-Host ("The password for Postgres role '" + $Matches['u'] + "' was rejected by the server.") -ForegroundColor Yellow
        Write-Host "Open the Neon console -> Connect -> copy the matching string again:" -ForegroundColor Yellow
        Write-Host "  - 'Pooled connection' (role marketpulse_app)  and" -ForegroundColor Yellow
        Write-Host "  - 'Direct connection' (owner role)            ." -ForegroundColor Yellow
        Write-Host "If you changed a role password there, the connection strings change too." -ForegroundColor Yellow
        Write-Host "Then re-run .\setup.ps1 and paste both again." -ForegroundColor Yellow
    } elseif ($script:doctorOutput -match 'Network is unreachable|timeout|Connection refused') {
        Write-Host "The database host was not reachable. Neon free projects sleep; try again in" -ForegroundColor Yellow
        Write-Host "a few seconds (MP_PROBE_TIMEOUT_SECONDS=10 already allows a slow wake-up)." -ForegroundColor Yellow
    }
    $script:anyFail = $true
    return $false
}

# ------------------------------------------------------------------ step 6
# Order matters: bootstrap and migrations run FIRST, the doctor verifies the
# finished state LAST. A brand-new (empty) database must be able to complete
# setup - the old order (doctor first) hard-failed on a fresh database because
# alembic_version does not exist before the first migration, and on the
# owner-role paste because the app role did not exist before bootstrap.
Banner "6/9  Database: app-role bootstrap, migrations, doctor"
if (-not $script:anyFail) {
    Run-Step "app-role bootstrap (creates/updates the NOBYPASSRLS app role)" $backend 'uv' `
        @('run', 'python', 'scripts/db/bootstrap_app_role.py') `
        "Connects as the OWNER role (the DIRECT URL) to create/update the app role."
    if ($script:anyFail) {
        Write-Host "If this says 'password authentication failed', re-copy Neon's 'Direct connection'" -ForegroundColor Yellow
        Write-Host "string (Connect dialog -> 'Direct connection') and re-run  .\setup.ps1 ." -ForegroundColor Yellow
    }
}
if (-not $script:anyFail) {
    # v9.7: when the dedicated runtime-role URLs are configured (LOCAL mode sets
    # them automatically; hosted setups may set them for production parity),
    # their roles must exist BEFORE migration 0015 grants them their policies.
    if ("$mpProvision" -ne '' -and "$mpWebhook" -ne '') {
        Run-Step "runtime-role bootstrap (provisioner + webhook, NOBYPASSRLS)" $backend 'uv' `
            @('run', 'python', 'scripts/db/bootstrap_runtime_roles.py') `
            "Creates the two narrow runtime roles from the DIRECT (owner) connection."
    }
}
if (-not $script:anyFail) {
    Run-Step "alembic upgrade head (all migrations)" $backend 'uv' `
        @('run', 'alembic', 'upgrade', 'head') `
        "Migration failure usually means the DIRECT URL is not the owner role."
}
if (-not $script:anyFail) {
    $null = Run-Doctor
}
if ($script:anyFail) {
    Banner "Setup stopped at the failing step"
    $script:results | ForEach-Object { Write-Host $_ }
    Write-Host ""
    Write-Host "Fix the issue above and re-run  .\setup.ps1  (press Enter at the prompts to keep your values)."
    exit 1
}

# ------------------------------------------------------------------ step 7
Banner "7/9  Backend test suites"
if ($SkipTests) {
    $script:results.Add("[ SKIP ] backend tests (-SkipTests)")
    Write-Host "[ SKIP ] backend tests (-SkipTests)"
} else {
    Run-Step "backend lint + types (uv run ruff check . ; uv run mypy src)" $backend 'uv' `
        @('run', 'ruff', 'check', '.', '--quiet') `
        "Lint regression - run 'uv run ruff check .' in backend/ to see the file."
    $okL = $script:lastOk
    if ($okL) {
        # v9.6.1: mypy INTERNAL ERROR self-heal. A stale/corrupt .mypy_cache
        # (left over from an interrupted run or an upgrade over an old folder)
        # makes mypy CRASH instead of report errors - seen live on Windows
        # ("INTERNAL ERROR -- Please try using mypy master"). One clean retry
        # after removing the cache converts the crash into a verdict.
        $mypyCache = Join-Path $backend '.mypy_cache'
        Run-Step "backend type check (uv run mypy src)" $backend 'uv' `
            @('run', 'mypy', 'src') `
            "Type regression - run 'uv run mypy src' in backend/ to see the file."
        if (-not $script:lastOk -and (Test-Path -LiteralPath $mypyCache)) {
            Write-Host "[INFO] mypy failed; clearing .mypy_cache and retrying once (a corrupt cache crashes mypy with INTERNAL ERROR)..." -ForegroundColor Yellow
            Remove-Item -LiteralPath $mypyCache -Recurse -Force -ErrorAction SilentlyContinue
            Run-Step "backend type check (mypy retry after cache clear)" $backend 'uv' `
                @('run', 'mypy', 'src') `
                "Type regression - run 'uv run mypy src' in backend/ to see the file."
        }
        $okL = $script:lastOk
    }
    Run-Step "backend unit suite (uv run pytest)" $backend 'uv' @('run', 'pytest') `
        "A failing unit test is a real bug - copy the output and report it."
    $okU = $script:lastOk
    $okI = $false
    if ($okU) {
        Run-Step "backend live-database suite incl. the webhook chain (uv run pytest -m integration)" $backend 'uv' `
            @('run', 'pytest', '-m', 'integration') `
            "Real PostgreSQL/Redis over the public internet. Transient network blips (getaddrinfo failed / Network is unreachable) are retried automatically; if it still fails, check Wi-Fi/VPN/DNS. If exactly the Redis test fails, check MP_REDIS_URL (Upstash needs rediss://)."
        $okI = $script:lastOk
    }
    if (-not $okL -or -not $okU -or -not $okI) {
        Banner "Setup stopped at the failing step"
        $script:results | ForEach-Object { Write-Host $_ }
        Write-Host ""
        Write-Host "Fix the issue above and re-run  .\setup.ps1  (press Enter at the prompts to keep your values)."
        exit 1
    }
}

# ------------------------------------------------------------------ step 8
Banner "8/9  NexaTech demo store"
Push-Location -LiteralPath $store
try { & uv sync } finally { Pop-Location }
if ($LASTEXITCODE -ne 0) { Die "uv sync failed in nexatech-store." }
$script:results.Add("[ PASS ] store dependencies (uv sync)")
Write-Host "[ PASS ] store dependencies (uv sync)" -ForegroundColor Green
if ($SkipTests) {
    $script:results.Add("[ SKIP ] store tests (-SkipTests)")
    Write-Host "[ SKIP ] store tests (-SkipTests)"
} else {
    Run-Step "store suite (uv run pytest)" $store 'uv' @('run', 'pytest') ""
    $okS = $script:lastOk
    if (-not $okS) {
        Banner "Setup stopped at the failing step"
        $script:results | ForEach-Object { Write-Host $_ }
        exit 1
    }
}

# ------------------------------------------------------------------ step 9
Banner "9/9  Frontend"
# v9.6: install ONLY when node_modules is missing or incomplete. A re-run
# over an installed frontend skips the reinstall (the old unconditional
# `npm ci` re-downloaded everything on every re-run and wiped node_modules).
# An unreadable package.json (corrupt, missing) means "cannot verify" -> install.
$feDepsOk = $false
if ((Test-Path (Join-Path $frontend 'node_modules')) -and (Test-Path (Join-Path $frontend 'package.json'))) {
    try {
        $feDepsOk = $true
        $pkg = Get-Content (Join-Path $frontend 'package.json') -Raw | ConvertFrom-Json
        $depNames = @($pkg.dependencies.PSObject.Properties.Name) +
                    @($pkg.devDependencies.PSObject.Properties.Name) |
            Where-Object { $_ }
        foreach ($depName in $depNames) {
            $depDir = Join-Path $frontend (Join-Path 'node_modules' ($depName -replace '/', '\'))
            if (-not (Test-Path (Join-Path $depDir 'package.json'))) { $feDepsOk = $false; break }
        }
    } catch {
        $feDepsOk = $false  # unreadable manifest: fall through to a clean install
    }
}
if ($feDepsOk) {
    Write-Host "[ OK ] frontend dependencies already installed - skipping the install (re-run-safe)" -ForegroundColor Green
    $script:results.Add("[ PASS ] frontend dependencies (already installed)")
} else {
    # v9.7 fix: the old `& npm @feInstallArgs` array-splat on the native npm
    # shim printed "npm error code EUSAGE" on Windows PowerShell 5.1 (the
    # live v9.6.1 setup log) and killed step 9 before a single test ran.
    # npm.cmd + a literal argument cannot be misparsed by any PowerShell.
    $feInstallName = if (Test-Path (Join-Path $frontend 'node_modules')) { 'install' } else { 'ci' }
    Push-Location -LiteralPath $frontend
    try {
        if ($feInstallName -eq 'ci') { & npm.cmd ci } else { & npm.cmd install }
    } finally { Pop-Location }
    if ($LASTEXITCODE -ne 0) { Die "npm $feInstallName failed. Check your internet connection and Node version (22.22.2+ / 24.15.0+ needed), then re-run .\setup.ps1" }
    $script:results.Add("[ PASS ] frontend dependencies (npm $feInstallName)")
    Write-Host "[ PASS ] frontend dependencies (npm $feInstallName)" -ForegroundColor Green
}
if ($SkipTests) {
    $script:results.Add("[ SKIP ] frontend tests/typecheck/lint (-SkipTests)")
    Write-Host "[ SKIP ] frontend tests/typecheck/lint (-SkipTests)"
} else {
    Run-Step "frontend vitest (npm test)" $frontend 'npm.cmd' @('run', 'test') ""
    $ok1 = $script:lastOk
    Run-Step "frontend typecheck (npm run typecheck)" $frontend 'npm.cmd' @('run', 'typecheck') ""
    $ok2 = $script:lastOk
    Run-Step "frontend eslint (npm run lint)" $frontend 'npm.cmd' @('run', 'lint') ""
    $ok3 = $script:lastOk
    $okF = $ok1 -and $ok2 -and $ok3
    if (-not $okF) {
        Banner "Setup stopped at the failing step"
        $script:results | ForEach-Object { Write-Host $_ }
        exit 1
    }
}

# ------------------------------------------------------------------ summary
Banner "SETUP COMPLETE - every gate passed"
$script:results | ForEach-Object { Write-Host $_ }
Write-Host ""
Write-Host "Next: start the four demo processes with:" -ForegroundColor Green
Write-Host "    .\start_demo.cmd" -ForegroundColor Green
Write-Host "then follow docs\LIVE_DEMO_GUIDE.md from step 3 (create the 'Laptops' category)."
