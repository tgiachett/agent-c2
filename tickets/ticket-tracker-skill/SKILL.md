---
name: ticket-tracker
description: Lightweight file-based ticket tracker for multi-agent or solo software work. A single-file Python CLI over SQLite with markdown round-trip, status-lifecycle enforcement, code-surface conflict detection, dependency (blocked_by) gating, git commit linking, changelog/release-notes generation, a registerable agent roster with roles/specializations, an ASCII Gantt view, and an optional Tk GUI. Use when a project needs issue/ticket tracking that lives inside the repo as git-friendly markdown — no server, no SaaS, stdlib only. Trigger when the user wants to create/transition/list tickets, link commits to tickets, generate a changelog, register agents/roles, set up ticket tracking, or scaffold a tickets directory.
license: MIT
---

# Ticket Tracker

A self-contained, in-repo ticket tracker. Tickets are markdown files with YAML
frontmatter (`T-<TYPE>-<NNN>.md`); a SQLite DB is the query + rule-enforcement
layer. Every mutating command round-trips the affected ticket back to markdown,
so git diffs stay human-readable and the markdown is the canonical text source.

Stdlib only — Python 3.8+. No pip installs, no daemon, no network.

## What's in this skill

```
ticket-tracker/
  SKILL.md                       # this file
  INSTALL.md                     # human setup instructions
  reference/schema.md            # full schema, lifecycle, conflict rules
  bundle/                        # the deployable ticketing system — copy this
    ticket_db.py                 # core CLI (the tool you run)
    ticket_viewer.py             # optional Tk GUI (needs python3-tk)
    .gitignore                   # ignores the generated .tickets.db
    scripts/check-conflicts.sh   # markdown-only conflict scanner (no DB needed)
    scripts/smoke_ticket_viewer.py  # launch test for the GUI
```

## Setup (do this once per repo)

The tracker operates on a **tickets directory**: a folder holding `T-*.md`
files plus the scripts. To add it to a repo, copy `bundle/` into a `tickets/`
directory and initialize the DB:

```bash
mkdir -p <repo>/tickets && \
  cp -r <skill-path>/bundle/. <repo>/tickets/ && \
  cd <repo>/tickets && \
  python3 ticket_db.py init
```

`ticket_db.py` resolves its default tickets directory and DB path from its own
location (`__file__`), so it works wherever you put it. The DB lives at
`<tickets>/.tickets.db` and is gitignored — markdown files are what you commit.

If a repo already has `T-*.md` tickets, import them instead of `init`:
`python3 ticket_db.py import 'T-*.md'`.

## CLI reference

Run all commands from the tickets directory (or pass `--db <path>`).

| Command | Purpose |
|---|---|
| `init [--force]` | Create a fresh schema. `--force` drops an existing DB. |
| `import [glob]` | Parse `T-*.md` frontmatter into the DB (default glob: `T-*.md`). |
| `export [dir]` | Re-write every ticket from DB → markdown (round-trip). |
| `list [--queue --status --type --priority --assignee --json]` | Filtered table of tickets. |
| `show <id> [--json]` | Full detail of one ticket. |
| `create --id --type --title [...]` | Create a ticket (see below). |
| `transition <id> <status> [--reason --agent]` | Change status; enforces rules. |
| `gantt [--queue]` | ASCII dependency graph. |
| `conflicts` | List in-progress code-surface overlaps + unresolved `blocked_by`. |
| `note <id> --type --body [--author]` | Attach a timeline comment. |
| `notes <id> [--json]` | List a ticket's comments, newest first. |
| `link <id> <sha>...` | Link commit SHA(s) to a ticket. |
| `sync-git [--since --until --max-count]` | Scan git log, link commits to tickets named in their messages. |
| `changelog [--status --since --until --title --output]` | Generate a markdown changelog from tickets + commits. |
| `agent add <name> --role ... [--specialization --label --queues --notes]` | Register an agent. |
| `agent update <name> [...]` / `agent retire <name>` | Modify / deactivate an agent. |
| `agent list [--all --json]` / `agent show <name> [--json]` | Inspect the roster. |

### Creating a ticket

```bash
python3 ticket_db.py create \
  --id T-BUG-001 \
  --type bug \
  --title "short imperative summary" \
  --queue dev \
  --priority P1 \
  --code-surface "src/foo.py,src/bar.py" \
  --blocked-by "T-SPEC-004" \
  --labels "regression,login" \
  --acceptance "- repro no longer occurs\n- regression test added" \
  --body "Full description / evidence." \
  --created-by your-name
```

`--type` ∈ `bug feat perf audit spec hardening diagnostic cleanup`.
`--priority` ∈ `P0 P1 P2 P3`. IDs are `T-<TYPE>-<NNN>`, zero-padded.

### Transitioning

```bash
python3 ticket_db.py transition T-BUG-001 in-progress --agent your-name
python3 ticket_db.py transition T-BUG-001 review --agent your-name --commits abc1234,def5678
```

`--commits` links the commits you shipped in the same step that records the
status change — the routine way to file work. SHAs are stored verbatim and
enriched from git (subject, author, date) when they resolve.

Lifecycle: `open → claimed → in-progress → review → done`, with `blocked`,
`refuted`, and `wontfix` as side states. Two rules are enforced on the
transition into `in-progress`:

1. **Conflict rule** — rejected if another `in-progress` ticket declares an
   overlapping `code_surface` path. Pick a non-overlapping ticket or wait.
2. **Blocked rule** — rejected if any `blocked_by` ticket is not yet `done`
   (one narrow single-owner exception; see `reference/schema.md`).

## Agent workflow

When you (an agent) pick up ticket work:

1. `python3 ticket_db.py list --status open --queue <yours>` — find work,
   priority-sorted.
2. `python3 ticket_db.py transition <id> claimed --agent <you>`.
3. `python3 ticket_db.py conflicts` — confirm no overlap before starting.
4. `python3 ticket_db.py transition <id> in-progress --agent <you>` — the rule
   checks run here; a rejection means stop and pick something else.
5. Ship the work — commit it. `python3 ticket_db.py note <id> --type update
   --body "..."` to record progress along the way.
6. `python3 ticket_db.py transition <id> review --agent <you> --commits <sha>`
   (or `done`) — record the status change and the commits in one step.

The SQLite DB is the source of truth for *state*; the markdown is the source of
truth for *text*. Never hand-edit `T-*.md` while using the DB — go through the
CLI so the round-trip stays consistent. (`check-conflicts.sh` is the exception:
a pure-markdown scanner for when no DB exists yet.)

## Git integration

Tickets link to the commits that resolved them. There are three ways commits
get attached:

- **At transition time** — `transition <id> <status> --commits a,b,c`. This is
  the routine path: file the status change and the commits together.
- **Anytime** — `link <id> <sha>...` adds commits without a status change
  (e.g. a follow-up commit after the ticket already moved to `review`).
- **Back-filled from history** — `sync-git` scans `git log`, finds ticket IDs
  (`T-BUG-001` etc.) mentioned in commit messages, and links those commits to
  the named tickets. Idempotent; safe to re-run. Use it to bootstrap commit
  links in a repo that already has history, or to catch commits where the
  author forgot `--commits`.

When a commit is linked, the tool shells out to git to cache its subject,
author, and date. SHAs are stored verbatim (as typed); if git can't resolve a
SHA the link is still stored, just without metadata. The ticket's `commits:`
markdown field round-trips the SHA list, so commit links survive a DB rebuild.

Encourage the convention of naming the ticket ID in commit messages
(`T-BUG-001: fix ...`) — it makes `sync-git` and `git log --grep` both work.

### Changelogs and release notes

`changelog` renders a grouped markdown changelog from `done` tickets and their
linked commits:

```bash
python3 ticket_db.py changelog                          # all done tickets
python3 ticket_db.py changelog --since v1.2.0            # release notes since a tag
python3 ticket_db.py changelog --since v1.2.0 --until v1.3.0 --output NOTES.md
```

With `--since`, only tickets whose linked commits fall in the
`SINCE..UNTIL` git range are included — that is the release-notes generator.
Tickets are grouped by `type` (Features / Bug Fixes / Performance / …).

## Agent roster & roles

The system is roster-agnostic: `assignee`, `--agent`, and `queue` are free-form
strings, so new agents and queues work with zero setup — `transition T-X-1
claimed --agent newbot` just works. The optional **agents table** layers
structured identity on top of that: each agent gets a `role`, a
`specialization`, owned `queues`, a display `label`, and an `active` flag.

```bash
python3 ticket_db.py agent add nova \
  --role research \
  --specialization "LOD literature + terrain papers" \
  --queues research-pool,audit-pool \
  --label "Nova"
python3 ticket_db.py agent list
python3 ticket_db.py agent show nova         # role, queues, current workload
python3 ticket_db.py agent retire nova       # mark inactive (never deleted)
```

`role` is a free-form string; conventional archetypes include `orchestrator`,
`architect`, `implementation`, `research`, `qa`, `audit`, `data`, `tooling`,
and `builder`. Use `python3 ticket_db.py archetypes` to print the built-in
vocabulary. Roles are **advisory metadata** — they are not enforced (the CLI
never blocks a transition because of a role).
They exist so agents and humans can answer "who does what": an agent can run
`agent show <self>` to see its own role, specialization, and owned queues.

The roster round-trips to `agents.json` in the tickets directory on every
change — commit that file. `import` reads it back, so the roster survives a
`init --force` DB rebuild just like tickets survive via their markdown.

The GUI's board columns and claim/transition dropdowns are built from the
agents table at refresh time (falling back to distinct ticket assignees, then a
generic default) — so the GUI tracks whatever roster you register, with no code
edit.

## GUI (optional)

```bash
python3 ticket_viewer.py            # reads .tickets.db next to the script
python3 ticket_viewer.py --db /path/to/.tickets.db
```

A read-only dark-mode Tk viewer with list / board / Gantt views. Writes are
off by default; the "Enable writes" topbar toggle routes mutations back
through `ticket_db.py` (it never writes the DB directly). Requires the Tk
binding — `sudo apt install python3-tk` on Debian/Ubuntu. The pyenv-managed
Python often lacks `_tkinter`; use the system `/usr/bin/python3` if the import
fails. The GUI is optional — the CLI is the complete tool without it.

See `reference/schema.md` for the full frontmatter spec, queue model, and the
spec-driven authority rules.
