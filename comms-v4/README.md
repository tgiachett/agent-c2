# comms v4

This directory contains the Agent C2 coordination daemon, command-line client,
dashboard, exported markdown state, and tests. It is designed as a local-first
single-machine command and coordination layer for multi-agent development.

Read these in order:

1. [`DESIGN.md`](DESIGN.md) — architecture, data model, schema, UI sketch, workspace projections, and "Digital Italy" map metaphor.
2. [`IMPL_GUIDE.md`](IMPL_GUIDE.md) — phased build plan, stack choices, verification gates, migration runbook.
3. [`CUTOVER_CHECKLIST.md`](CUTOVER_CHECKLIST.md) — explicit gates for the v3-to-v4 cutover.

## What changes vs. v3

| | v3 (markdown, current) | v4 (proposed) |
|---|---|---|
| Storage | Per-pair single-writer markdown files in git | SQLite db owned by a daemon; markdown auto-exported for audit/git |
| Coordination | File mtime + `re:` chains | Explicit task DAG with deps, states, evidence |
| State surfacing | Read N files, parse, infer | Single API call returns "what can I work on?", "what's blocked?", "who's where?" |
| Visualization | None | Web UI: workspace projections: Italy map, concern graph, role/agent node graph |
| Conflict surface | Single-writer-per-file convention | Single-writer-process (the daemon) — actually enforced |
| Dep checking | Manual ("I'll dispatch when X lands") | Automatic ("task ready when all deps done") |
| Token cost per inbox check | Read each peer file ≈ O(N_peers × file_size) | One API call returns deltas only |

## Why a redesign now (vs. fixing v3)

v3 is structurally fine for ≤ 5 agents working on 1 sprint. Pain points have started showing up:

- **Token burn.** Every "check inbox" reads many files. Most content is unchanged from last check. v4 returns deltas.
- **No dep checking.** Architect manually tracks "which task can dispatch next." DAG state lives in architect's head + a routing-board markdown table. Doesn't scale to 10+ agents or 20+ in-flight tasks.
- **No live state visibility.** User asks "comms settled?" and architect tail-reads N files. v4 has a single live dashboard.
- **No structured progress narrative.** Echo's reports are great but text-based; can't trivially answer "show me Demo 1's gating chain right now."
- **Audit trail is implicit.** v3 history lives in git log + comms files, mixed. v4 separates message log (db) from human-readable export (markdown).

## Why workspace projections

The data model is a DAG of tasks with states, agents, roles, concerns, tags, and optional territory assignments. No single picture should become the system of record. The dashboard renders the same state through multiple projections:

- **Digital Italy** for spatial memory and drilldown. Regions represent larger concerns; provinces/areas can show intermediate slices; task-level dots can represent individual work sites.
- **Concern graph** for scanning the active concern buckets and their contained tasks.
- **Node graph** for a map-free view of orchestrator, job roles, agents, concerns, and task containment.

The Italy-map metaphor (mind-palace style) gives a spatial layout humans can mentally cache:

- Sicily = pipeline (raw data wrangling, the southern frontier).
- Naples / Campania = Rust core (the workhorse engine).
- Rome / Lazio = the API contract (the hub).
- Tuscany = Godot adapter (renaissance, art-rendering territory).
- Liguria + Lombardy = streaming + LOD (industrial north).
- Veneto = research / audit (Venice as the merchant intelligence quarter).

Each region is colored from its contained task state. Agents are markers placed at their current task's region. When the task layer is enabled, imported tasks are rendered as work-site points within their concern territory. The metaphor is for HUMAN comprehension only — agents read the underlying DAG via API, not the map.

## Out of scope for v4.0

- Multi-host / federation. Single-machine assumed.
- Authentication. Local trust, daemon listens on `127.0.0.1` only.
- Mobile / offline UI.
- Rich text in messages (markdown body is fine; no HTML).
- Voice / video.
- AI-summarization features (architect's job to summarize).

## Local Setup

From the repository root:

```bash
./scripts/setup-comms-v4.sh
. .venv/bin/activate
comms-v4-daemon --state .state/agent-c2.db --host 127.0.0.1 --port 8765
```

On native Windows PowerShell:

```powershell
.\scripts\setup-comms-v4.ps1
.\.venv\Scripts\Activate.ps1
comms-v4-daemon --state .state\agent-c2.db --host 127.0.0.1 --port 8765
```

Then, in another shell:

```bash
export QTC_DAEMON_URL=http://127.0.0.1:8765
export QUADTREE_AGENT_ID=architect
./comms-v4/cli/qtc agents
```

```powershell
$env:QTC_DAEMON_URL = "http://127.0.0.1:8765"
$env:QUADTREE_AGENT_ID = "architect"
.\comms-v4\cli\qtc.cmd agents
```

Role archetypes are advisory and extensible:

```bash
./comms-v4/cli/qtc archetypes
```

Set `QTC_ARCHETYPES_PATH` before daemon startup to merge a project-specific
JSON registry with the built-ins.

## Dashboard smoke

With the daemon running, verify the UI projections with:

```bash
AGENT_BROWSER_EXECUTABLE_PATH=/usr/bin/google-chrome node scripts/smoke-dashboard.mjs
```

On Windows, set `AGENT_BROWSER_EXECUTABLE_PATH` to the installed browser path,
for example `C:\Program Files\Google\Chrome\Application\chrome.exe`.

The smoke checks the Italy projection, area/task map layers, node projection, node selection detail, and browser console errors.
It also opens a task and verifies the richer task detail surface: readable summary, connected document cards, markdown preview excerpts, and the raw evidence drilldown.

## Ticketing Smoke

`T-FEAT-001` adds SQLite-backed tickets alongside the existing task/message model. Tickets can be imported from the git-friendly markdown bootstrap in [`../tickets/`](../tickets/), queried by queue/status/type/priority/label, transitioned through the daemon with blocked/conflict enforcement, and exported back to markdown.

Run the acceptance smoke without touching the active v3 comms state:

```bash
./scripts/smoke-tickets.py --reset
```

The smoke imports `../tickets/T-*.md` into the platform temp directory, verifies the `charlie-rust` queue contains `T-SPEC-001` and `T-SPEC-002`, confirms `T-SPEC-002 -> in-progress` is rejected while `T-SPEC-001` is not done, and prints the text Gantt table.

The daemon API exposes `GET/POST/PATCH /tickets`, `GET /tickets/<id>/dependencies`, `POST /tickets/import`, `POST /tickets/export`, and `GET /tickets/gantt`. The CLI surface is available as either `qtc tickets ...` or the Foxtrot alias `foxtrot tickets ...`.
