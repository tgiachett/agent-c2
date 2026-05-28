# Installing the Ticket Tracker

Two separate things get "installed". Do them in order.

1. **The skill** — so an AI agent (Claude Code) knows how to drive the tracker.
2. **The tracker itself** — the scripts + a tickets directory in your repo.

You can do step 2 without step 1 (the CLI is a normal command-line tool); the
skill just teaches an agent to use it for you.

---

## Requirements

- Python **3.8+** (stdlib only — nothing to `pip install`).
- For the optional GUI: the Tk binding.
  - Debian/Ubuntu: `sudo apt install python3-tk`
  - Fedora: `sudo dnf install python3-tkinter`
  - macOS (Homebrew Python): `brew install python-tk`
  - Note: pyenv-managed Pythons frequently lack `_tkinter`. If `import tkinter`
    fails, run the GUI with the system interpreter (`/usr/bin/python3`).
- `git` is optional. The tracker runs fine without it; git is only used to
  enrich linked commits and to scope changelogs by version range. (See
  "Git integration" below.)

---

## 1. Install the skill (for AI agents)

A Claude Code skill is a directory containing `SKILL.md`. Place this skill
folder under a skills directory:

- **Per-project:** `<your-repo>/.claude/skills/ticket-tracker/`
- **Global (all projects):** `~/.claude/skills/ticket-tracker/`

```bash
# global install
cp -r ticket-tracker-skill ~/.claude/skills/ticket-tracker

# or per-project
mkdir -p <your-repo>/.claude/skills && \
  cp -r ticket-tracker-skill <your-repo>/.claude/skills/ticket-tracker
```

The agent discovers it automatically on the next session. The folder name and
the `name:` field in `SKILL.md` should match (`ticket-tracker`).

---

## 2. Install the tracker into a repo (for humans and agents)

The tracker operates on a **tickets directory**: a folder holding the scripts
and the `T-*.md` ticket files. `ticket_db.py` finds its tickets directory and
DB from its own file location, so the directory can live anywhere.

### Fresh setup

```bash
mkdir -p <your-repo>/tickets && \
  cp -r ticket-tracker-skill/bundle/. <your-repo>/tickets/ && \
  cd <your-repo>/tickets && \
  python3 ticket_db.py init
```

This produces:

```
<your-repo>/tickets/
  ticket_db.py            # the CLI
  ticket_viewer.py        # optional Tk GUI
  .gitignore              # ignores .tickets.db*
  scripts/
    check-conflicts.sh    # pure-markdown conflict scanner
    smoke_ticket_viewer.py
  .tickets.db             # generated; gitignored — DO NOT commit
```

Commit the scripts and (as you create them) the `T-*.md` files. The `.tickets.db`
is a rebuildable cache — `.gitignore` already excludes it.

### Adopting an existing pile of `T-*.md` files

If the repo already has tickets, import them instead of `init`:

```bash
cd <your-repo>/tickets && \
  python3 ticket_db.py import 'T-*.md'
```

### Verify

```bash
cd <your-repo>/tickets && \
  python3 ticket_db.py create \
    --id T-FEAT-001 --type feat --title "set up ticket tracking" --priority P2 && \
  python3 ticket_db.py list
```

Optional GUI check (needs Tk):

```bash
python3 scripts/smoke_ticket_viewer.py    # headless launch test
python3 ticket_viewer.py                  # open the GUI
```

---

## Rebuilding the DB

The DB is derived state. If it is ever lost or corrupt, rebuild it from the
committed markdown:

```bash
cd <your-repo>/tickets && \
  python3 ticket_db.py init --force && \
  python3 ticket_db.py import 'T-*.md'
```

Because every mutating command round-trips DB → markdown, the markdown is
always the durable record; the DB can be regenerated at any time. `import`
also reloads the agent roster from `agents.json` if that file is present, so a
rebuild restores agents too.

---

## Agent roster (optional)

Agent names are free-form everywhere, so you can skip this entirely. To get
structured roles, board columns, and GUI dropdowns, register your agents:

```bash
cd <your-repo>/tickets && \
  python3 ticket_db.py agent add lead   --role architect --queues design && \
  python3 ticket_db.py agent add dev1   --role implementation --queues build && \
  python3 ticket_db.py agent add qa1    --role qa --queues review && \
  python3 ticket_db.py agent list
```

This writes `agents.json` in the tickets directory — **commit that file**. It
is the durable source for the roster; `import` reads it back, so the roster
survives a DB rebuild. See `reference/schema.md` for the role model. Run
`python3 ticket_db.py archetypes` to inspect the built-in advisory role
vocabulary. Custom project roles are accepted.

## Git integration

If the tickets directory lives inside a git repository, the tracker links
tickets to the commits that resolved them and can generate changelogs.

- **Link commits while filing work:**
  `python3 ticket_db.py transition T-BUG-001 review --agent you --commits abc1234`
  records the status change and the commit together. `link <id> <sha>...` adds
  commits anytime without a status change.
- **Back-fill from existing history:** `python3 ticket_db.py sync-git` scans
  `git log`, finds ticket IDs (`T-BUG-001` etc.) named in commit messages, and
  links those commits automatically. Idempotent — safe to run repeatedly.
- **Changelogs / release notes:** `python3 ticket_db.py changelog` renders a
  grouped markdown changelog of `done` tickets and their commits.
  `changelog --since <tag>` scopes it to a version range.
- Linked commits are enriched from git (subject, author, date) and cached in
  the DB; the SHA list round-trips through each ticket's `commits:` markdown
  field, so links survive a DB rebuild. If git is unavailable or a SHA does not
  resolve, the link is still stored — just without metadata.

Recommended convention: name the ticket ID in commit messages
(`T-BUG-001: fix ...`). That makes both `sync-git` and `git log --grep` work.

See `reference/schema.md` for the full ticket schema and lifecycle rules.
