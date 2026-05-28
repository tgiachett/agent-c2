# comms v4 — implementation guide

Companion to [`DESIGN.md`](DESIGN.md). The design is the **what**; this guide is the **how**.

## 0. Stack picks

- **Backend:** Python 3.11+ with FastAPI + uvicorn + sqlite3 (stdlib). One file or split into modules; ~700–1000 LOC total.
- **DB:** SQLite, WAL mode. Single-file. Lives at `quadtree-terrain/comms-v4/state/state.db` (gitignored; markdown export is the git-tracked artifact).
- **CLI:** Python 3.11+ with `httpx` (or stdlib `urllib`); ~200 LOC. Distributable as a single script (`qtc`) with a shebang.
- **Frontend (v4.0–v4.1):** vanilla HTML/CSS/JS. No build step. ~1500 LOC across pages.
- **Frontend (v4.2+ if needed):** option to upgrade to Preact (lighter than React, no JSX compile required) or HTMX + Alpine. Defer.
- **WebSocket:** FastAPI's built-in WebSocket support; no separate server.
- **Italy SVG:** hand-craft using a public-domain regions outline; ~20 paths, ~5 KB.

Why Python over Rust for the backend: the daemon is I/O-bound + JSON-shovelling + occasional SQLite write; Python is ~5× faster to write here, and we gain no perf from Rust. CLI same logic. If we ever want a single-binary distributable, port the CLI to Rust later.

## 1. Repo layout

```
quadtree-terrain/comms-v4/
  README.md                                  ← intro + status (already exists)
  DESIGN.md                                  ← architecture (already exists)
  IMPL_GUIDE.md                              ← this file
  AGENT_SKILL.md                             ← for agents migrating from v3 (TODO foxtrot phase v4.4)

  daemon/
    pyproject.toml                           ← Python project metadata
    comms_v4_daemon/
      __init__.py
      __main__.py                            ← entry point: python -m comms_v4_daemon
      app.py                                 ← FastAPI app + routes
      db.py                                  ← schema + connection management
      models.py                              ← Pydantic models for request/response
      events.py                              ← WebSocket pub/sub
      export.py                              ← markdown export hooks
      schema.sql                             ← full DDL (also embedded in db.py)
      tests/
        test_api.py
        test_dep_checking.py
        test_export_roundtrip.py
        ...

  cli/
    qtc                                      ← single-file Python script (chmod +x)
    tests/
      test_cli.py

  frontend/
    index.html                               ← landing page (workspace, lists, detail panels)
    agents.html
    tasks.html
    inbox.html                               ← human user's inbox view
    static/
      style.css
      app.js                                 ← client-side state + WS
      italy.js                               ← Natural Earth Italy region/province projection

  scripts/
    import-v3.py                             ← one-shot v3-markdown → v4-db migration
    backup.sh                                ← snapshot the db
    rebuild-from-export.py                   ← rebuild db from markdown if db lost

  state/                                     ← gitignored
    state.db                                 ← runtime SQLite
    state.db-wal
    state.db-shm

  exported/                                  ← markdown audit trail (git-tracked)
    agents/
    tasks/
    territories/
    channels/
    broadcasts/
    snapshots/
```

## 2. Phased build plan

Each phase is a dispatch boundary — foxtrot can ship and pause for review between phases.

### Phase 0 — Skeleton

- Create the directory structure above.
- Write `pyproject.toml` for the daemon (FastAPI, uvicorn, pydantic).
- Stub `app.py` with a `GET /health` returning `{"status": "ok"}`.
- Daemon launches via `python -m comms_v4_daemon`; default port 8765.

**Verify:** `curl http://127.0.0.1:8765/health` returns 200.

**Commit:** `comms-v4: phase 0 daemon skeleton`.

### Phase 1 — DB + read API

- Implement schema from DESIGN.md §3 in `schema.sql` and `db.py`.
- Add seed data (architect + alpha + bravo + charlie + delta + echo agents; a few placeholder tasks; the 20 Italy territories).
- Implement read endpoints: `GET /agents`, `GET /tasks`, `GET /tasks/<id>`, `GET /territories`, `GET /map`.
- All endpoints return well-typed Pydantic models.

**Verify:** unit tests for each endpoint; `qtc agents` (basic CLI) lists agents.

**Commit:** `comms-v4: phase 1 db schema + read API`.

### Phase 2 — Write API + status events

- Implement write endpoints: `POST /messages`, `POST /agents/<id>/status`, `POST /tasks`, `POST /tasks/<id>/state`, `POST /tasks/<id>/assign`, `POST /tasks/<id>/dependencies`.
- Each write logs a `status_events` row when relevant.
- Foreign-key cascades + state-transition rules enforced server-side (e.g. can't mark a task `done` if any dep isn't `done`).

**Verify:** integration tests covering the full lifecycle of a task (create → assign → in_progress → done) including dep violation rejection.

**Commit:** `comms-v4: phase 2 write API + state-transition rules`.

### Phase 3 — CLI

- Implement `qtc` with the commands in DESIGN.md §5.
- Reads `QUADTREE_AGENT_ID` + `QTC_DAEMON_URL` env vars.
- Each command is a thin HTTP call.

**Verify:** integration test runs `qtc inbox`, `qtc send`, `qtc status set`, `qtc tasks ready` against a live daemon on a random port.

**Commit:** `comms-v4: phase 3 CLI`.

### Phase 4 — Markdown export

- Implement `export.py`: after every write, regenerate the affected files in `exported/`.
- Consistent format: matches v3 idioms where possible (so a human reading either feels familiar).
- `scripts/rebuild-from-export.py` parses the markdown and rebuilds the db; this is a sanity round-trip for the audit-trail design.

**Verify:** create some state via API → check `exported/` contents → drop db → run `rebuild-from-export.py` → verify state matches.

**Commit:** `comms-v4: phase 4 markdown export + rebuild round-trip`.

### Phase 5 — Frontend MVP

- `frontend/index.html` shows a list of agents (cards) + recent messages + a list of tasks. No map yet.
- Talks to the daemon via fetch calls.
- Auto-refresh every 5 s (poll; WebSocket comes in v4.4).

**Verify:** open `http://127.0.0.1:8765/` → see live state; clicking a task opens a detail panel.

**Commit:** `comms-v4: phase 5 frontend MVP (no map yet)`.

### Phase 6 — workspace projections

- Natural Earth Italy projection with 20 region paths and province/area detail.
- Region color reflects contained task state, not only stored `Territory.state`.
- Agent markers are positioned at their current task's territory centroid.
- Detail level controls render concern, area/province, or task-level work-site points.
- Node projection renders orchestrator, roles, agents, concerns, and optional task nodes from the same state.
- Concern graph highlights active concern buckets and critical-path task chips.

**Verify:** demo/imported state shows up sensibly in Italy view and node view; concern graph shows current critical path with the right tasks highlighted.

**Commit:** `comms-v4: phase 6 workspace projections`.

### Phase 7 — WebSocket live updates

- WS `/events` emits state changes; UI subscribes; remove polling.
- Test by opening two browser tabs and watching them sync.

**Commit:** `comms-v4: phase 7 WebSocket live updates`.

### Phase 8 — v3 import + cutover prep

- `scripts/import-v3.py` walks v3 markdown and populates the v4 db.
- Bridge mode: a parallel-run flag where the daemon also writes to v3 markdown for one week as we validate.
- Cutover checklist (see §3 below).

**Commit:** `comms-v4: phase 8 v3 import + bridge mode`.

### Phase 9 — Cutover

- Active agents bootstrap with the v4 prompt.
- v3 markdown becomes read-only (architect commits a `comms/FROZEN.md` marker).
- Monitor for a few days; revert path documented.

**Commit:** `comms-v4: phase 9 production cutover`.

## 3. Migration runbook (cutover criteria)

We do NOT cut over from v3 to v4 until:

- [ ] Phases 0–8 all shipped + tests green.
- [ ] Bridge mode ran for ≥ 7 days with zero discrepancies between v3 markdown and v4 db (use a daily diff script).
- [ ] Every active agent has run `qtc inbox` at least once and verified it shows their current state correctly.
- [ ] User has clicked through the Italy projection + node projection + concern graph + at least one task panel.
- [ ] At least one round of `qtc send` → recipient sees message → recipient `qtc send --re` reply has been done end-to-end.
- [ ] A daemon crash/restart test has been done and the daemon recovers from `state.db` cleanly.
- [ ] User explicitly says "go" on cutover. **No silent migration.**

After cutover:
- v3 `comms/` directory gets a top-level `FROZEN.md` saying "deprecated; see comms-v4".
- v3 hook (`comms/hooks/check-inbox.sh`) emits a deprecation warning.
- Agents who haven't migrated continue to work via v3 indefinitely (no forced sunset); user can pace.

If something goes wrong post-cutover:
- The v4 db has the latest state, but v3 markdown still has everything up to the cutover commit.
- Restoring is `git revert`-friendly: agents resume the v3 prompt and re-read their channel files.

## 4. Verification gates (per-phase)

Each phase has explicit done-criteria the agent must satisfy before committing:

| Phase | Verification |
|---|---|
| 0 | `curl /health` returns 200 |
| 1 | `qtc agents` lists ≥ 6 seeded agents; pytest suite for read endpoints green |
| 2 | Full task lifecycle round-trip in pytest; bad state transitions rejected with 4xx |
| 3 | `qtc send` + `qtc inbox` round-trip; `qtc tasks ready` reflects dep state |
| 4 | rebuild-from-export.py reproduces the db within tolerance |
| 5 | Manual: open browser, see state |
| 6 | `node scripts/smoke-dashboard.mjs` against a running daemon verifies Italy, area/task layers, node graph, selection, task doc drilldown, and console errors |
| 7 | Two browser tabs sync within 1 s of each other |
| 8 | Bridge mode: 7 days zero diff |
| 9 | Cutover criteria checklist all ticked |

## 5. Out of scope reminders (don't scope-creep)

- No auth. Daemon binds to 127.0.0.1.
- No federation across machines.
- No mobile UI (desktop browser only).
- No rich text editing in messages (markdown text is fine).
- No autosummarization (architect's job).
- No replacing briefs/contracts/impl-guides — those stay as files in `docs/`.

## 6. What an agent picking this up needs

Foxtrot's brief at `quadtree-terrain/docs/agent-briefs/foxtrot-comms-v4-charter.md` references this guide. It dispatches the build phase-by-phase. Each phase is a separate commit + comms acknowledgment to architect.

The daemon is pinned to one terminal at a time during development (you can't run two daemons against the same db). When foxtrot's session ends, the daemon shuts down. State persists in `state.db`. Restart the daemon and you're back. The CLI works against any running daemon.

## 7. Research topics that should land BEFORE foxtrot starts

Two recon topics for delta to scope-check before committing big phases:

1. **SQLite WAL mode + concurrent readers reality check.** Stress-test: 1 writer + 5 readers against a single `state.db` over an hour of operations. Look for "database is locked" errors. Recommendation either confirms the design or pushes to PostgreSQL (we'd hate that — sticking with SQLite is preferred).
2. **WebSocket fanout in FastAPI under N=10 simultaneous connections.** Are there pitfalls in the default broadcast pattern? Any back-pressure issues if the UI tabs lag?

These are independent of foxtrot's main work; delta could ship them while foxtrot is in phases 0–2.

## 8. After v4 ships: what comes next (v5 ideas, NOT THIS PROJECT)

- v5: Multi-host federation (auth, public daemon, message replication).
- v5: AI-summarization of long threads (push to architect's queue).
- v5: Voice / video.
- v5: Mobile UI.
- v5: Plugin system for territory-state predicates.

None of those are v4 scope. v4 is "make local single-machine multi-agent comms not painful."
