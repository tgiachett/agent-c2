#!/usr/bin/env python3
"""Smoke-test comms v4 ticket import, queue query, blocking, and Gantt output."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

COMMS_V4_ROOT = Path(__file__).resolve().parents[1]
DAEMON_ROOT = COMMS_V4_ROOT / "daemon"
REPO_ROOT = COMMS_V4_ROOT.parents[1]
DEFAULT_ROOT = Path(tempfile.gettempdir()) / "qtc-ticket-smoke"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", type=Path, default=DEFAULT_ROOT / "state.db")
    parser.add_argument("--export-root", type=Path, default=DEFAULT_ROOT / "exported")
    parser.add_argument(
        "--tickets-glob",
        default=str(REPO_ROOT / "tickets" / "T-*.md"),
    )
    parser.add_argument("--reset", action="store_true", help="remove the target smoke DB first")
    args = parser.parse_args()

    if args.reset and args.db.exists():
        args.db.unlink()
    args.db.parent.mkdir(parents=True, exist_ok=True)
    args.export_root.mkdir(parents=True, exist_ok=True)
    os.environ["QTC_DB_PATH"] = str(args.db)
    os.environ["QTC_EXPORT_ROOT"] = str(args.export_root)
    sys.path.insert(0, str(DAEMON_ROOT))

    from comms_v4_daemon import db  # noqa: PLC0415
    from comms_v4_daemon.models import TicketPatch  # noqa: PLC0415

    db.initialize_database()
    imported = db.import_tickets_from_glob(args.tickets_glob)
    charlie_ids = [ticket.id for ticket in db.list_tickets(queue="charlie-rust")]
    expected = {"T-SPEC-001", "T-SPEC-002"}
    missing = sorted(expected.difference(charlie_ids))
    if missing:
        raise SystemExit(f"missing charlie-rust tickets: {', '.join(missing)}")

    try:
        db.patch_ticket("T-SPEC-002", TicketPatch(status="in-progress", agent="smoke"))
    except ValueError as error:
        blocked_rejection = str(error)
    else:
        raise SystemExit("T-SPEC-002 transition unexpectedly succeeded")

    if blocked_rejection != "blocked_by T-SPEC-001 not done":
        raise SystemExit(f"unexpected blocked rejection: {blocked_rejection}")

    gantt = db.ticket_gantt(queue="charlie-rust")
    print(
        json.dumps(
            {
                "imported": imported.imported,
                "charlie_rust": charlie_ids,
                "blocked_rejection": blocked_rejection,
                "gantt": gantt.lines,
                "db": str(args.db),
                "export_root": str(args.export_root),
            },
            indent=2,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
