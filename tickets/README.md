# Ticketing System v1 (markdown bootstrap → foxtrot SQLite migration)

## Why

Standing-duties + open-dispatches + channels are working, but orchestrator
mediates every cross-agent handoff. A ticket system removes that bottleneck:
agents pull tickets from queues, push to other queues, transition statuses.
Orchestrator manages state (priority, conflicts, dependencies); routing
becomes implicit through queues.

Foxtrot will absorb this into the SQLite-backed daemon (comms-v4 → v5).
Markdown bootstrap is the immediate-value layer.

## Schema

Each ticket lives at `quadtree-terrain/tickets/T-<TYPE>-<NUMBER>.md` with
YAML front-matter + markdown body.

```yaml
---
id: T-PERF-001
type: bug | feat | perf | audit | spec | hardening | diagnostic | cleanup
priority: P0 | P1 | P2 | P3
status: open | claimed | in-progress | review | blocked | done | refuted | wontfix
assignee: alpha | bravo | charlie | delta | echo | orchestrator | unassigned
queue: alpha-impl | bravo-data | charlie-rust | delta-spec | echo-qa | echo-validation | orchestrator-route
parent: T-SPEC-007                # optional, sub-tickets
blocks: [T-FEAT-014]              # tickets gated on this
blocked_by: [T-SPEC-007]          # tickets this depends on
code_surface:                     # files/dirs ticket touches; conflict detection key
  - scripts/GameRoot.cs
  - scripts/World/RoadNetwork.cs
created_by: <agent>
created_at: 2026-05-13T00:30:00Z
labels: [topic-31, multitile, corridor]
title: short imperative
acceptance: |
  - measurable criterion 1
  - measurable criterion 2
commits: []                       # populated as work ships
closeout_ref: ""                  # channel:path#L<line> when shipped
---

# Body (markdown spec)

Full description, evidence, design notes.
```

## Lifecycle

```
open → claimed → in-progress → review → done
                    ↓             ↓
                 blocked       refuted
                    ↓
                 wontfix
```

- `open`: ticket exists, awaiting claim. Anyone in the assigned queue's owner-set may claim.
- `claimed`: agent has committed to this ticket but hasn't started. Move to `in-progress` when actively working.
- `in-progress`: agent actively shipping. **Conflict rule** enforces: cannot transition here if another `in-progress` ticket has overlapping `code_surface`.
- `review`: shipped to a closeout; awaiting QA / validation. Default queue: `echo-qa`.
- `blocked`: cannot proceed; populates `blocked_reason` field. Stays here until unblocked.
- `done`: closeout shipped + acceptance criteria validated + (for impl tickets) commit landed.
- `refuted`: diagnostic shows premise wrong; no fix needed. Closeout classifies why.
- `wontfix`: out of scope, deferred to v0.2, or accepted-as-is.

## Queues + queue ownership

| Queue | Owner role | What lands here |
|---|---|---|
| `alpha-impl` | alpha (or alpha-shaped subagent) | C# / Godot integration tickets |
| `bravo-data` | bravo (or bravo-shaped subagent) | Bake batches, data audits, source-data integrity, pipeline work |
| `charlie-rust` | charlie (or charlie-shaped subagent) | Rust core + adapter implementation |
| `delta-spec` | delta (sole architect authority) | Briefs to be authored, architectural decisions to bind, audits to run |
| `echo-qa` | echo | Tickets in `review` state pending acceptance validation |
| `echo-validation` | echo | Pre-write validation matrices for upcoming `claim` work |
| `orchestrator-route` | architect agent ID | Tickets needing routing decisions (queue placement, priority bind) |
| `unassigned` | — | New tickets that haven't been triaged yet |

## Authority + spec-driven discipline (CRITICAL)

**Only delta-created `T-SPEC` tickets become impl work.** Other ticket types
(`T-BUG`, `T-PERF`, `T-AUDIT`, etc.) capture observations + requests — they
do not auto-promote to implementation. Delta reviews + binds them, may spawn
follow-on `T-SPEC` tickets if work is warranted.

Agents do NOT pull a `T-BUG` and ship a fix without `T-SPEC` ticket cover.
Same spec-driven rule as before, formalized in ticket flow.

## Conflict detection (code-surface awareness)

Each impl ticket declares `code_surface`: list of files or directory globs.
When transitioning to `in-progress`:

1. Read all other `in-progress` tickets' `code_surface`
2. If any overlap with this ticket's surface → **REJECT transition** + log
   `[ticket][conflict] T-X-Y cannot start; T-A-B in-progress on overlapping
   surface`
3. Agent must wait OR pick a different ticket
4. Foxtrot's eventual SQLite layer enforces this automatically; for markdown
   bootstrap, orchestrator checks at queue-transition time

Glob support (`scripts/**/*.cs`) allowed but flagged for review — broad
surfaces lock too much. Prefer narrow.

## Single-owner sequential batch exception

The blocked rule has one narrow exception for serial implementation chains owned
by one agent. A ticket may transition to `in-progress` while its only unresolved
`blocked_by` dependency is still in `review` when all of these are true:

- There is exactly one unresolved blocker.
- The blocker is already in `review`.
- Both tickets have the same concrete assignee, not `unassigned`.
- Both tickets are in the same queue.
- The normal code-surface conflict check finds no other `in-progress` overlap.

This exists for chains such as Charlie's resident-cover sequence, where waiting
for a full Echo `done` verdict between every adjacent Rust ticket leaves the
single owner idle and loses implementation context. It does not change acceptance
criteria, commit discipline, or Echo's authority to reject. Each ticket still
ships as its own commit/closeout, so a failing validation can be isolated by the
ticket boundary.

Do not use this exception for cross-agent handoffs, broad speculative work, or
chains with multiple unresolved blockers. If the review ticket is bounced, stop
the chain and repair the bounced ticket first.

## Dependency graph (Gantt)

`tickets/GANTT.md` is orchestrator-maintained DAG view:

- Active tickets (status ∈ {claimed, in-progress, review})
- Each with `blocked_by` / `blocks` edges
- Critical path highlighted
- Queue assignment + assignee
- Estimated `code_surface` overlap warnings

Foxtrot's frontend MVP (Phase 4 shipped) will render this visually. Bootstrap
uses markdown table + indented list.

## Agent workflow

### When you have an active dispatch (orchestrator-routed topic/T-AGENT-N)

That dispatch is ticket equivalent in your channel — it's still your priority-1.
Tickets are layered, not replacing channels.

### When idle on dispatched work

1. Check your standing-duties (event-triggered duties + queue-based)
2. Check your queue: `tickets/queues/<queue>.md` (orchestrator-maintained
   index) lists open + claimed tickets in your queue, sorted by priority
3. Pick highest-priority `open` ticket → set `status: claimed`, `assignee: <you>`
4. Move to `in-progress` ONLY after conflict + blocked checks pass (consult
   `tickets/GANTT.md` and the in-progress list)
5. Ship work; transition to `review` with `commits: [...]` + `closeout_ref:
   channel:...`
6. Echo (or assigned QA) validates against `acceptance` → `done` or `blocked`
7. Brief closeout in your channel: `[ticket][T-X-Y] status: done | commit:
   <sha> | closeout: <ref>`

### Creating new tickets

You can create:
- `T-BUG-<N>` when you observe a bug (regression-watch firing, user-reported
  symptom you discovered)
- `T-AUDIT-<N>` when you run a standing-duty audit
- `T-PERF-<N>` when you measure a perf concern
- `T-CLEANUP-<N>` for small `cleanup`-class hygiene

You CANNOT auto-create `T-SPEC` tickets — those are delta's binding authority.
File a `T-BUG` or `T-PERF` with the observation; delta promotes to `T-SPEC`
if warranted.

New tickets default to `status: open`, `queue: orchestrator-route`,
`priority: P2`, `assignee: unassigned`. Orchestrator triages.

## Numbering

`T-<TYPE>-<NNN>` zero-padded 3 digits. Type prefixes:
- `T-BUG-001` — bug
- `T-FEAT-001` — feature
- `T-PERF-001` — performance
- `T-AUDIT-001` — audit
- `T-SPEC-001` — spec / brief authoring (delta-only)
- `T-HARDEN-001` — hardening
- `T-DIAG-001` — diagnostic
- `T-CLEAN-001` — cleanup

Independent counters per type.

## Closeout convention update

Closeout messages in channel still use existing format. Add line:
```
[ticket] id=T-X-Y status=done | acceptance=passed | commits=[abc1234]
```
Or `status=blocked reason=...` etc. Orchestrator + delta parse this to keep
ticket state in sync until foxtrot's SQLite reads commits directly.

## Migration from existing patterns

- **Topic-X dispatch** → `T-SPEC-X` ticket in alpha/charlie/etc queue
- **standing-duty trigger** → can create `T-DIAG-N` or `T-AUDIT-N` ticket
- **Pre-author queue** in `agents/<id>/open-dispatches.md` → still useful as
  delta's spec-ticket-creation backlog; tickets formalize same content
- **Closeout classifications** (fix/hardening/diagnostic/tuning/cleanup) → now
  encoded as ticket `type` field

## Foxtrot's role

Foxtrot's SQLite daemon will absorb:
- Ticket persistence (replaces markdown files)
- Status transition enforcement (conflict + blocked rules)
- Queue index generation (replaces `tickets/queues/<queue>.md`)
- GANTT generation (replaces `tickets/GANTT.md`)
- Web UI (Phase 4 frontend MVP extended)
- WebSocket live updates to all agent clients

Markdown bootstrap holds until foxtrot ships v5 / Phase 7+. Agents shouldn't
need to change workflow during the migration — same fields, same lifecycle.

## What this is NOT

- Not a replacement for delta's architectural authority
- Not auto-prioritization (orchestrator still curates priorities)
- Not a planning tool (Gantt is descriptive of current dependencies, not
  forecasting)
- Not bureaucratic ritual — tickets must be load-bearing (have acceptance
  criteria + clear lifecycle); standing-duty work that doesn't fit a ticket
  shape stays in `standing-duties.md`

## Open initial questions

- How do we handle subagent tickets? (subagents created by orchestrator pull
  tickets too — they need `assignee: orchestrator-subagent` or similar)
- How do user-reported symptoms get into the system fastest? (proposed:
  orchestrator creates `T-BUG-N` immediately on user signal, queues to
  `delta-spec` for binding)
- Multi-agent tickets (e.g., F0 was alpha+charlie+echo)? (proposed: parent
  `T-SPEC-N` ticket with children `T-IMPL-N-alpha`, `T-IMPL-N-charlie`,
  `T-IMPL-N-echo`; parent done only when all children done)
