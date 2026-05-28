# Repository Notes

Agent C2 is split into three layers:

1. `ticket-tracker-skill` teaches an agent how to operate the tracker.
2. `tickets/ticket_db.py` and `ticket_viewer.py` provide a durable markdown
   tracker with a rebuildable SQLite cache.
3. `comms-v4` provides the daemon/API/CLI/dashboard layer for structured
   multi-agent coordination.
4. Role archetypes are advisory metadata: built-ins are enumerated in
   `docs/ARCHETYPES.md`, and projects can extend them without changing source.

The repository should stay portable:

- commit source, reusable docs, tests, and install scripts;
- keep Windows PowerShell/`.cmd` helpers in parity with Bash helpers;
- do not commit local daemon databases, `.tickets.db`, logs, dependency
  directories, generated handoff bundles, comms exports, project ticket
  corpora, or archives;
- keep project-specific tickets and comms state out of this repository.

New projects can install only the reusable tracker bundle with
`scripts/install-ticket-tracker.sh`; their `T-*.md` files and comms exports are
operational data for that project, not Agent C2 source.
