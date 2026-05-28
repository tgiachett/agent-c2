#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

cd "$REPO_ROOT"
python3 "$SCRIPT_DIR/session_snapshot.py" "$@"

cat <<'EOF'

Session handoff written.

Safe flow:
  1. Confirm the SESSION.md path printed above.
  2. Log out or reboot if the X server is saturated.
  3. Log back in and run:

     ./agent-session-start.sh

Optional:
  INT71_AGENT_CLI=claude ./agent-session-start.sh
EOF
