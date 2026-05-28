"""Markdown export for comms v4 runtime state."""

from __future__ import annotations

import json
import os
import re
import sqlite3
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

COMMS_V4_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_EXPORT_ROOT = COMMS_V4_ROOT / "exported"


def export_root() -> Path:
    return Path(os.environ.get("QTC_EXPORT_ROOT", DEFAULT_EXPORT_ROOT)).expanduser()


def export_all(connection: sqlite3.Connection, root: Path | None = None) -> None:
    target = root or export_root()
    _ensure_dirs(target)
    _clear_markdown(target)

    agents = [dict(row) for row in connection.execute("SELECT * FROM agents ORDER BY id")]
    territories = [
        dict(row)
        for row in connection.execute("SELECT * FROM territories ORDER BY display_name")
    ]
    tasks = [_task_payload(connection, row) for row in connection.execute("SELECT * FROM tasks ORDER BY id")]
    tickets = [_ticket_payload(connection, row) for row in connection.execute("SELECT * FROM tickets ORDER BY id")]
    messages = [dict(row) for row in connection.execute("SELECT * FROM messages ORDER BY created_at, id")]

    for agent in agents:
        _write_json_doc(target / "agents" / f"{agent['id']}.md", f"agent: {agent['id']}", agent)

    for territory in territories:
        _write_json_doc(
            target / "territories" / f"{territory['id']}.md",
            f"territory: {territory['id']}",
            territory,
        )

    for task in tasks:
        _write_json_doc(target / "tasks" / f"{task['id']}.md", f"task: {task['id']}", task)

    for ticket in tickets:
        _write_ticket_doc(target / "tickets" / f"{ticket['id']}.md", ticket)

    _write_message_exports(target, messages)
    _write_json_doc(
        target / "snapshots" / "latest.md",
        "snapshot: latest",
        {
            "counts": {
                "agents": len(agents),
                "territories": len(territories),
                "tasks": len(tasks),
                "tickets": len(tickets),
                "messages": len(messages),
            },
            "agents": agents,
            "territories": territories,
            "tasks": tasks,
            "tickets": tickets,
        },
    )


def _ensure_dirs(root: Path) -> None:
    for relative in (
        "agents",
        "tasks",
        "tickets",
        "territories",
        "channels",
        "broadcasts",
        "snapshots",
    ):
        (root / relative).mkdir(parents=True, exist_ok=True)


def _clear_markdown(root: Path) -> None:
    for path in root.rglob("*.md"):
        path.unlink()


def _task_payload(connection: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    evidence = data.get("evidence")
    data["evidence"] = json.loads(evidence) if evidence else {}
    data["dependencies"] = [
        dep["depends_on"]
        for dep in connection.execute(
            "SELECT depends_on FROM task_dependencies WHERE task_id = ? ORDER BY depends_on",
            (data["id"],),
        )
    ]
    return data


def _ticket_payload(connection: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    ticket_id = data["id"]
    data["blocked_by"] = _ticket_values(
        connection,
        "SELECT blocked_by_ticket_id FROM ticket_dependencies WHERE ticket_id = ? ORDER BY blocked_by_ticket_id",
        ticket_id,
        "blocked_by_ticket_id",
    )
    data["blocks"] = _ticket_values(
        connection,
        "SELECT ticket_id FROM ticket_dependencies WHERE blocked_by_ticket_id = ? ORDER BY ticket_id",
        ticket_id,
        "ticket_id",
    )
    data["code_surface"] = _ticket_values(
        connection,
        "SELECT path_glob FROM ticket_code_surfaces WHERE ticket_id = ? ORDER BY path_glob",
        ticket_id,
        "path_glob",
    )
    data["commits"] = _ticket_values(
        connection,
        "SELECT sha FROM ticket_commits WHERE ticket_id = ? ORDER BY sha",
        ticket_id,
        "sha",
    )
    data["labels"] = _ticket_values(
        connection,
        "SELECT label FROM ticket_labels WHERE ticket_id = ? ORDER BY label",
        ticket_id,
        "label",
    )
    return data


def _ticket_values(
    connection: sqlite3.Connection,
    query: str,
    ticket_id: str,
    column: str,
) -> list[str]:
    return [row[column] for row in connection.execute(query, (ticket_id,))]


def _write_ticket_doc(path: Path, ticket: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "---",
        f"id: {ticket['id']}",
        f"type: {ticket['type']}",
        f"priority: {ticket['priority']}",
        f"status: {ticket['status']}",
        f"assignee: {ticket['assignee']}",
        f"queue: {ticket['queue']}",
        f"parent: {_yaml_scalar(ticket['parent_id'])}",
        f"blocks: {_yaml_array(ticket['blocks'])}",
        f"blocked_by: {_yaml_array(ticket['blocked_by'])}",
    ]
    lines.extend(_yaml_list("code_surface", ticket["code_surface"]))
    lines.extend(
        [
            f"created_by: {ticket['created_by']}",
            f"created_at: {_format_time(ticket['created_at'])}",
            f"labels: {_yaml_array(ticket['labels'])}",
            f"title: {_yaml_scalar(ticket['title'])}",
            "acceptance: |",
        ]
    )
    acceptance = ticket.get("acceptance") or ""
    lines.extend(f"  {line}" for line in acceptance.splitlines())
    if not acceptance:
        lines.append("  ")
    lines.append(f"commits: {_yaml_array(ticket['commits'])}")
    lines.append(f"closeout_ref: {_yaml_scalar(ticket['closeout_ref'])}")
    if ticket.get("blocked_reason"):
        lines.append(f"blocked_reason: {_yaml_scalar(ticket['blocked_reason'])}")
    lines.append("---")
    lines.append("")
    body = (ticket.get("body_md") or "").rstrip()
    if body:
        lines.append(body)
        lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")


def _write_message_exports(root: Path, messages: list[dict[str, Any]]) -> None:
    channels: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    broadcasts: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for message in messages:
        if message["to_agent"] is None:
            broadcasts[message["from_agent"]].append(message)
        else:
            channels[(message["from_agent"], message["to_agent"])].append(message)

    for (from_agent, to_agent), channel_messages in channels.items():
        path = root / "channels" / f"{from_agent}-{to_agent}" / "log.md"
        _write_json_doc(path, f"channel: {from_agent} -> {to_agent}", channel_messages)

    for from_agent, broadcast_messages in broadcasts.items():
        path = root / "broadcasts" / f"from-{from_agent}.md"
        _write_json_doc(path, f"broadcast: {from_agent}", broadcast_messages)


def _write_json_doc(path: Path, title: str, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "\n".join(
        [
            f"# {title}",
            "",
            "```json",
            json.dumps(payload, indent=2, sort_keys=True),
            "```",
            "",
        ]
    )
    path.write_text(text, encoding="utf-8")


def _format_time(value: int) -> str:
    return datetime.fromtimestamp(value / 1000, UTC).isoformat().replace("+00:00", "Z")


def _yaml_list(key: str, values: list[str]) -> list[str]:
    if not values:
        return [f"{key}: []"]
    lines = [f"{key}:"]
    lines.extend(f"  - {_yaml_scalar(value)}" for value in values)
    return lines


def _yaml_array(values: list[str]) -> str:
    if not values:
        return "[]"
    return "[" + ", ".join(_yaml_scalar(value) for value in values) + "]"


def _yaml_scalar(value: str | None) -> str:
    if value is None:
        return "null"
    if value == "":
        return '""'
    if re.fullmatch(r"[A-Za-z0-9_./@:+-]+", str(value)):
        return str(value)
    return json.dumps(str(value), ensure_ascii=False)
