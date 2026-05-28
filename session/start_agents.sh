#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
DEFAULT_HANDOFF="$REPO_ROOT/session-handoffs/latest"
AGENTS="${INT71_AGENTS:-architect,alpha,bravo,charlie,delta,echo,foxtrot}"
HANDOFF_DIR="${INT71_HANDOFF_DIR:-$DEFAULT_HANDOFF}"
NO_LAUNCH=0

usage() {
  cat <<'EOF'
usage: start_agents.sh [options]

Options:
  --agents csv       Agent IDs to launch. Default: architect,alpha,bravo,charlie,delta,echo,foxtrot
  --handoff dir      Handoff bundle dir. Default: session-handoffs/latest
  --agent-cli cmd    Global CLI override (applies to every agent). Per-agent env vars take precedence.
  --no-launch        Print terminal launch commands only
  -h, --help         Show this help

Per-agent CLI defaults (used when no override is set):
  architect, alpha, bravo, charlie, foxtrot  ->  claude
  delta, echo                                ->  codex

Per-agent overrides:
  INT71_AGENT_CLI_<UPPER>   Override CLI for a single agent.
                            Examples:
                              INT71_AGENT_CLI_DELTA=claude ./agent-session-start.sh
                              INT71_AGENT_CLI_ECHO=none   ./agent-session-start.sh   # drops to bash

Environment:
  INT71_AGENT_CLI    Same as --agent-cli (global override; per-agent vars beat it)
  INT71_AGENTS       Same as --agents
  INT71_HANDOFF_DIR  Same as --handoff
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --agents)
      AGENTS="$2"
      shift 2
      ;;
    --handoff)
      HANDOFF_DIR="$2"
      shift 2
      ;;
    --agent-cli)
      export INT71_AGENT_CLI="$2"
      shift 2
      ;;
    --no-launch)
      NO_LAUNCH=1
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

cd "$REPO_ROOT"

if [[ ! -e "$HANDOFF_DIR/SESSION.md" ]]; then
  echo "handoff bundle not found: $HANDOFF_DIR" >&2
  echo "run ./agent-session-shutdown.sh first" >&2
  exit 1
fi

IFS=',' read -r -a AGENT_ARRAY <<< "$AGENTS"
BOOTSTRAP="$SCRIPT_DIR/agent_terminal_bootstrap.sh"

launch_one() {
  local agent="$1"
  local title="int71-$agent"
  if [[ "$NO_LAUNCH" -eq 1 ]]; then
    printf 'env INT71_AGENT_CLI=%q %q %q %q\n' "${INT71_AGENT_CLI:-}" "$BOOTSTRAP" "$agent" "$HANDOFF_DIR"
    return
  fi

  if command -v gnome-terminal >/dev/null 2>&1; then
    gnome-terminal --title "$title" -- env INT71_AGENT_CLI="${INT71_AGENT_CLI:-}" "$BOOTSTRAP" "$agent" "$HANDOFF_DIR"
  elif command -v xterm >/dev/null 2>&1; then
    xterm -T "$title" -e env INT71_AGENT_CLI="${INT71_AGENT_CLI:-}" "$BOOTSTRAP" "$agent" "$HANDOFF_DIR" &
  elif command -v konsole >/dev/null 2>&1; then
    konsole --new-tab --workdir "$REPO_ROOT" -p tabtitle="$title" -e env INT71_AGENT_CLI="${INT71_AGENT_CLI:-}" "$BOOTSTRAP" "$agent" "$HANDOFF_DIR" &
  else
    echo "No supported terminal launcher found. Run manually:" >&2
    printf 'env INT71_AGENT_CLI=%q %q %q %q\n' "${INT71_AGENT_CLI:-}" "$BOOTSTRAP" "$agent" "$HANDOFF_DIR" >&2
    return 1
  fi
}

for raw_agent in "${AGENT_ARRAY[@]}"; do
  agent="$(echo "$raw_agent" | xargs)"
  [[ -z "$agent" ]] && continue
  launch_one "$agent"
done

if [[ "$NO_LAUNCH" -eq 1 ]]; then
  exit 0
fi

echo "launched agents: $AGENTS"
echo "handoff: $HANDOFF_DIR/SESSION.md"
