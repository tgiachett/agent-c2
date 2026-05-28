#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
SOURCE_DIR="$REPO_ROOT/tickets/ticket-tracker-skill"

INSTALL_CODEX=0
INSTALL_CLAUDE=0
TARGET_DIR=""

usage() {
  cat <<'EOF'
usage: install-skill.sh [--codex] [--claude] [--target DIR]

Installs the ticket-tracker agent skill.

Options:
  --codex       Install to ${CODEX_HOME:-~/.codex}/skills/ticket-tracker
  --claude      Install to ~/.claude/skills/ticket-tracker
  --target DIR  Install to a custom skill directory path
  -h, --help    Show this help

If no target option is supplied, --codex is used.
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --codex)
      INSTALL_CODEX=1
      shift
      ;;
    --claude)
      INSTALL_CLAUDE=1
      shift
      ;;
    --target)
      TARGET_DIR="$2"
      shift 2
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

if [[ ! -f "$SOURCE_DIR/SKILL.md" ]]; then
  echo "skill source missing: $SOURCE_DIR/SKILL.md" >&2
  exit 1
fi

if [[ "$INSTALL_CODEX" -eq 0 && "$INSTALL_CLAUDE" -eq 0 && -z "$TARGET_DIR" ]]; then
  INSTALL_CODEX=1
fi

install_one() {
  local destination="$1"
  mkdir -p "$(dirname "$destination")"
  rm -rf "$destination"
  cp -a "$SOURCE_DIR" "$destination"
  echo "installed ticket-tracker skill: $destination"
}

if [[ "$INSTALL_CODEX" -eq 1 ]]; then
  CODEX_HOME_DIR="${CODEX_HOME:-$HOME/.codex}"
  install_one "$CODEX_HOME_DIR/skills/ticket-tracker"
fi

if [[ "$INSTALL_CLAUDE" -eq 1 ]]; then
  install_one "$HOME/.claude/skills/ticket-tracker"
fi

if [[ -n "$TARGET_DIR" ]]; then
  install_one "$TARGET_DIR"
fi
