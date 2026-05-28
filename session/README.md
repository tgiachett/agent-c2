# Multi-Agent Session Shutdown / Startup

These tools make logout/reboot viable when the desktop hits X client exhaustion
while many agents are open.

## Shutdown

From the repo root:

```bash
./agent-session-shutdown.sh
```

This writes a timestamped bundle under:

```text
session-handoffs/<YYYYMMDDTHHMMSSZ>/
```

It also updates:

```text
session-handoffs/latest
```

The shutdown script is non-destructive. It does not kill Godot, terminals,
agents, browsers, or MCP processes. It captures:

- per-agent status, standing duties, open dispatches, and recent architect channel
  tails;
- active open/claimed/in-progress/review/blocked tickets;
- ticket conflict/blocker summary;
- git status and current commit;
- process hints for GUI/agent/display troubleshooting.

## Startup

After logging back in:

```bash
./agent-session-start.sh
```

By default it launches labeled terminals for:

```text
architect, alpha, bravo, charlie, delta, echo, foxtrot
```

Each terminal:

- sets `QUADTREE_AGENT_ID`;
- prints that agent's generated resume handoff;
- runs the comms inbox hook;
- shows open tickets for that agent's queue;
- leaves a shell open.

To start an agent CLI after the resume text is printed:

```bash
INT71_AGENT_CLI=claude ./agent-session-start.sh
```

or:

```bash
INT71_AGENT_CLI=codex ./agent-session-start.sh
```

To launch only implementation agents:

```bash
./agent-session-start.sh \
  --agents alpha,bravo,charlie,delta,echo,foxtrot
```

To verify what would launch without opening terminals:

```bash
./agent-session-start.sh \
  --no-launch
```

## Generated Files

Generated bundles are intentionally ignored by git except for the directory
README and `.gitignore`. They are local recovery state, not source-controlled
project docs.
