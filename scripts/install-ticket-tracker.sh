#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
BUNDLE_DIR="$REPO_ROOT/tickets/ticket-tracker-skill/bundle"
TARGET_REPO=""
TARGET_SUBDIR="tickets"
IMPORT_EXISTING=0

usage() {
  cat <<'EOF'
usage: install-ticket-tracker.sh [options] TARGET_REPO

Installs the reusable ticket tracker scripts into TARGET_REPO/tickets.

Options:
  --subdir NAME       Destination folder inside TARGET_REPO. Default: tickets
  --import-existing   Import existing T-*.md files after installing
  -h, --help          Show this help

The generated .tickets.db file is a local cache and should not be committed.
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --subdir)
      TARGET_SUBDIR="$2"
      shift 2
      ;;
    --import-existing)
      IMPORT_EXISTING=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    -*)
      echo "unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
    *)
      if [[ -n "$TARGET_REPO" ]]; then
        echo "unexpected extra argument: $1" >&2
        usage >&2
        exit 2
      fi
      TARGET_REPO="$1"
      shift
      ;;
  esac
done

if [[ -z "$TARGET_REPO" ]]; then
  usage >&2
  exit 2
fi

if [[ ! -f "$BUNDLE_DIR/ticket_db.py" ]]; then
  echo "tracker bundle missing: $BUNDLE_DIR" >&2
  exit 1
fi

DEST_DIR="$TARGET_REPO/$TARGET_SUBDIR"
mkdir -p "$DEST_DIR"
cp -a "$BUNDLE_DIR/." "$DEST_DIR/"

if [[ ! -f "$DEST_DIR/.gitignore" ]]; then
  cat > "$DEST_DIR/.gitignore" <<'EOF'
.tickets.db
.tickets.db-*
__pycache__/
*.pyc
EOF
fi

(
  cd "$DEST_DIR"
  if [[ "$IMPORT_EXISTING" -eq 1 ]]; then
    python3 ticket_db.py import 'T-*.md'
  else
    python3 ticket_db.py init
  fi
)

echo "installed ticket tracker: $DEST_DIR"
