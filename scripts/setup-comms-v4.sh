#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
VENV_DIR="${AGENT_C2_VENV:-$REPO_ROOT/.venv}"
INSTALL_TESTS=0

usage() {
  cat <<'EOF'
usage: setup-comms-v4.sh [--with-tests]

Creates a local Python virtual environment and installs the comms-v4 daemon.

Options:
  --with-tests   Install test dependencies too
  -h, --help     Show this help

Environment:
  AGENT_C2_VENV  Override venv path. Default: <repo>/.venv
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --with-tests)
      INSTALL_TESTS=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

python3 -m venv "$VENV_DIR"
# shellcheck disable=SC1091
. "$VENV_DIR/bin/activate"
python -m pip install --upgrade pip

if [[ "$INSTALL_TESTS" -eq 1 ]]; then
  python -m pip install -e "$REPO_ROOT/comms-v4/daemon[test]"
else
  python -m pip install -e "$REPO_ROOT/comms-v4/daemon"
fi

mkdir -p "$REPO_ROOT/.state"
echo "venv ready: $VENV_DIR"
echo "daemon command: comms-v4-daemon --state $REPO_ROOT/.state/agent-c2.db --host 127.0.0.1 --port 8765"
