# =============================================================================
# MarketPulse AI - create backend\.env using EXISTING Supabase database roles
#
# Save this file as make_env_existing_roles.ps1 in the MarketPulse repo root:
# C:\Users\Muler\Documents\MarketPulseAI-FINAL\marketpulse-ai
#
# Run from PowerShell:
#   Set-Location "C:\Users\Muler\Documents\MarketPulseAI-FINAL\marketpulse-ai"
#   powershell -ExecutionPolicy Bypass -File .\make_env_existing_roles.ps1
#
# This script DOES NOT create, alter, or reset database roles.
# It asks for the passwords of your already-existing roles.
# Secrets are entered hidden and written only to local .env/private files.
# =============================================================================

$ErrorActionPreference = 'Stop'

function Read-Secret([string]$prompt) {
    $secure = Read-Host -Prompt $prompt -AsSecureString
    $bstr = [System.Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try {
        return [System.Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
    }
    finally {
        [System.Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
    }
}

function ConvertTo-UrlEncoded([string]$value) {
    return [System.Uri]::EscapeDataString($value)
}

function New-FernetKey {
    # Fernet key = 32 cryptographically random bytes, URL-safe base64 with padding.
    $bytes = New-Object byte[] 32
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
    return [Convert]::ToBase64String($bytes).Replace('+', '-').Replace('/', '_')
}

$root = $PSScriptRoot
if (-not $root) { $root = (Get-Location).Path }

$backend = Join-Path $root 'backend'
if (-not (Test-Path -LiteralPath $backend -PathType Container)) {
    throw "backend folder not found. Save this script in the repository root (the folder containing backend\), then run it again."
}

Write-Host ""
Write-Host "MarketPulse AI - Supabase environment builder (existing roles)" -ForegroundColor Cyan
Write-Host "No database roles will be created or changed." -ForegroundColor Green
Write-Host ""

Write-Host "Supabase -> Project Settings -> Database -> Connection string -> Session pooler"
Write-Host "Use the pooler host and project reference from that connection information."
Write-Host ""

$projectRef = (Read-Host 'Supabase project reference (after postgres. in the pooler username)').Trim()
$poolerHost = (Read-Host 'Session pooler host (example: aws-0-eu-central-1.pooler.supabase.com)').Trim()

if (-not $projectRef -or -not $poolerHost) {
    throw "Project reference and pooler host are required."
}
if ($projectRef -notmatch '^[A-Za-z0-9]+$') {
    throw "Project reference contains unexpected characters. Enter only the project reference."
}
if ($poolerHost -notmatch '^[A-Za-z0-9.-]+$') {
    throw "Pooler host contains unexpected characters. Enter only the hostname, without protocol or port."
}

$dbPassword = Read-Secret 'Supabase postgres/database password (the password set when creating the project)'
$appPw = Read-Secret 'Existing marketpulse_app role password'
$provisionPw = Read-Secret 'Existing marketpulse_provisioner role password'
$webhookPw = Read-Secret 'Existing marketpulse_webhook role password'

if (-not $dbPassword -or -not $appPw -or -not $provisionPw -or -not $webhookPw) {
    throw "All four database passwords are required. Nothing has been written."
}

$groqKey = Read-Secret 'Groq API key for AI analyst (press Enter to skip and use deterministic mode)'
$fernetKey = New-FernetKey

$dbName = 'postgres'
$dbEncoded = ConvertTo-UrlEncoded $dbPassword
$appEncoded = ConvertTo-UrlEncoded $appPw
$provEncoded = ConvertTo-UrlEncoded $provisionPw
$webEncoded = ConvertTo-UrlEncoded $webhookPw

$pooledApp = "postgresql://marketpulse_app.$projectRef`:$appEncoded@$poolerHost`:5432/$dbName`?sslmode=require"
$pooledProv = "postgresql://marketpulse_provisioner.$projectRef`:$provEncoded@$poolerHost`:5432/$dbName`?sslmode=require"
$pooledWeb = "postgresql://marketpulse_webhook.$projectRef`:$webEncoded@$poolerHost`:5432/$dbName`?sslmode=require"
$pooledOwner = "postgresql://postgres.$projectRef`:$dbEncoded@$poolerHost`:5432/$dbName`?sslmode=require"

$llmKeyLine = if ($groqKey) { "MP_LLM_API_KEY=$groqKey" } else { 'MP_LLM_API_KEY=' }

$envLines = @(
    '# MarketPulse AI - LOCAL development environment (Supabase backend).',
    '# Generated using existing Supabase roles. NEVER commit this file.',
    '',
    '# --- Core ---',
    'MP_ENVIRONMENT=local',
    'MP_LOG_LEVEL=INFO',
    'MP_LOG_JSON=false',
    '',
    '# --- Database: Supabase Session pooler ---',
    "MP_DATABASE_URL=$pooledApp",
    "MP_DATABASE_PROVISION_URL=$pooledProv",
    "MP_DATABASE_WEBHOOK_URL=$pooledWeb",
    "MP_DATABASE_DIRECT_URL=$pooledOwner",
    '',
    '# --- Existing runtime role ---',
    'MP_DB_APP_ROLE=marketpulse_app',
    "MP_DB_APP_PASSWORD=$appPw",
    '',
    '# --- Worker ---',
    'MP_REDIS_URL=',
    '',
    '# --- Auth / API surface ---',
    'MP_ENABLE_DEV_TENANT_HEADER=false',
    'MP_EXPOSE_SESSION_TOKEN=true',
    'MP_CORS_ORIGINS=["http://localhost:5173","http://127.0.0.1:5173"]',
    'MP_PROBE_TIMEOUT_SECONDS=10',
    '',
    '# --- Secrets ---',
    "MP_CREDENTIALS_KEY=$fernetKey",
    '',
    '# --- AI analyst ---',
    'MP_LLM_PROVIDER=auto',
    'MP_LLM_MODEL=openai/gpt-oss-120b',
    'MP_LLM_BASE_URL=https://api.groq.com/openai/v1',
    $llmKeyLine,
    '',
    '# --- Evidence / import limits ---',
    'MP_EVIDENCE_DIR=data/evidence',
    'MP_IMPORT_MAX_UPLOAD_MB=5',
    'MP_IMPORT_MAX_ROWS=5000',
    ''
)

$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
$envPath = Join-Path $backend '.env'
[System.IO.File]::WriteAllText($envPath, ($envLines -join "`n"), $utf8NoBom)
Write-Host "[OK] Created backend\.env (UTF-8 without BOM)." -ForegroundColor Green

$renderLines = @(
    '# PRIVATE MarketPulse AI Render values. Do not commit or share this file.',
    '# Existing database roles are used; no CREATE ROLE SQL is required.',
    '',
    "MP_DATABASE_URL=$pooledApp",
    "MP_DATABASE_PROVISION_URL=$pooledProv",
    "MP_DATABASE_WEBHOOK_URL=$pooledWeb",
    "MP_DATABASE_DIRECT_URL=$pooledOwner",
    "MP_CREDENTIALS_KEY=$fernetKey",
    "MP_LLM_API_KEY=$groqKey",
    '',
    '# Replace these placeholders with the actual Render service URLs after creation.',
    'MP_CORS_ORIGINS=["https://YOUR-FRONTEND-URL.onrender.com"]',
    'MP_PUBLIC_BASE_URL=https://YOUR-API-URL.onrender.com',
    '',
    '# marketpulse-frontend static site:',
    'VITE_API_BASE_URL=https://YOUR-API-URL.onrender.com',
    '',
    '# Optional S3-compatible evidence storage (leave unset if not using it):',
    '# MP_EVIDENCE_S3_BUCKET=',
    '# MP_EVIDENCE_S3_ENDPOINT_URL=',
    '# MP_EVIDENCE_S3_ACCESS_KEY_ID=',
    '# MP_EVIDENCE_S3_SECRET_ACCESS_KEY='
)
$renderPath = Join-Path $root 'marketpulse-render-values.private.txt'
[System.IO.File]::WriteAllText($renderPath, ($renderLines -join "`n"), $utf8NoBom)
Write-Host "[OK] Created marketpulse-render-values.private.txt." -ForegroundColor Green

$gitignorePath = Join-Path $root '.gitignore'
if (-not (Test-Path -LiteralPath $gitignorePath)) {
    [System.IO.File]::WriteAllText($gitignorePath, '', $utf8NoBom)
}
$gitignoreText = [System.IO.File]::ReadAllText($gitignorePath)
$entriesToAdd = @()
if ($gitignoreText -notmatch '(?m)^backend/\.env$') { $entriesToAdd += 'backend/.env' }
if ($gitignoreText -notmatch '(?m)^marketpulse-render-values\.private\.txt$') { $entriesToAdd += 'marketpulse-render-values.private.txt' }
if ($entriesToAdd.Count -gt 0) {
    $addition = "`n# MarketPulse local secrets`n" + ($entriesToAdd -join "`n") + "`n"
    [System.IO.File]::AppendAllText($gitignorePath, $addition, $utf8NoBom)
}
Write-Host "[OK] Confirmed local secrets are listed in .gitignore." -ForegroundColor Green

Write-Host ""
Write-Host "Environment files are ready. Existing database roles were not modified." -ForegroundColor Green
Write-Host "Next: run the database migration from the backend folder:" -ForegroundColor Cyan
Write-Host "  Set-Location `"$backend`""
Write-Host "  uv run alembic upgrade head"
Write-Host ""
Write-Host "Keep marketpulse-render-values.private.txt private. Never paste its contents into chat or Git."
