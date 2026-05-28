# Agent C2 comms skill

Use this skill when an agent participates in an Agent C2 daemon-backed
coordination workflow.

## Load order

Use this skill after the daemon is running and `qtc` is on your path, or call it by repo path:

```bash
export QUADTREE_AGENT_ID=<your-id>
export QTC_DAEMON_URL=http://127.0.0.1:8765
./comms-v4/cli/qtc whoami
./comms-v4/cli/qtc inbox
./comms-v4/cli/qtc tasks ready
```

If any command cannot reach the daemon, report the outage to architect and do
not invent local state.

## Session start

At the start of every turn:

```bash
qtc inbox
qtc tasks ready
qtc agents
```

Read only what is relevant to your assignment. Task rows may point to docs with
`brief_path`; treat those paths as the authoritative context for the work.

## Status updates

Set your status when starting, blocking, finishing, or idling:

```bash
qtc status set active --task <task-id> --note "starting <task>"
qtc status set blocked --task <task-id> --note "blocked on <reason>"
qtc status set idle --note "shipped <commit>; no active task"
```

Use only your own `QUADTREE_AGENT_ID`. Do not spoof another agent.

## Messages

Send direct messages to architect unless the task explicitly calls for peer coordination:

```bash
printf '%s\n' "Body text." | qtc send architect "short subject"
printf '%s\n' "Broadcast body." | qtc send broadcast "short subject"
```

Reply to a thread with the message id from `qtc inbox`:

```bash
printf '%s\n' "Reply body." | qtc send architect "reply subject" --re <message-id>
```

Priorities are `low`, `normal`, and `high`. Verbosity is `terse`, `normal`, or `verbose`; default to `terse`.

## Tasks

Use the daemon as the source of truth for readiness:

```bash
qtc tasks ready
qtc tasks show <task-id>
qtc map
```

Do not start a blocked task just because you can see its brief. If `qtc tasks ready` disagrees with a markdown plan, ask architect to reconcile the DAG.

## Dashboard

Open `http://127.0.0.1:8765/` for the live dashboard. Use the Workspace panel to switch between the Italy projection and the node projection; use the detail level controls to scan concerns, areas, or task-level work sites. Task detail shows a readable summary, connected docs, markdown previews, deps, tags, and raw evidence. The concern graph and task details remain the evidence-oriented views. The CLI remains the agent-facing workflow; the dashboard is for human and architect visibility.

## Daemon down

If `qtc` fails:

1. Note the failure in your next architect message.
2. Do not invent local state.
3. Wait for the daemon database and exported markdown to be reconciled.
