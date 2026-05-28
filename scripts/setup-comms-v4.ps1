param(
    [switch]$WithTests
)

$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot = Split-Path -Parent $ScriptDir
$VenvDir = if ($env:AGENT_C2_VENV) { $env:AGENT_C2_VENV } else { Join-Path $RepoRoot ".venv" }

function Invoke-HostPython {
    param([string[]]$PythonArgs)

    if (Get-Command py -ErrorAction SilentlyContinue) {
        & py -3 @PythonArgs
    } elseif (Get-Command python -ErrorAction SilentlyContinue) {
        & python @PythonArgs
    } else {
        throw "Python 3.11+ was not found on PATH. Install Python from python.org or the Microsoft Store."
    }
}

Invoke-HostPython @("-m", "venv", $VenvDir)

$VenvPython = Join-Path $VenvDir "Scripts\python.exe"
& $VenvPython -m pip install --upgrade pip

$DaemonPath = Join-Path $RepoRoot "comms-v4\daemon"
if ($WithTests) {
    & $VenvPython -m pip install -e "$DaemonPath[test]"
} else {
    & $VenvPython -m pip install -e $DaemonPath
}

$StateDir = Join-Path $RepoRoot ".state"
New-Item -ItemType Directory -Force -Path $StateDir | Out-Null

Write-Host "venv ready: $VenvDir"
Write-Host "activate: $VenvDir\Scripts\Activate.ps1"
Write-Host "daemon command: comms-v4-daemon --state $StateDir\agent-c2.db --host 127.0.0.1 --port 8765"
