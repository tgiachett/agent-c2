param(
    [Parameter(Mandatory = $true, Position = 0)]
    [string]$TargetRepo,

    [string]$Subdir = "tickets",

    [switch]$ImportExisting
)

$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot = Split-Path -Parent $ScriptDir
$BundleDir = Join-Path $RepoRoot "tickets\ticket-tracker-skill\bundle"

if (-not (Test-Path (Join-Path $BundleDir "ticket_db.py"))) {
    throw "tracker bundle missing: $BundleDir"
}

function Invoke-HostPython {
    param([string[]]$PythonArgs)

    if (Get-Command py -ErrorAction SilentlyContinue) {
        & py -3 @PythonArgs
    } elseif (Get-Command python -ErrorAction SilentlyContinue) {
        & python @PythonArgs
    } else {
        throw "Python 3 was not found on PATH."
    }
}

$DestDir = Join-Path $TargetRepo $Subdir
New-Item -ItemType Directory -Force -Path $DestDir | Out-Null
Copy-Item -Path (Join-Path $BundleDir "*") -Destination $DestDir -Recurse -Force

$Gitignore = Join-Path $DestDir ".gitignore"
if (-not (Test-Path $Gitignore)) {
    @"
.tickets.db
.tickets.db-*
__pycache__/
*.pyc
"@ | Set-Content -NoNewline -Encoding UTF8 $Gitignore
}

Push-Location $DestDir
try {
    if ($ImportExisting) {
        Invoke-HostPython @("ticket_db.py", "import", "T-*.md")
    } else {
        Invoke-HostPython @("ticket_db.py", "init")
    }
} finally {
    Pop-Location
}

Write-Host "installed ticket tracker: $DestDir"
