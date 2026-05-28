#!/usr/bin/env python3
"""Rebuild a comms v4 SQLite db from markdown export files."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

COMMS_V4_ROOT = Path(__file__).resolve().parents[1]
DAEMON_ROOT = COMMS_V4_ROOT / "daemon"
sys.path.insert(0, str(DAEMON_ROOT))

from comms_v4_daemon.db import SCHEMA_PATH  # noqa: E402


def extract_json(path: Path):
    text = path.read_text(encoding="utf-8")
    start = text.index("```json") + len("```json")
    end = text.index("```", start)
    return json.loads(text[start:end].strip())


def rebuild(export_root: Path, db_path: Path) -> dict[str, int]:
    if db_path.exists():
        db_path.unlink()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(db_path)
    connection.execute("PRAGMA foreign_keys = ON")
    connection.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))

    territories = [extract_json(path) for path in sorted((export_root / "territories").glob("*.md"))]
    agents = [extract_json(path) for path in sorted((export_root / "agents").glob("*.md"))]
    tasks = [extract_json(path) for path in sorted((export_root / "tasks").glob("*.md"))]
    messages = _load_messages(export_root)

    for territory in territories:
        connection.execute(
            """
            INSERT INTO territories (
                id, display_name, domain, svg_path, centroid_x, centroid_y, state, notes
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                territory["id"],
                territory["display_name"],
                territory["domain"],
                territory["svg_path"],
                territory["centroid_x"],
                territory["centroid_y"],
                territory["state"],
                territory["notes"],
            ),
        )

    current_tasks = {}
    for agent in agents:
        current_tasks[agent["id"]] = agent["current_task"]
        connection.execute(
            """
            INSERT INTO agents (id, display_name, role, status, current_task, last_seen, created_at)
            VALUES (?, ?, ?, ?, NULL, ?, ?)
            """,
            (
                agent["id"],
                agent["display_name"],
                agent["role"],
                agent["status"],
                agent["last_seen"],
                agent["created_at"],
            ),
        )

    for task in tasks:
        connection.execute(
            """
            INSERT INTO tasks (
                id, title, brief_path, state, assigned_to, territory_id, priority,
                evidence, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                task["id"],
                task["title"],
                task["brief_path"],
                task["state"],
                task["assigned_to"],
                task["territory_id"],
                task["priority"],
                json.dumps(task["evidence"]),
                task["created_at"],
                task["updated_at"],
            ),
        )

    for task in tasks:
        for dependency in task["dependencies"]:
            connection.execute(
                "INSERT INTO task_dependencies (task_id, depends_on) VALUES (?, ?)",
                (task["id"], dependency),
            )

    for agent_id, current_task in current_tasks.items():
        connection.execute(
            "UPDATE agents SET current_task = ? WHERE id = ?",
            (current_task, agent_id),
        )

    for message in messages:
        connection.execute(
            """
            INSERT INTO messages (
                id, from_agent, to_agent, task_id, re_message_id, subject,
                body, priority, status, verbosity, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                message["id"],
                message["from_agent"],
                message["to_agent"],
                message["task_id"],
                message["re_message_id"],
                message["subject"],
                message["body"],
                message["priority"],
                message["status"],
                message["verbosity"],
                message["created_at"],
            ),
        )

    connection.commit()
    counts = {
        table: connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        for table in ("agents", "territories", "tasks", "task_dependencies", "messages")
    }
    connection.close()
    return counts


def _load_messages(export_root: Path) -> list[dict]:
    messages = []
    for path in sorted((export_root / "channels").glob("*/log.md")):
        messages.extend(extract_json(path))
    for path in sorted((export_root / "broadcasts").glob("*.md")):
        messages.extend(extract_json(path))
    return sorted(messages, key=lambda item: (item["created_at"], item["id"]))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--export-root", type=Path, default=COMMS_V4_ROOT / "exported")
    parser.add_argument("--db", type=Path, default=COMMS_V4_ROOT / "state" / "state.db")
    args = parser.parse_args()
    counts = rebuild(args.export_root, args.db)
    print(json.dumps(counts, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
