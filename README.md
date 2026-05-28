# Agent C2

Agent C2 is a local-first command and coordination kit for multi-agent software work.
It combines a durable markdown ticket tracker, an installable agent skill, and a
SQLite-backed coordination daemon with CLI and dashboard surfaces.

The repository is intentionally source-only. It does not include generated local
databases, Python bytecode, dependency folders, logs, compiled binaries, or large
project media.

## Contents

- `tickets/` - the durable ticket tracker, the reusable
  `ticket-tracker-skill`, tracker scripts, and docs.
- `comms-v4/` - local coordination daemon, `qtc`/`foxtrot` CLI clients,
  FastAPI API, frontend dashboard, and tests.
- `session/` - optional session handoff helpers for multi-agent terminal
  workflows.
- `scripts/` - install, setup, verification, and packaging helpers.
- `docs/ARCHETYPES.md` - built-in role archetypes and the extension format.

## Requirements

- Python 3.11+ for `comms-v4` on Windows, Linux, or macOS.
- Python 3.8+ for the standalone ticket tracker.
- PowerShell 5+ on Windows, or Bash on Linux/macOS.
- `git` for normal repository workflows.
- Optional: Tk support for the ticket viewer GUI. Windows and python.org
  macOS installers usually include it; Linux often needs `python3-tk`.

`tickets/ticket-tracker-skill` itself has no runtime dependency beyond the
files in the skill directory.

## Quick Start

Install the agent skill globally for Codex:

```bash
./scripts/install-skill.sh --codex
```

```powershell
.\scripts\install-skill.ps1 -Codex
```

Install the reusable ticket tracker into another repository:

```bash
./scripts/install-ticket-tracker.sh /path/to/target-repo
```

```powershell
.\scripts\install-ticket-tracker.ps1 C:\path\to\target-repo
```

Set up the local coordination daemon environment:

```bash
./scripts/setup-comms-v4.sh
```

```powershell
.\scripts\setup-comms-v4.ps1
```

Run package checks:

```bash
./scripts/check-package.sh
```

## Comms v4 Development

Create the environment once:

```bash
./scripts/setup-comms-v4.sh
```

```powershell
.\scripts\setup-comms-v4.ps1
```

Start the daemon:

```bash
. .venv/bin/activate
comms-v4-daemon --state .state/agent-c2.db --host 127.0.0.1 --port 8765
```

```powershell
.\.venv\Scripts\Activate.ps1
comms-v4-daemon --state .state\agent-c2.db --host 127.0.0.1 --port 8765
```

Use the CLI:

```bash
export QTC_DAEMON_URL=http://127.0.0.1:8765
export QUADTREE_AGENT_ID=architect
./comms-v4/cli/qtc agents
./comms-v4/cli/qtc tickets list
```

```powershell
$env:QTC_DAEMON_URL = "http://127.0.0.1:8765"
$env:QUADTREE_AGENT_ID = "architect"
.\comms-v4\cli\qtc.cmd agents
.\comms-v4\cli\qtc.cmd tickets list
```

List the advisory role archetypes:

```bash
./comms-v4/cli/qtc archetypes
```

```powershell
.\comms-v4\cli\qtc.cmd archetypes
```

The daemon stores local state in SQLite and can export markdown operational
state. Keep generated `.db`, `.sqlite`, exported comms, logs, and cache files
out of git.

## Ticket Tracker

The reusable tracker lives in:

```text
tickets/ticket-tracker-skill/bundle/
```

The bundled skill documentation lives in:

```text
tickets/ticket-tracker-skill/
```

See [`tickets/ticket-tracker-skill/INSTALL.md`](tickets/ticket-tracker-skill/INSTALL.md)
for detailed tracker and skill installation notes.

## Packaging

Create a source archive suitable for sharing:

```bash
./scripts/package-source.sh
```

```powershell
.\scripts\package-source.ps1
```

The generated archive excludes generated state, project comms/ticket data,
dependency folders, local databases, logs, Python bytecode, prior archives, and
VCS metadata.
