[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"

$RepoRoot = "C:\Users\Muler\Documents\MarketPulseAI-FINAL\marketpulse-ai"
$Backend = Join-Path $RepoRoot "backend"
$BackupRoot = Join-Path $env:TEMP ("MarketPulseAI-hotfix-backups\mypy-" + (Get-Date -Format "yyyyMMdd-HHmmss"))

if (-not (Test-Path -LiteralPath $Backend -PathType Container)) {
    throw "Backend folder not found: $Backend. Edit `$RepoRoot at the top of this script if your project is elsewhere."
}

$Utf8NoBom = New-Object System.Text.UTF8Encoding($false)
$Changes = New-Object System.Collections.Generic.List[object]

function Read-ProjectFile([string]$RelativePath) {
    $path = Join-Path $Backend $RelativePath
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
        throw "Required file not found: $path"
    }
    return [System.IO.File]::ReadAllText($path)
}

function Add-ExactReplacement(
    [string]$RelativePath,
    [string]$OldText,
    [string]$NewText,
    [int]$ExpectedCount = 1
) {
    $content = Read-ProjectFile $RelativePath
    # Match the file's existing newline convention; do not normalize whole files.
    $NewLine = if ($content.Contains("`r`n")) { "`r`n" } else { "`n" }
    $OldText = $OldText.Replace("`r`n", "`n").Replace("`n", $NewLine)
    $NewText = $NewText.Replace("`r`n", "`n").Replace("`n", $NewLine)
    $count = ([regex]::Matches($content, [regex]::Escape($OldText))).Count

    if ($count -ne $ExpectedCount) {
        throw "Preflight failed for '$RelativePath': expected $ExpectedCount occurrence(s), found $count. No files have been changed."
    }

    $updated = $content.Replace($OldText, $NewText)
    $existing = $Changes | Where-Object { $_.RelativePath -eq $RelativePath }

    if ($null -eq $existing) {
        $Changes.Add([pscustomobject]@{
            RelativePath = $RelativePath
            Original = $content
            Updated = $updated
        })
    }
    else {
        $existing.Updated = $existing.Updated.Replace($OldText, $NewText)
    }
}

# ---------------------------------------------------------------------------
# 1. hybrid_agent.py — type both implementations against the existing
#    AnalystAgent protocol, removing the now-unnecessary attr-defined ignores.
# ---------------------------------------------------------------------------
$hybrid = "src\marketpulse\infrastructure\llm\hybrid_agent.py"

Add-ExactReplacement $hybrid `
    "from marketpulse.application.ports.analyst import AgentTurnRequest, AgentTurnResult" `
    "from marketpulse.application.ports.analyst import AgentTurnRequest, AgentTurnResult, AnalystAgent"

Add-ExactReplacement $hybrid `
    "def __init__(self, deterministic: object, llm: object) -> None:" `
    "def __init__(self, deterministic: AnalystAgent, llm: AnalystAgent) -> None:"

Add-ExactReplacement $hybrid `
    "  # type: ignore[attr-defined]" `
    "" 2

# ---------------------------------------------------------------------------
# 2. ops_repositories.py — retain nullable timestamp handling while making
#    _as_aware's return type precise; use len(list-comprehension) for the two
#    flagged counts so the result is unambiguously an int.
# ---------------------------------------------------------------------------
$ops = "src\marketpulse\infrastructure\db\ops_repositories.py"

Add-ExactReplacement $ops `
    "from datetime import UTC, datetime, timedelta" `
    "from datetime import UTC, datetime, timedelta`r`nfrom typing import overload"

Add-ExactReplacement $ops `
    "def _as_aware(value: datetime | None) -> datetime | None:" `
    "@overload`r`ndef _as_aware(value: None) -> None: ...`r`n`r`n`r`n@overload`r`ndef _as_aware(value: datetime) -> datetime: ...`r`n`r`n`r`ndef _as_aware(value: datetime | None) -> datetime | None:"

Add-ExactReplacement $ops `
    @'
        stale = sum(
            1
            for row in sources
            if row.last_sync_ok_at is None or _as_aware(row.last_sync_ok_at) < stale_cutoff
        )
'@ `
    @'
        stale = len(
            [
                row
                for row in sources
                if row.last_sync_ok_at is None or _as_aware(row.last_sync_ok_at) < stale_cutoff
            ]
        )
'@

Add-ExactReplacement $ops `
    @'
        due_sources = sum(
            1
            for row in sources
            if row.next_sync_at is not None
            and _as_aware(row.next_sync_at) <= now
            and row.status == "approved"
        )
'@ `
    @'
        due_sources = len(
            [
                row
                for row in sources
                if row.next_sync_at is not None
                and _as_aware(row.next_sync_at) <= now
                and row.status == "approved"
            ]
        )
'@

# ---------------------------------------------------------------------------
# 2. registry.py — values stored here are either a scrape snapshot or an
#    Exception. Any is limited to this heterogeneous temporary lookup.
# ---------------------------------------------------------------------------
$registry = "src\marketpulse\infrastructure\discovery\registry.py"
$registryContent = Read-ProjectFile $registry

if ($registryContent -notmatch '(?m)^from typing import .*?\bAny\b') {
    $futureImport = "from __future__ import annotations"
    if (([regex]::Matches($registryContent, [regex]::Escape($futureImport))).Count -ne 1) {
        throw "Preflight failed for '$registry': could not safely locate its future import. No files have been changed."
    }
    Add-ExactReplacement $registry $futureImport ($futureImport + "`r`n`r`nfrom typing import Any")
}

Add-ExactReplacement $registry `
    "    snapshot_by_id = {}" `
    "    snapshot_by_id: dict[int, Any] = {}"

# ---------------------------------------------------------------------------
# 4. pydantic_ai_agent.py — output_spec deliberately holds either a class or
#    a PromptedOutput wrapper depending on the provider capability.
# ---------------------------------------------------------------------------
$pydantic = "src\marketpulse\infrastructure\llm\pydantic_ai_agent.py"

Add-ExactReplacement $pydantic `
    "        if prompted_output:`r`n            from pydantic_ai.output import PromptedOutput" `
    "        output_spec: Any`r`n        if prompted_output:`r`n            from pydantic_ai.output import PromptedOutput"

# ---------------------------------------------------------------------------
# Preflight has now validated every intended edit. Only now create backups
# and write files. If any write fails, restore all originals from memory.
# ---------------------------------------------------------------------------
if ($Changes.Count -eq 0) {
    Write-Host "No changes were prepared. The source may already be patched." -ForegroundColor Yellow
    exit 0
}

New-Item -ItemType Directory -Path $BackupRoot -Force | Out-Null

try {
    foreach ($change in $Changes) {
        $sourcePath = Join-Path $Backend $change.RelativePath
        $backupPath = Join-Path $BackupRoot $change.RelativePath
        $backupDirectory = Split-Path -Parent $backupPath

        New-Item -ItemType Directory -Path $backupDirectory -Force | Out-Null
        [System.IO.File]::WriteAllText($backupPath, $change.Original, $Utf8NoBom)
    }

    foreach ($change in $Changes) {
        $sourcePath = Join-Path $Backend $change.RelativePath
        [System.IO.File]::WriteAllText($sourcePath, $change.Updated, $Utf8NoBom)
        Write-Host "Patched: $($change.RelativePath)" -ForegroundColor Green
    }
}
catch {
    Write-Warning "A write failed. Restoring original versions of all targeted files..."
    foreach ($change in $Changes) {
        $sourcePath = Join-Path $Backend $change.RelativePath
        [System.IO.File]::WriteAllText($sourcePath, $change.Original, $Utf8NoBom)
    }
    throw
}

Write-Host ""
Write-Host "Backups saved to: $BackupRoot" -ForegroundColor Cyan
Write-Host "Checking formatting and running the backend mypy check..." -ForegroundColor Cyan

Push-Location $Backend
try {
    uv run ruff format --check src/marketpulse/infrastructure/llm/hybrid_agent.py src/marketpulse/infrastructure/db/ops_repositories.py src/marketpulse/infrastructure/discovery/registry.py src/marketpulse/infrastructure/llm/pydantic_ai_agent.py
    if ($LASTEXITCODE -ne 0) {
        throw "Ruff format check failed with exit code $LASTEXITCODE. No formatting changes were made; source edits are retained and backups are available."
    }

    uv run mypy src
    $MypyExitCode = $LASTEXITCODE

    if ($MypyExitCode -eq 0) {
        Write-Host "MYPY PASSED." -ForegroundColor Green
    }
    else {
        Write-Warning "Mypy still reports errors (exit code $MypyExitCode). The targeted edits are retained; inspect the output and use the backups if needed."
    }
}
finally {
    Pop-Location
}

Write-Host ""
Write-Host "Hotfix script finished. Review the diff before committing or pushing." -ForegroundColor Cyan
