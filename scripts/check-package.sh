#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

required=(
  "$REPO_ROOT/README.md"
  "$REPO_ROOT/docs/ARCHETYPES.md"
  "$REPO_ROOT/tickets/ticket-tracker-skill/SKILL.md"
  "$REPO_ROOT/tickets/ticket-tracker-skill/bundle/ticket_db.py"
  "$REPO_ROOT/tickets/ticket-tracker-skill/bundle/ticket_db.cmd"
  "$REPO_ROOT/comms-v4/daemon/pyproject.toml"
  "$REPO_ROOT/comms-v4/daemon/comms_v4_daemon/archetypes.py"
  "$REPO_ROOT/comms-v4/cli/qtc"
  "$REPO_ROOT/comms-v4/cli/qtc.cmd"
  "$REPO_ROOT/scripts/install-skill.sh"
  "$REPO_ROOT/scripts/install-skill.ps1"
  "$REPO_ROOT/scripts/install-ticket-tracker.sh"
  "$REPO_ROOT/scripts/install-ticket-tracker.ps1"
  "$REPO_ROOT/scripts/setup-comms-v4.sh"
  "$REPO_ROOT/scripts/setup-comms-v4.ps1"
  "$REPO_ROOT/scripts/package-source.ps1"
)

for path in "${required[@]}"; do
  if [[ ! -e "$path" ]]; then
    echo "missing required file: $path" >&2
    exit 1
  fi
done

blocked_found=0
while IFS= read -r path; do
  echo "blocked generated file present: $path" >&2
  blocked_found=1
done < <(
  find "$REPO_ROOT" \
    -path "$REPO_ROOT/.git" -prune -o \
    -type f \( \
      -name '*.pyc' -o \
      -name '*.pyo' -o \
      -name '*.db' -o \
      -name '*.sqlite' -o \
      -name '*.sqlite3' -o \
      -name '*.log' -o \
      -name '*.zip' -o \
      -name '*.tar' -o \
      -name '*.tar.gz' \
    \) -print
)

if [[ "$blocked_found" -ne 0 ]]; then
  exit 1
fi

cd "$REPO_ROOT"
python3 -c '
import pathlib
paths = [
    pathlib.Path("tickets/ticket-tracker-skill/bundle/ticket_db.py"),
    pathlib.Path("tickets/ticket-tracker-skill/bundle/ticket_viewer.py"),
    pathlib.Path("comms-v4/daemon/comms_v4_daemon/app.py"),
]
for path in paths:
    source = path.read_text(encoding="utf-8")
    compile(source, str(path), "exec")
' 

echo "package check passed"
