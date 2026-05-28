# comms v4 — design doc

**Status:** design draft, 2026-05-10. Not yet built. Read alongside [`IMPL_GUIDE.md`](IMPL_GUIDE.md) for the build plan and [`README.md`](README.md) for the why.

## 1. Architecture overview

Five layers, top to bottom:

```
[Layer 5] UI (web app)              ← humans (architect + user) watch state
                ▲ HTTP+WebSocket
[Layer 4] HTTP API + WS              ← daemon serves both UI and CLI
                ▲
[Layer 3] CLI client (qtc)           ← agents talk to the daemon via thin client
                ▲ HTTP / unix socket
[Layer 2] Daemon (FastAPI)           ← single-writer process; owns the DB
                ▲ sqlite3 file lock
[Layer 1] SQLite DB + markdown export  ← persistent state + git-audit trail
```

Single-writer-process model: only the daemon writes the db. CLI clients and the UI backend speak HTTP to the daemon. The daemon serializes all writes; concurrent reads are fine. SQLite on a single machine with one writer is bulletproof.

Markdown export: a write hook in the daemon regenerates `quadtree-terrain/comms-v4/exported/<channel-or-status>.md` files after every state change. These exports are the human-readable + git-committable audit trail. The db is the source of truth at runtime; the markdown is the source of truth at-rest (i.e. you could rebuild the db from the markdown if the file got deleted).

## 2. Data model

```
Agent
  id            string PK    (e.g. "alpha", "architect")
  display_name  string
  role          enum (orchestrator | implementer | research | audit | builder)
  status        enum (active | idle | blocked | pending | done | unused)
  current_task  task_id FK?  (nullable when idle)
  last_seen     timestamp
  created_at    timestamp

Task
  id            string PK    (e.g. "B6-vertex-morph", "C2-shared-grid")
  title         string
  brief_path    string?      (relative to repo root, links to markdown brief)
  state         enum (todo | in_progress | blocked | done | needs_remediation | superseded)
  assigned_to   agent_id FK?
  territory_id  string FK?   (which Italy region this task lives in)
  priority      enum (low | normal | high | critical)
  evidence      json         (commit refs, report links, audit results)
  created_at    timestamp
  updated_at    timestamp

TaskDependency
  task_id       string FK   (the dependent)
  depends_on    string FK   (the prerequisite)
  -- A task with no rows here is "ready to start". A task with all
  -- depends_on entries pointing at done tasks is "ready to dispatch".

Message
  id            uuid PK
  from_agent    agent_id FK
  to_agent      agent_id FK?     (null = broadcast)
  task_id       task_id FK?      (null = general)
  re_message_id uuid FK?         (threading)
  subject       string
  body          text             (markdown)
  priority      enum (low | normal | high)
  status        enum (open | answered | resolved)
  verbosity     enum (terse | normal | verbose)
  created_at    timestamp

StatusEvent
  id            uuid PK
  agent_id      agent_id FK
  from_state    string
  to_state      string
  task_id       task_id FK?
  note          text
  created_at    timestamp

Territory                              (the Italy-map regions)
  id            string PK              (e.g. "lazio", "sicily", "tuscany")
  display_name  string                 ("Lazio (API contract)")
  domain        string                 ("Rust core", "pipeline", "Godot adapter", "research")
  svg_path      string                 (geometric path on the map)
  centroid_x    float
  centroid_y    float
  state         enum (unconquered | partial | conquered | needs_remediation)
  notes         text
```

States propagate:
- `Task.state == done` for all tasks in a territory ⇒ `Territory.state = conquered`.
- A task flipped to `needs_remediation` ⇒ territory state at most `partial`.
- Re-conquest possible: tasks added to a conquered territory move it back to `partial` until they're done.

## 3. SQLite schema (full DDL)

```sql
PRAGMA foreign_keys = ON;

CREATE TABLE agents (
    id              TEXT PRIMARY KEY,
    display_name    TEXT NOT NULL,
    role            TEXT NOT NULL CHECK (role IN ('orchestrator','implementer','research','audit','builder')),
    status          TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('active','idle','blocked','pending','done','unused')),
    current_task    TEXT REFERENCES tasks(id),
    last_seen       INTEGER,                     -- unix epoch ms
    created_at      INTEGER NOT NULL
);

CREATE TABLE territories (
    id              TEXT PRIMARY KEY,
    display_name    TEXT NOT NULL,
    domain          TEXT NOT NULL,
    svg_path        TEXT,
    centroid_x      REAL,
    centroid_y      REAL,
    state           TEXT NOT NULL DEFAULT 'unconquered'
                    CHECK (state IN ('unconquered','partial','conquered','needs_remediation')),
    notes           TEXT
);

CREATE TABLE tasks (
    id              TEXT PRIMARY KEY,
    title           TEXT NOT NULL,
    brief_path      TEXT,
    state           TEXT NOT NULL DEFAULT 'todo'
                    CHECK (state IN ('todo','in_progress','blocked','done','needs_remediation','superseded')),
    assigned_to     TEXT REFERENCES agents(id),
    territory_id    TEXT REFERENCES territories(id),
    priority        TEXT NOT NULL DEFAULT 'normal'
                    CHECK (priority IN ('low','normal','high','critical')),
    evidence        TEXT,                        -- JSON: { commits: [...], reports: [...], audits: [...] }
    created_at      INTEGER NOT NULL,
    updated_at      INTEGER NOT NULL
);

CREATE TABLE task_dependencies (
    task_id         TEXT NOT NULL REFERENCES tasks(id),
    depends_on      TEXT NOT NULL REFERENCES tasks(id),
    PRIMARY KEY (task_id, depends_on)
);

CREATE TABLE messages (
    id              TEXT PRIMARY KEY,           -- uuid
    from_agent      TEXT NOT NULL REFERENCES agents(id),
    to_agent        TEXT REFERENCES agents(id), -- null = broadcast
    task_id         TEXT REFERENCES tasks(id),
    re_message_id   TEXT REFERENCES messages(id),
    subject         TEXT NOT NULL,
    body            TEXT NOT NULL,
    priority        TEXT NOT NULL DEFAULT 'normal'
                    CHECK (priority IN ('low','normal','high')),
    status          TEXT NOT NULL DEFAULT 'open'
                    CHECK (status IN ('open','answered','resolved')),
    verbosity       TEXT NOT NULL DEFAULT 'terse'
                    CHECK (verbosity IN ('terse','normal','verbose')),
    created_at      INTEGER NOT NULL
);

CREATE INDEX idx_messages_to ON messages(to_agent, created_at DESC);
CREATE INDEX idx_messages_thread ON messages(re_message_id);

CREATE TABLE status_events (
    id              TEXT PRIMARY KEY,
    agent_id        TEXT NOT NULL REFERENCES agents(id),
    from_state      TEXT NOT NULL,
    to_state        TEXT NOT NULL,
    task_id         TEXT REFERENCES tasks(id),
    note            TEXT,
    created_at      INTEGER NOT NULL
);
CREATE INDEX idx_status_events_agent ON status_events(agent_id, created_at DESC);
```

## 4. Daemon HTTP API (sketch)

Bound to `127.0.0.1:<port>` only. No auth (local trust). Returns JSON.

### Read endpoints

```
GET /agents                   list all agents + statuses
GET /agents/<id>              one agent
GET /tasks                    list tasks (filter by ?state=, ?territory=)
GET /tasks/<id>               task detail (deps, evidence, comms thread)
GET /tasks/ready              tasks where all deps are done (dispatch candidates)
GET /tasks/critical-path      ordered list to a target demo (?target=demo-0)
GET /messages?to=<id>&since=<ts>  delta inbox for an agent
GET /territories              all territories with current state
GET /territories/<id>         territory detail
GET /map                      single-shot world snapshot (territories + agents + recent activity)
```

### Write endpoints

```
POST /messages                              { from, to, task, subject, body, priority }
POST /agents/<id>/status                    { state, current_task, note }
POST /tasks                                 { id, title, brief_path, deps, territory, priority }
POST /tasks/<id>/state                      { state, evidence }
POST /tasks/<id>/assign                     { agent_id }
POST /tasks/<id>/dependencies               { depends_on }
POST /territories                           (architect/admin only)
POST /territories/<id>/state                { state, note }
```

### WebSocket

```
WS /events                    server → client stream of state changes:
                                {type: "message", payload: {...}}
                                {type: "status_change", payload: {...}}
                                {type: "task_state_change", payload: {...}}
                                {type: "territory_state_change", payload: {...}}
```

UI subscribes; live updates without polling.

## 5. CLI client (`qtc`)

Thin wrapper over the HTTP API. ~150 LOC Python.

```bash
qtc whoami                                 # prints $QUADTREE_AGENT_ID
qtc inbox                                  # delta-poll messages addressed to me
qtc inbox --watch                          # tail -f equivalent
qtc send <to> "<subject>" [--task ID] [--priority normal] [--re MSG_ID] < body.md
qtc status set active --task B6-vertex-morph
qtc status set idle --note "B6 closed; awaiting next dispatch"
qtc tasks ready                            # what can I take on right now?
qtc tasks show B7-corridor                 # detail + deps + evidence
qtc map                                    # ASCII Italy map (terminal-friendly)
qtc map --json                             # snapshot for scripting
```

Default output is human-readable; `--json` flips to machine-readable.

## 6. UI

Single-page web app served by the daemon at `/`. Vanilla HTML+CSS+JS for v4.0 (no React); upgrade if needed in v4.1+.

### Pages / views

1. **Workspace view (default landing)** — switchable projections over the same task/agent/concern state.
   - Italy projection: regions colored by contained task state, agent markers at current-task territory, area/province overlays, and task-level work-site points.
   - Node projection: map-free graph of orchestrator, job roles, agents, concerns, and optional task nodes. The orchestrator connects to role and agent nodes in its group.
2. **Concern graph** — concern buckets with contained task chips and critical-path highlighting.
3. **Agent view** — list of agents + current state + recent messages + their owned tasks.
4. **Task view** — full task detail: readable summary, connected docs, markdown preview excerpts, state, deps tree, tags, evidence (commits/reports), comms thread.
5. **Inbox view** — for the human user; shows everything happening across all channels in chronological order, with filters.

### Italy map specifics

The current SVG projection is generated from Natural Earth 10m Admin 1 data and grouped into ~20 Italy regions covering Italy + Sicily + Sardinia. Each region:
- Has a centroid for placing agent markers and low-resolution task markers.
- Has province/area subpaths for intermediate-resolution overlays.
- Has an SVG path for hit-testing.
- Has a state class (`unconquered` | `partial` | `conquered` | `needs_remediation`) driven by contained tasks.

Region → domain mapping (initial; tunable):

| Region            | Domain                          | Why                                               |
|-------------------|---------------------------------|---------------------------------------------------|
| Sicily            | Pipeline (data wrangling)       | Frontier; raw GeoTIFFs come ashore here           |
| Calabria          | Compression/encoding (R16, EXR) | The "toe" handling format details                 |
| Campania (Naples) | Rust core (`quadtree-terrain-core`) | Industrious workhorse                         |
| Lazio (Rome)      | API contract (the hub)          | Roads-lead-to-Rome; cross-cutting authority       |
| Tuscany           | Godot adapter (rendering)       | Renaissance: where the picture comes together     |
| Liguria           | Streaming I/O                   | Coastal: data flowing in/out                      |
| Lombardy          | LOD selection                   | Industrial precision                              |
| Piedmont          | CLI / tooling                   | Foothills; auxiliary support                      |
| Emilia-Romagna    | Audit / compliance              | Bologna university metaphor; the intellectuals    |
| Veneto            | Research                        | Venice merchant intelligence                      |
| Friuli            | Performance / benchmarking      | Border: the empirical eyes                        |
| Trentino          | Geometry / math                 | Mountainous; CDLOD math lives here                |
| Marche            | Tests / validation              | Middle Italy; quiet but central                   |
| Umbria            | Documentation                   | Quiet contemplative center                        |
| Abruzzo           | Performance budgets             | Wild park; budgets enforced                       |
| Molise            | (reserved)                      | Tiny; held for future small task                  |
| Puglia            | Comms protocol itself           | Heel; we ARE comms (recursive)                    |
| Basilicata        | Future v0.2 work                | Sparsely populated                                |
| Sardinia          | Bake outputs / data artifacts   | Island: storage                                   |
| Lazio (sub-region)| (eventually broken into sub-territories for sub-tasks) |  |

This mapping is editable — daemon supports `POST /territories` for adding/renaming. It is a projection, not a fixed contract. The same underlying tasks must remain meaningful in non-map views, and future map redraws should preserve task concern/tag identity even if geographic placement changes.

## 7. Markdown export (audit trail)

The daemon writes markdown files on every state change to `quadtree-terrain/comms-v4/exported/`:

```
exported/
  agents/<id>.md                      ← snapshot of current state
  tasks/<id>.md                       ← snapshot of current state + deps + evidence
  territories/<id>.md                 ← snapshot of current state
  channels/<from>-<to>/log.md         ← append-only message log
  broadcasts/from-<id>.md             ← append-only broadcast log
  snapshots/YYYYMMDD-HHMMSS.md        ← daily roll-up of the world
```

These are committed to git (manually or via a daily auto-commit script). They're write-once-then-rewrite for state files; append-only for logs.

The DB is the runtime source of truth. The markdown is the at-rest source of truth + git-friendly audit. Either can rebuild the other.

## 8. Migration from v3

v3 markdown files live in `quadtree-terrain/comms/`. v4 lives in `quadtree-terrain/comms-v4/`. They coexist.

A one-shot import script (`comms-v4/scripts/import-v3.py`):
1. Walks `quadtree-terrain/comms/agents/*/status.md` → creates Agent + StatusEvent rows.
2. Walks `quadtree-terrain/comms/channels/*/from-*.md` → parses message blocks → creates Message rows.
3. Walks `quadtree-terrain/comms/broadcasts/from-*.md` → creates broadcast Message rows.
4. Walks `quadtree-terrain/docs/agent-briefs/*.md` → creates Task rows (state inferred from agent status references).
5. Manually adds task dependencies + territory assignments (architect bootstraps from current routing-board).

Round-trip: after import, `comms-v4/exported/` should produce something diffable against the original `comms/` (modulo schema-driven re-formatting).

## 9. Agent skill — how an agent uses v4

Bootstrap prompt for v4:

```
I'm joining as agent <ID>. Comms protocol: v4 (db-backed).

Set:
  export QUADTREE_AGENT_ID=<ID>
  export QTC_DAEMON_URL=http://127.0.0.1:8765   # or wherever the daemon is

Load the agent skill by reading:
  1. quadtree-terrain/comms-v4/README.md
  2. quadtree-terrain/comms-v4/AGENT_SKILL.md
  3. `qtc whoami && qtc inbox && qtc tasks ready`  ← live state

That's all you need. The skill spec replaces the v3 file-paths-and-conventions
with: "use qtc". Brief / contract / impl-guide files still live as markdown
in docs/, referenced by Task.brief_path.

If qtc is unavailable, fall back to v3 markdown in `quadtree-terrain/comms/`.
```

`AGENT_SKILL.md` (separate doc, ~80 lines) covers: status updates, message threading, dep checking, when to consult the dashboard projections, what to do if daemon is down.

## 10. Phased rollout (strategic milestones)

| Strategic milestone | Deliverable summary | Maps to IMPL_GUIDE phases |
|---|---|---|
| **v4.0-mvp** | DB + daemon + CLI + minimal HTML + markdown export round-trip | phases 0–4 |
| **v4.1-workspace** | Italy projection + region states + agent positions + click-into-task panel | phase 5 + map portion of phase 6 |
| **v4.2-graph** | Concern graph + role/agent node graph + critical-path query | graph portion of phase 6 |
| **v4.3-import** | v3-import script + bridge mode | phase 8 |
| **v4.4-polish** | WebSocket live updates + AGENT_SKILL.md flesh-out + filter/search | phase 7 + AGENT_SKILL completion |
| **v4.5-cutover** | Active agents migrated to qtc; v3 archived | phase 9 |

This table is the **strategic shape**. The detailed tactical breakdown — 10 phases (0–9) with verification gates, commit subjects, and ETAs — lives in [`IMPL_GUIDE.md`](IMPL_GUIDE.md) §2. Foxtrot dispatches per the IMPL_GUIDE phases; this DESIGN table is for cross-cutting "where are we" discussions.

Per the foxtrot charter, **DESIGN wins on conflicts**. If you find any during construction, DESIGN takes precedence and IMPL_GUIDE updates to match.

Cutover criteria documented in [`IMPL_GUIDE.md`](IMPL_GUIDE.md) § "Migration runbook (cutover criteria)."

## 11. Test strategy

Daemon: pytest against an in-memory SQLite. Cover schema, API endpoints, dep checking, state transitions, markdown export round-trip.

CLI: integration tests against a daemon running on a random port.

UI: Playwright (or simple manual checklist for v4.0). State driven by a fixed seed db.

Migration: a parallel-run period where v3 markdown writes happen alongside v4 DB writes (bridge mode); diff the two outputs daily.

## 12. Risks + mitigations

- **Daemon dies, takes db with it.** Mitigation: SQLite WAL mode + automatic markdown export means we never lose more than one in-flight transaction.
- **Schema migration pain.** Mitigation: start with the schema in §3, accept it'll evolve; use Alembic-style migrations from v4.1 onward.
- **Agents not on the host.** Out of scope for v4.0; multi-host requires the daemon to be reachable, which has auth implications.
- **Building all this is a lot of work.** True. Phased plan addresses by delivering useful slices early. v4.0 MVP is meaningfully usable.
- **Italy metaphor feels gimmicky.** It's optional UI polish; the data model works without it. Anyone who hates it can use the node graph, concern graph, or agent-list view.

## 13. What this design intentionally does NOT do

- Replace markdown briefs / contracts / impl guides — those still live in `docs/` as files. v4 only replaces the COMMS layer.
- Auto-summarize threads into briefs. Architect does that.
- Replace git as the audit trail. v4 markdown export still lives in git.
- Take over the human user's mental model. The map and node graph are projections for THE USER, not the system of record for the architect or workers (they work from the data model).
