#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
OUT_DIR="${1:-$REPO_ROOT/dist}"
NAME="agent-c2-source"

mkdir -p "$OUT_DIR"
tar \
  --sort=name \
  --owner=0 \
  --group=0 \
  --numeric-owner \
  --exclude='.git' \
  --exclude='.agents' \
  --exclude='.codex' \
  --exclude='.venv' \
  --exclude='.state' \
  --exclude='comms' \
  --exclude='comms-v4/exported' \
  --exclude='tickets/T-*.md' \
  --exclude='tickets/GANTT.md' \
  --exclude='tickets/agents.json' \
  --exclude='tickets/queues' \
  --exclude='__pycache__' \
  --exclude='*.pyc' \
  --exclude='*.pyo' \
  --exclude='*.db' \
  --exclude='*.sqlite' \
  --exclude='*.sqlite3' \
  --exclude='*.log' \
  --exclude='*.zip' \
  --exclude='*.tar' \
  --exclude='*.tar.gz' \
  --exclude='node_modules' \
  -czf "$OUT_DIR/$NAME.tar.gz" \
  -C "$REPO_ROOT/.." "$(basename "$REPO_ROOT")"

echo "$OUT_DIR/$NAME.tar.gz"
