# Ticket Tracker — schema & rules reference

The deep reference behind `SKILL.md`. Read this when you need the exact
frontmatter spec, lifecycle semantics, or conflict/dependency rules.

## Ticket file format

Each ticket is `T-<TYPE>-<NNN>.md` (zero-padded 3-digit number) with YAML
frontmatter + a markdown body:

```yaml
---
id: T-PERF-001
type: bug | feat | perf | audit | spec | hardening | diagnostic | cleanup
priority: P0 | P1 | P2 | P3
status: open | claimed | in-progress | review | blocked | done | refuted | wontfix
assignee: <name> | unassigned
queue: <queue-name>                # routing bucket; project-defined
parent: T-SPEC-007                 # optional — sub-ticket parent
blocks: [T-FEAT-014]               # tickets gated on this one
blocked_by: [T-SPEC-007]           # tickets this one depends on
code_surface:                      # files/dirs touched — conflict-detection key
  - src/foo.py
  - src/bar/
created_by: <name>
created_at: 2026-05-13T00:30:00Z
labels: [topic-31, login]
title: short imperative summary
acceptance: |
  - measurable criterion 1
  - measurable criterion 2
commits: []                        # SHAs — see "Commits field" below
closeout_ref: ""                   # freeform pointer to where work shipped
---

# Body — full description, evidence, design notes (markdown).
```

The markdown is the canonical **text**; the SQLite DB is the canonical
**state + rule-enforcement** layer. Every mutating CLI command re-exports the
ticket to markdown, so the two never drift. Rebuild the DB anytime with
`init --force` + `import`.

## ID numbering

`T-<TYPE>-<NNN>`, independent counter per type:

| Prefix | Type |
|---|---|
| `T-BUG-NNN` | bug |
| `T-FEAT-NNN` | feature |
| `T-PERF-NNN` | performance |
| `T-AUDIT-NNN` | audit |
| `T-SPEC-NNN` | spec / brief authoring |
| `T-HARDEN-NNN` | hardening |
| `T-DIAG-NNN` | diagnostic |
| `T-CLEAN-NNN` | cleanup |

## Lifecycle

```
open → claimed → in-progress → review → done
                     ↓            ↓
                  blocked      refuted
                     ↓
                  wontfix
```

- **open** — exists, awaiting a claim.
- **claimed** — an owner has committed to it but not started.
- **in-progress** — actively being worked. The two rules below are checked on
  the transition *into* this state.
- **review** — shipped; awaiting QA / acceptance validation.
- **blocked** — cannot proceed; record why in `--reason`.
- **done** — acceptance criteria met, work landed.
- **refuted** — investigation showed the premise was wrong; no fix needed.
- **wontfix** — out of scope, deferred, or accepted as-is.

## Rule 1 — code-surface conflict detection

Each ticket declares `code_surface`: the files/dirs it will modify. When a
ticket transitions to `in-progress`, the tool checks every *other*
`in-progress` ticket's `code_surface`. If any path overlaps, the transition is
**rejected** — two agents cannot actively edit the same surface at once. Pick a
non-overlapping ticket or wait. `ticket_db.py conflicts` lists current
overlaps; `scripts/check-conflicts.sh` does the same scan from markdown alone
(useful before the DB exists). Prefer narrow surfaces — broad globs lock too
much.

## Rule 2 — dependency (blocked_by) gating

A ticket cannot transition to `in-progress` while any ticket in its
`blocked_by` list is not yet `done`.

**Single-owner sequential exception.** A ticket *may* start while its one
unresolved blocker is still in `review`, when ALL of these hold:

- exactly one unresolved blocker,
- that blocker is in `review` (not earlier),
- both tickets share the same concrete assignee (not `unassigned`),
- both tickets are in the same queue,
- the code-surface check finds no other conflict.

This keeps a single owner from idling between adjacent steps of a serial chain.
It does not apply to cross-owner handoffs or chains with multiple blockers. If
the `review` blocker gets bounced, stop the chain and fix it first.

## Queues

`queue` is a free-form routing bucket — define whatever set fits your team
(e.g. `dev`, `qa`, `triage`, or per-person/per-subsystem queues). New tickets
default to `queue: orchestrator-route`. Filter with `list --queue <name>`.

## Agent roster

The tracker is roster-agnostic — `assignee`, `--agent`, and `queue` are all
free-form strings, so a new agent or queue needs no registration. The optional
`agents` table adds structured identity on top:

| Field | Meaning |
|---|---|
| `name` | Primary key — the string used as `assignee` / `--agent`. |
| `role` | Free-form; conventional archetypes include `orchestrator`, `architect`, `implementation`, `research`, `qa`, `audit`, `data`, `tooling`, and `builder`. |
| `specialization` | Short free-text focus description. |
| `label` | Short display label (used for GUI board columns). |
| `queues` | Queues this agent owns (relation table `agent_queues`). |
| `active` | `1`/`0`; `agent retire` sets `0`. Agents are never deleted. |

```bash
ticket_db.py agent add <name> --role <role> [--specialization --label --queues --notes]
ticket_db.py agent update <name> [...] [--active|--inactive]
ticket_db.py agent retire <name>
ticket_db.py agent list [--all] [--json]
ticket_db.py agent show <name> [--json]      # includes current ticket workload
```

Roles are **advisory metadata** — nothing in the tool enforces them (a `qa`
agent is not prevented from transitioning an implementation ticket). They make
"who does what" queryable: an agent can `agent show <self>` to recall its own
role, specialization, and owned queues. If you want hard enforcement (e.g.
only `architect`-role agents create `T-SPEC` tickets), that is a deliberate
extension, not a built-in.

Use `ticket_db.py archetypes` to print the built-in role vocabulary. Custom
roles remain valid; unknown roles produce a hint, not a failure.

The roster round-trips to `agents.json` in the tickets directory on every
mutation — a git-friendly JSON file that is the durable source. `import` reads
it back, so the roster survives a `init --force` DB rebuild. The DB-only
`agents`/`agent_queues` tables are a derived cache, the same relationship
tickets have with their `T-*.md` files.

The GUI derives its board columns and claim/transition dropdowns from this
table at refresh time (fallback: distinct ticket assignees, then a generic
default), so it adapts to any roster with no code change.

## Commits field & git integration

`commits:` is the per-ticket list of git SHAs, backed by the `ticket_commits`
table. The table caches, per SHA: the resolved 40-char `full_sha`, the commit
`subject`, `author`, `committed_at`, and the `linked_at` timestamp. The
markdown frontmatter round-trips only the SHA list (verbatim, as typed); the
metadata columns are a derived cache and are re-resolved from git on every
`import`, so a DB rebuild loses nothing.

Three commands populate the field:

- **`transition <id> <status> --commits a,b,c`** — links commits as part of a
  status change. The routine path for filing shipped work.
- **`link <id> <sha>...`** — links commits at any time, no status change.
- **`sync-git [--since --until --max-count]`** — scans `git log`, extracts
  ticket IDs (regex `T-[A-Z]+-\d+`) from commit messages, and links each
  commit to every ticket it names. Idempotent. Use it to bootstrap links from
  existing history or to catch commits filed without `--commits`.

Each link shells out to `git show -s` to enrich metadata. If git is
unavailable or a SHA does not resolve, the link is stored anyway with null
metadata (`show` marks it `[unresolved]`).

## Changelog generation

`changelog` renders grouped markdown from tickets + their linked commits:

- `changelog` — every `done` ticket, grouped by `type`.
- `changelog --status review` — pick a different status.
- `changelog --since <ref> [--until <ref>]` — include only tickets whose
  linked commits fall in the `SINCE..UNTIL` git range. This is the release-notes
  generator: `changelog --since <previous-tag>` lists everything resolved since
  that tag.
- `--title` sets the heading; `--output <file>` writes to a file instead of
  stdout.

There is no separate `release` command — a release is just `changelog --since`
over the previous release tag. Tagging itself stays a manual `git tag` so the
tool never makes git-write actions on your behalf.

## Comments / timeline

`note <id> --type <t> --body <text>` attaches a timestamped comment;
`notes <id>` lists them newest-first. Comment types: `note`, `retro`,
`diagnostic`, `evidence`, `process`, `update`.

## Spec-driven discipline (optional convention)

The system this was extracted from used a rule worth knowing: only `T-SPEC`
tickets authored by a designated architect role became implementation work;
other types (`T-BUG`, `T-PERF`, `T-AUDIT`, …) captured observations and were
triaged into `T-SPEC` tickets before anyone shipped a fix. The tooling does not
enforce this — it is a process choice. Adopt it or not.
