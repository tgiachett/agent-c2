param(
    [switch]$Codex,
    [switch]$Claude,
    [string]$Target
)

$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot = Split-Path -Parent $ScriptDir
$SourceDir = Join-Path $RepoRoot "tickets\ticket-tracker-skill"

if (-not (Test-Path (Join-Path $SourceDir "SKILL.md"))) {
    throw "skill source missing: $SourceDir\SKILL.md"
}

if (-not $Codex -and -not $Claude -and -not $Target) {
    $Codex = $true
}

function Install-One {
    param([string]$Destination)

    $Parent = Split-Path -Parent $Destination
    New-Item -ItemType Directory -Force -Path $Parent | Out-Null
    if (Test-Path $Destination) {
        Remove-Item -Recurse -Force $Destination
    }
    Copy-Item -Path $SourceDir -Destination $Destination -Recurse -Force
    Write-Host "installed ticket-tracker skill: $Destination"
}

if ($Codex) {
    $CodexHome = if ($env:CODEX_HOME) { $env:CODEX_HOME } else { Join-Path $HOME ".codex" }
    Install-One (Join-Path $CodexHome "skills\ticket-tracker")
}

if ($Claude) {
    Install-One (Join-Path $HOME ".claude\skills\ticket-tracker")
}

if ($Target) {
    Install-One $Target
}
