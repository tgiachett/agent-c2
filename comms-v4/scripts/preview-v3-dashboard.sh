#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPO_ROOT="$(cd "$ROOT/../.." && pwd)"
PORT="${QTC_PREVIEW_PORT:-8765}"
DB_PATH="${QTC_DB_PATH:-$ROOT/state/state.db}"
EXPORT_ROOT="${QTC_EXPORT_ROOT:-/tmp/qtc-dashboard-export}"

"$ROOT/daemon/.venv/bin/python" "$ROOT/scripts/import-v3.py" \
  --v3-root "$REPO_ROOT/quadtree-terrain/comms" \
  --db "$DB_PATH" \
  --export-root "$EXPORT_ROOT" \
  --replace

echo "Digital Italy preview: http://127.0.0.1:$PORT/"
echo "Mode: v3 import preview only; bridge mode and cutover are disabled."

QTC_EXPORT_ROOT="$EXPORT_ROOT" \
  "$ROOT/daemon/.venv/bin/python" -m uvicorn comms_v4_daemon.app:app \
    --app-dir "$ROOT/daemon" \
    --host 127.0.0.1 \
    --port "$PORT"
