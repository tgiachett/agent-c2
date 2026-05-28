#!/usr/bin/env bash
set -euo pipefail

if [[ $# -lt 2 ]]; then
  echo "usage: $0 <agent-id> <handoff-dir>" >&2
  exit 2
fi

AGENT_ID="$1"
HANDOFF_DIR="$2"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
RESUME_FILE="$HANDOFF_DIR/agents/$AGENT_ID.md"

cd "$REPO_ROOT"
export QUADTREE_AGENT_ID="$AGENT_ID"
export QTC_DAEMON_URL="${QTC_DAEMON_URL:-http://127.0.0.1:8765}"

printf '\033]0;agent-c2-%s\007' "$AGENT_ID"
clear || true

echo "agent-c2 terminal: $AGENT_ID"
echo "repo: $REPO_ROOT"
echo "handoff: $RESUME_FILE"
echo

if [[ -f "$RESUME_FILE" ]]; then
  sed -n '1,260p' "$RESUME_FILE"
else
  echo "WARNING: resume file missing: $RESUME_FILE"
fi

echo
echo "==> Running comms inbox check for $AGENT_ID"
if [[ -x "$REPO_ROOT/comms-v4/cli/qtc" ]]; then
  "$REPO_ROOT/comms-v4/cli/qtc" inbox || true
else
  echo "qtc CLI not found: $REPO_ROOT/comms-v4/cli/qtc"
fi

echo
echo "==> Quick ticket queue check"
case "$AGENT_ID" in
  architect) QUEUES=("orchestrator-route") ;;
  alpha) QUEUES=("alpha-impl") ;;
  bravo) QUEUES=("bravo-data") ;;
  charlie) QUEUES=("charlie-rust") ;;
  delta) QUEUES=("delta-spec") ;;
  echo) QUEUES=("echo-qa" "echo-validation") ;;
  foxtrot) QUEUES=("delta-spec" "orchestrator-route") ;;
  *) QUEUES=() ;;
esac

for queue in "${QUEUES[@]}"; do
  echo "--- $queue / open"
  python3 "$REPO_ROOT/tickets/ticket_db.py" list --queue="$queue" --status=open || true
done

echo
echo "Environment ready: QUADTREE_AGENT_ID=$QUADTREE_AGENT_ID"
echo "Daemon URL: $QTC_DAEMON_URL"

# CLI resolution order:
#   1. INT71_AGENT_CLI_<UPPER>   per-agent override (e.g. INT71_AGENT_CLI_DELTA=codex)
#   2. INT71_AGENT_CLI           global override
#   3. Built-in per-agent default table below
#   4. Sentinel "none" or "bash" drops to a bash shell.
AGENT_UPPER="$(printf '%s' "$AGENT_ID" | tr '[:lower:]' '[:upper:]')"
PER_AGENT_VAR="INT71_AGENT_CLI_${AGENT_UPPER}"
RESOLVED_CLI="${!PER_AGENT_VAR:-}"
if [[ -z "$RESOLVED_CLI" ]]; then
  RESOLVED_CLI="${INT71_AGENT_CLI:-}"
fi
if [[ -z "$RESOLVED_CLI" ]]; then
  case "$AGENT_ID" in
    delta|echo)                                  RESOLVED_CLI="codex" ;;
    architect|alpha|bravo|charlie|foxtrot)       RESOLVED_CLI="claude" ;;
    *)                                           RESOLVED_CLI="" ;;
  esac
fi

# Bare-codex default needs an identity prompt; codex doesn't read CLAUDE.md
# the way claude does, so without this it boots with no idea who it is.
if [[ "$RESOLVED_CLI" == "codex" ]]; then
  CODEX_PROMPT="You are agent-c2 agent **${AGENT_ID}** in a local multi-agent workflow. Before responding, read in order:
1. Your session resume: ${RESUME_FILE}
2. The comms protocol: comms-v4/README.md
3. The ticket tracker guide: tickets/README.md
4. Your inbox: run \`./comms-v4/cli/qtc inbox\`

Then briefly summarize your state and wait for the orchestrator (architect). Env: QUADTREE_AGENT_ID=${AGENT_ID}. Working dir: ${REPO_ROOT}."
  echo
  echo "Launching codex with identity prompt for $AGENT_ID"
  exec codex "$CODEX_PROMPT"
fi

if [[ -n "$RESOLVED_CLI" && "$RESOLVED_CLI" != "none" && "$RESOLVED_CLI" != "bash" ]]; then
  echo
  echo "Launching agent CLI for $AGENT_ID: $RESOLVED_CLI"
  exec bash -lc "$RESOLVED_CLI"
fi

echo
echo "No agent CLI configured for $AGENT_ID. Dropping to bash."
echo "Override with:"
echo "  INT71_AGENT_CLI_${AGENT_UPPER}=claude  (or =codex, =none)"
echo "  INT71_AGENT_CLI=claude                 (applies to all agents)"
exec bash
