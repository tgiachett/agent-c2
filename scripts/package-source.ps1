param(
    [string]$OutDir
)

$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot = Split-Path -Parent $ScriptDir
if (-not $OutDir) {
    $OutDir = Join-Path $RepoRoot "dist"
}

$Name = "agent-c2-source"
$StageRoot = Join-Path ([System.IO.Path]::GetTempPath()) ("agent-c2-package-" + [System.Guid]::NewGuid().ToString("N"))
$StageRepo = Join-Path $StageRoot "agent-c2"
$Archive = Join-Path $OutDir "$Name.zip"

$ExcludeDirs = @(
    ".git",
    ".agents",
    ".codex",
    ".venv",
    ".state",
    "comms",
    "comms-v4/exported",
    "comms-v4/state",
    "node_modules",
    "playwright-report",
    "test-results",
    "__pycache__",
    "build",
    "dist",
    "htmlcov"
)

$ExcludeFiles = @(
    "*.pyc",
    "*.pyo",
    "*.db",
    "*.db-*",
    "*.sqlite",
    "*.sqlite3",
    "*.log",
    "*.zip",
    "*.tar",
    "*.tar.gz",
    "*.tgz",
    ".coverage",
    ".coverage.*",
    "tickets/T-*.md",
    "tickets/GANTT.md",
    "tickets/agents.json"
)

function Convert-RelPath {
    param([string]$Path)
    return $Path.Substring($RepoRoot.Length).TrimStart("\", "/").Replace("\", "/")
}

function Should-ExcludeDir {
    param([string]$Dir)
    $Rel = Convert-RelPath $Dir
    if (-not $Rel) { return $false }
    foreach ($Pattern in $ExcludeDirs) {
        if ($Rel -eq $Pattern -or $Rel.EndsWith("/$Pattern") -or $Rel.StartsWith("$Pattern/")) {
            return $true
        }
    }
    return $false
}

function Should-ExcludeFile {
    param([string]$File)
    $Rel = Convert-RelPath $File
    foreach ($Pattern in $ExcludeFiles) {
        if ($Rel -like $Pattern) {
            return $true
        }
    }
    return $false
}

New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
New-Item -ItemType Directory -Force -Path $StageRepo | Out-Null

try {
    Get-ChildItem -Path $RepoRoot -Recurse -Force -File | ForEach-Object {
        if (Should-ExcludeFile $_.FullName) { return }
        $Parent = $_.Directory
        while ($Parent -and $Parent.FullName.StartsWith($RepoRoot)) {
            if (Should-ExcludeDir $Parent.FullName) { return }
            $Parent = $Parent.Parent
        }
        $Rel = Convert-RelPath $_.FullName
        $Target = Join-Path $StageRepo $Rel
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $Target) | Out-Null
        Copy-Item -LiteralPath $_.FullName -Destination $Target
    }

    if (Test-Path $Archive) {
        Remove-Item -Force $Archive
    }
    Compress-Archive -Path $StageRepo -DestinationPath $Archive
    Write-Host $Archive
} finally {
    if (Test-Path $StageRoot) {
        Remove-Item -Recurse -Force $StageRoot
    }
}
