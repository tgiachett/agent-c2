"""SQLite schema, seed data, and read helpers for comms v4."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import time
import uuid
from datetime import UTC, datetime
from fnmatch import fnmatch
from glob import glob
from pathlib import Path
from typing import Any

from .archetypes import list_archetypes as _list_archetypes
from .export import export_all
from .models import (
    Agent,
    Archetype,
    AgentStatusUpdate,
    Message,
    MessageCreate,
    Task,
    TaskAssign,
    TaskCreate,
    TaskDependencyCreate,
    TaskDetail,
    TaskStateUpdate,
    Territory,
    Ticket,
    TicketCreate,
    TicketExportResult,
    TicketGantt,
    TicketImportResult,
    TicketPatch,
)

COMMS_V4_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DB_PATH = COMMS_V4_ROOT / "state" / "state.db"
SCHEMA_PATH = Path(__file__).with_name("schema.sql")


def db_path() -> Path:
    return Path(os.environ.get("QTC_DB_PATH", DEFAULT_DB_PATH)).expanduser()


def connect(path: Path | None = None) -> sqlite3.Connection:
    target = path or db_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(target)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def initialize_database(path: Path | None = None) -> None:
    with connect(path) as connection:
        connection.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        _migrate_extensible_agent_roles(connection)
        _migrate_ticket_ops_type(connection)
        _seed(connection)
        export_all(connection)


def list_archetypes() -> list[Archetype]:
    return [Archetype.model_validate(item) for item in _list_archetypes()]


def list_agents() -> list[Agent]:
    with connect() as connection:
        rows = connection.execute(
            "SELECT * FROM agents ORDER BY id"
        ).fetchall()
    return [Agent.model_validate(dict(row)) for row in rows]


def get_agent(agent_id: str) -> Agent | None:
    with connect() as connection:
        row = connection.execute(
            "SELECT * FROM agents WHERE id = ?",
            (agent_id,),
        ).fetchone()
    return Agent.model_validate(dict(row)) if row else None


def list_tasks(state: str | None = None, territory: str | None = None) -> list[Task]:
    clauses: list[str] = []
    params: list[Any] = []
    if state:
        clauses.append("state = ?")
        params.append(state)
    if territory:
        clauses.append("territory_id = ?")
        params.append(territory)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with connect() as connection:
        rows = connection.execute(
            f"SELECT * FROM tasks {where} ORDER BY priority DESC, updated_at DESC, id",
            params,
        ).fetchall()
    return [_task_from_row(row) for row in rows]


def get_task(task_id: str) -> TaskDetail | None:
    with connect() as connection:
        row = connection.execute(
            "SELECT * FROM tasks WHERE id = ?",
            (task_id,),
        ).fetchone()
        if not row:
            return None
        dependencies = [
            dep_row["depends_on"]
            for dep_row in connection.execute(
                "SELECT depends_on FROM task_dependencies WHERE task_id = ? ORDER BY depends_on",
                (task_id,),
            ).fetchall()
        ]
    task = _task_from_row(row).model_dump()
    task["dependencies"] = dependencies
    return TaskDetail.model_validate(task)


def list_ready_tasks() -> list[Task]:
    with connect() as connection:
        rows = connection.execute(
            """
            SELECT t.*
            FROM tasks t
            WHERE t.state = 'todo'
              AND NOT EXISTS (
                  SELECT 1
                  FROM task_dependencies d
                  JOIN tasks dep ON dep.id = d.depends_on
                  WHERE d.task_id = t.id
                    AND dep.state != 'done'
              )
            ORDER BY t.priority DESC, t.updated_at DESC, t.id
            """
        ).fetchall()
    return [_task_from_row(row) for row in rows]


def critical_path(target: str) -> list[Task]:
    with connect() as connection:
        if not _exists(connection, "tasks", target):
            raise LookupError("task not found")
        ordered_ids: list[str] = []
        seen: set[str] = set()

        def visit(task_id: str) -> None:
            if task_id in seen:
                return
            seen.add(task_id)
            dependencies = [
                row["depends_on"]
                for row in connection.execute(
                    "SELECT depends_on FROM task_dependencies WHERE task_id = ? ORDER BY depends_on",
                    (task_id,),
                )
            ]
            for dependency in dependencies:
                visit(dependency)
            ordered_ids.append(task_id)

        visit(target)
        rows = [
            connection.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
            for task_id in ordered_ids
        ]
    return [_task_from_row(row) for row in rows if row is not None]


def list_territories() -> list[Territory]:
    with connect() as connection:
        rows = connection.execute(
            "SELECT * FROM territories ORDER BY display_name"
        ).fetchall()
    return [Territory.model_validate(dict(row)) for row in rows]


def list_messages(to_agent: str | None = None, since: int | None = None) -> list[Message]:
    clauses: list[str] = []
    params: list[Any] = []
    if to_agent:
        clauses.append("(to_agent = ? OR to_agent IS NULL)")
        params.append(to_agent)
    if since is not None:
        clauses.append("created_at > ?")
        params.append(since)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with connect() as connection:
        rows = connection.execute(
            f"SELECT * FROM messages {where} ORDER BY created_at, id",
            params,
        ).fetchall()
    return [Message.model_validate(dict(row)) for row in rows]


def create_message(payload: MessageCreate) -> Message:
    message_id = str(uuid.uuid4())
    now = _now_ms()
    with connect() as connection:
        try:
            connection.execute(
                """
                INSERT INTO messages (
                    id, from_agent, to_agent, task_id, re_message_id, subject,
                    body, priority, status, verbosity, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'open', ?, ?)
                """,
                (
                    message_id,
                    payload.from_agent,
                    payload.to_agent,
                    payload.task_id,
                    payload.re_message_id,
                    payload.subject,
                    payload.body,
                    payload.priority,
                    payload.verbosity,
                    now,
                ),
            )
        except sqlite3.IntegrityError as error:
            raise ValueError(str(error)) from error
        row = connection.execute(
            "SELECT * FROM messages WHERE id = ?",
            (message_id,),
        ).fetchone()
        export_all(connection)
    return Message.model_validate(dict(row))


def set_agent_status(agent_id: str, payload: AgentStatusUpdate) -> Agent:
    now = _now_ms()
    with connect() as connection:
        row = connection.execute(
            "SELECT * FROM agents WHERE id = ?",
            (agent_id,),
        ).fetchone()
        if not row:
            raise LookupError("agent not found")

        current_task = payload.current_task
        if current_task is not None and not _exists(connection, "tasks", current_task):
            raise ValueError(f"task does not exist: {current_task}")

        try:
            connection.execute(
                """
                UPDATE agents
                SET status = ?, current_task = ?, last_seen = ?
                WHERE id = ?
                """,
                (payload.state, current_task, now, agent_id),
            )
        except sqlite3.IntegrityError as error:
            raise ValueError(str(error)) from error

        connection.execute(
            """
            INSERT INTO status_events (
                id, agent_id, from_state, to_state, task_id, note, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(uuid.uuid4()),
                agent_id,
                row["status"],
                payload.state,
                current_task,
                payload.note,
                now,
            ),
        )
        updated = connection.execute(
            "SELECT * FROM agents WHERE id = ?",
            (agent_id,),
        ).fetchone()
        export_all(connection)
    return Agent.model_validate(dict(updated))


def create_task(payload: TaskCreate) -> TaskDetail:
    now = _now_ms()
    with connect() as connection:
        try:
            connection.execute(
                """
                INSERT INTO tasks (
                    id, title, brief_path, state, assigned_to, territory_id, priority,
                    evidence, created_at, updated_at
                )
                VALUES (?, ?, ?, 'todo', NULL, ?, ?, ?, ?, ?)
                """,
                (
                    payload.id,
                    payload.title,
                    payload.brief_path,
                    payload.territory,
                    payload.priority,
                    json.dumps({}),
                    now,
                    now,
                ),
            )
            for dependency in payload.deps:
                connection.execute(
                    "INSERT INTO task_dependencies (task_id, depends_on) VALUES (?, ?)",
                    (payload.id, dependency),
                )
        except sqlite3.IntegrityError as error:
            raise ValueError(str(error)) from error
        export_all(connection)

    created = get_task(payload.id)
    if not created:
        raise RuntimeError("created task could not be loaded")
    return created


def set_task_state(task_id: str, payload: TaskStateUpdate) -> TaskDetail:
    now = _now_ms()
    with connect() as connection:
        row = connection.execute(
            "SELECT * FROM tasks WHERE id = ?",
            (task_id,),
        ).fetchone()
        if not row:
            raise LookupError("task not found")

        if payload.state == "done":
            unfinished = connection.execute(
                """
                SELECT dep.id, dep.state
                FROM task_dependencies d
                JOIN tasks dep ON dep.id = d.depends_on
                WHERE d.task_id = ?
                  AND dep.state != 'done'
                ORDER BY dep.id
                """,
                (task_id,),
            ).fetchall()
            if unfinished:
                names = ", ".join(f"{item['id']}={item['state']}" for item in unfinished)
                raise ValueError(f"cannot mark done; unfinished dependencies: {names}")

        evidence = payload.evidence if payload.evidence is not None else _task_from_row(row).evidence
        try:
            connection.execute(
                """
                UPDATE tasks
                SET state = ?, evidence = ?, updated_at = ?
                WHERE id = ?
                """,
                (payload.state, json.dumps(evidence), now, task_id),
            )
        except sqlite3.IntegrityError as error:
            raise ValueError(str(error)) from error
        export_all(connection)

    updated = get_task(task_id)
    if not updated:
        raise RuntimeError("updated task could not be loaded")
    return updated


def assign_task(task_id: str, payload: TaskAssign) -> TaskDetail:
    now = _now_ms()
    with connect() as connection:
        if not _exists(connection, "tasks", task_id):
            raise LookupError("task not found")
        if not _exists(connection, "agents", payload.agent_id):
            raise ValueError(f"agent does not exist: {payload.agent_id}")
        connection.execute(
            """
            UPDATE tasks
            SET assigned_to = ?, updated_at = ?
            WHERE id = ?
            """,
            (payload.agent_id, now, task_id),
        )
        export_all(connection)

    updated = get_task(task_id)
    if not updated:
        raise RuntimeError("assigned task could not be loaded")
    return updated


def add_task_dependency(task_id: str, payload: TaskDependencyCreate) -> TaskDetail:
    if task_id == payload.depends_on:
        raise ValueError("task cannot depend on itself")
    with connect() as connection:
        if not _exists(connection, "tasks", task_id):
            raise LookupError("task not found")
        if not _exists(connection, "tasks", payload.depends_on):
            raise ValueError(f"dependency task does not exist: {payload.depends_on}")
        try:
            connection.execute(
                "INSERT INTO task_dependencies (task_id, depends_on) VALUES (?, ?)",
                (task_id, payload.depends_on),
            )
        except sqlite3.IntegrityError as error:
            raise ValueError(str(error)) from error
        export_all(connection)

    updated = get_task(task_id)
    if not updated:
        raise RuntimeError("dependency-updated task could not be loaded")
    return updated


def list_tickets(
    *,
    status: str | None = None,
    queue: str | None = None,
    type: str | None = None,
    priority: str | None = None,
    label: str | None = None,
) -> list[Ticket]:
    clauses: list[str] = []
    params: list[Any] = []
    if status:
        clauses.append("t.status = ?")
        params.append(status)
    if queue:
        clauses.append("t.queue = ?")
        params.append(queue)
    if type:
        clauses.append("t.type = ?")
        params.append(type)
    if priority:
        clauses.append("t.priority = ?")
        params.append(priority)
    if label:
        clauses.append(
            "EXISTS (SELECT 1 FROM ticket_labels l WHERE l.ticket_id = t.id AND l.label = ?)"
        )
        params.append(label)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with connect() as connection:
        rows = connection.execute(
            f"SELECT t.* FROM tickets t {where} ORDER BY t.priority, t.queue, t.id",
            params,
        ).fetchall()
        return [_ticket_from_row(connection, row) for row in rows]


def get_ticket(ticket_id: str) -> Ticket | None:
    with connect() as connection:
        row = connection.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
        return _ticket_from_row(connection, row) if row else None


def create_ticket(payload: TicketCreate) -> Ticket:
    now = _now_ms()
    created_at = payload.created_at or now
    with connect() as connection:
        _upsert_ticket(connection, payload, created_at=created_at, updated_at=now)
        _replace_ticket_dependencies(connection, payload)
        export_all(connection)
    created = get_ticket(payload.id)
    if not created:
        raise RuntimeError("created ticket could not be loaded")
    return created


def patch_ticket(ticket_id: str, payload: TicketPatch) -> Ticket:
    now = _now_ms()
    with connect() as connection:
        row = connection.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
        if not row:
            raise LookupError("ticket not found")
        current = dict(row)
        next_status = payload.status or current["status"]
        if payload.status == "in-progress":
            _enforce_ticket_unblocked(connection, ticket_id)
            _enforce_ticket_no_surface_conflict(connection, ticket_id)

        fields: list[str] = []
        params: list[Any] = []
        for column, value in (
            ("status", payload.status),
            ("assignee", payload.assignee),
            ("queue", payload.queue),
            ("priority", payload.priority),
            ("closeout_ref", payload.closeout_ref),
            ("blocked_reason", payload.blocked_reason),
        ):
            if value is not None:
                fields.append(f"{column} = ?")
                params.append(value)
        fields.append("updated_at = ?")
        params.append(now)
        params.append(ticket_id)
        try:
            connection.execute(f"UPDATE tickets SET {', '.join(fields)} WHERE id = ?", params)
            if payload.commits is not None:
                connection.execute("DELETE FROM ticket_commits WHERE ticket_id = ?", (ticket_id,))
                connection.executemany(
                    "INSERT INTO ticket_commits (ticket_id, sha) VALUES (?, ?)",
                    [(ticket_id, sha) for sha in payload.commits],
                )
            if payload.status is not None:
                connection.execute(
                    """
                    INSERT INTO ticket_status_transitions (
                        id, ticket_id, from_status, to_status, agent, reason, created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(uuid.uuid4()),
                        ticket_id,
                        current["status"],
                        next_status,
                        payload.agent,
                        payload.reason,
                        now,
                    ),
                )
        except sqlite3.IntegrityError as error:
            raise ValueError(str(error)) from error
        export_all(connection)
    updated = get_ticket(ticket_id)
    if not updated:
        raise RuntimeError("updated ticket could not be loaded")
    return updated


def ticket_dependency_graph(ticket_id: str) -> list[Ticket]:
    with connect() as connection:
        if not _exists(connection, "tickets", ticket_id):
            raise LookupError("ticket not found")
        seen: set[str] = set()
        ordered: list[str] = []

        def visit(current: str) -> None:
            if current in seen:
                return
            seen.add(current)
            related = [
                row["id"]
                for row in connection.execute(
                    """
                    SELECT blocked_by_ticket_id AS id FROM ticket_dependencies WHERE ticket_id = ?
                    UNION
                    SELECT ticket_id AS id FROM ticket_dependencies WHERE blocked_by_ticket_id = ?
                    ORDER BY id
                    """,
                    (current, current),
                )
            ]
            for item in related:
                visit(item)
            ordered.append(current)

        visit(ticket_id)
        rows = [
            connection.execute("SELECT * FROM tickets WHERE id = ?", (item,)).fetchone()
            for item in ordered
        ]
        return [_ticket_from_row(connection, row) for row in rows if row]


def ticket_gantt(queue: str | None = None) -> TicketGantt:
    tickets = list_tickets(queue=queue)
    active = [ticket for ticket in tickets if ticket.status in {"claimed", "in-progress", "review", "blocked"}]
    lines = ["ticket\tstatus\tqueue\tassignee\tblocked_by\tblocks\ttitle"]
    for ticket in active:
        lines.append(
            "\t".join(
                [
                    ticket.id,
                    ticket.status,
                    ticket.queue,
                    ticket.assignee,
                    ",".join(ticket.blocked_by) or "-",
                    ",".join(ticket.blocks) or "-",
                    ticket.title,
                ]
            )
        )
    return TicketGantt(lines=lines)


def import_tickets_from_glob(pattern: str) -> TicketImportResult:
    paths = [Path(path) for path in sorted(glob(pattern))]
    now = _now_ms()
    payloads = [_ticket_from_markdown(path) for path in paths]
    imported: list[Ticket] = []
    with connect() as connection:
        for payload in payloads:
            base_payload = payload.model_copy(update={"parent_id": None})
            _upsert_ticket(connection, base_payload, created_at=payload.created_at or now, updated_at=now)
        _replace_imported_ticket_parents(connection, payloads)
        _replace_imported_ticket_dependencies(connection, payloads)
        for payload in payloads:
            row = connection.execute("SELECT * FROM tickets WHERE id = ?", (payload.id,)).fetchone()
            imported.append(_ticket_from_row(connection, row))
        export_all(connection)
    return TicketImportResult(imported=len(imported), tickets=imported)


def export_tickets_to_markdown(directory: str | Path) -> TicketExportResult:
    target = Path(directory)
    target.mkdir(parents=True, exist_ok=True)
    tickets = list_tickets()
    for ticket in tickets:
        (target / f"{ticket.id}.md").write_text(_ticket_to_markdown(ticket), encoding="utf-8")
    return TicketExportResult(exported=len(tickets), directory=str(target))


def _upsert_ticket(
    connection: sqlite3.Connection,
    payload: TicketCreate,
    *,
    created_at: int,
    updated_at: int,
) -> None:
    try:
        connection.execute(
            """
            INSERT INTO tickets (
                id, type, priority, status, assignee, queue, parent_id, title,
                body_md, acceptance, created_by, created_at, updated_at, closeout_ref, blocked_reason
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                type = excluded.type,
                priority = excluded.priority,
                status = excluded.status,
                assignee = excluded.assignee,
                queue = excluded.queue,
                parent_id = excluded.parent_id,
                title = excluded.title,
                body_md = excluded.body_md,
                acceptance = excluded.acceptance,
                created_by = excluded.created_by,
                updated_at = excluded.updated_at,
                closeout_ref = excluded.closeout_ref,
                blocked_reason = excluded.blocked_reason
            """,
            (
                payload.id,
                payload.type,
                payload.priority,
                payload.status,
                payload.assignee,
                payload.queue,
                payload.parent_id,
                payload.title,
                payload.body_md,
                payload.acceptance,
                payload.created_by,
                created_at,
                updated_at,
                payload.closeout_ref,
                payload.blocked_reason,
            ),
        )
        for table in ("ticket_code_surfaces", "ticket_commits", "ticket_labels"):
            connection.execute(f"DELETE FROM {table} WHERE ticket_id = ?", (payload.id,))
        connection.executemany(
            "INSERT INTO ticket_code_surfaces (ticket_id, path_glob) VALUES (?, ?)",
            [(payload.id, item) for item in payload.code_surface],
        )
        connection.executemany(
            "INSERT INTO ticket_commits (ticket_id, sha) VALUES (?, ?)",
            [(payload.id, item) for item in payload.commits],
        )
        connection.executemany(
            "INSERT INTO ticket_labels (ticket_id, label) VALUES (?, ?)",
            [(payload.id, item) for item in payload.labels],
        )
    except sqlite3.IntegrityError as error:
        raise ValueError(str(error)) from error


def _replace_ticket_dependencies(connection: sqlite3.Connection, payload: TicketCreate) -> None:
    connection.execute(
        "DELETE FROM ticket_dependencies WHERE ticket_id = ? OR blocked_by_ticket_id = ?",
        (payload.id, payload.id),
    )
    _insert_ticket_dependencies(connection, [payload])


def _replace_imported_ticket_dependencies(
    connection: sqlite3.Connection,
    payloads: list[TicketCreate],
) -> None:
    if not payloads:
        return
    ticket_ids = sorted({payload.id for payload in payloads})
    placeholders = ",".join("?" for _ in ticket_ids)
    connection.execute(
        f"""
        DELETE FROM ticket_dependencies
        WHERE ticket_id IN ({placeholders})
           OR blocked_by_ticket_id IN ({placeholders})
        """,
        (*ticket_ids, *ticket_ids),
    )
    _insert_ticket_dependencies(connection, payloads)


def _replace_imported_ticket_parents(
    connection: sqlite3.Connection,
    payloads: list[TicketCreate],
) -> None:
    try:
        for payload in payloads:
            connection.execute(
                "UPDATE tickets SET parent_id = ? WHERE id = ?",
                (payload.parent_id, payload.id),
            )
    except sqlite3.IntegrityError as error:
        raise ValueError(str(error)) from error


def _insert_ticket_dependencies(
    connection: sqlite3.Connection,
    payloads: list[TicketCreate],
) -> None:
    dependency_rows: set[tuple[str, str]] = set()
    for payload in payloads:
        dependency_rows.update((payload.id, item) for item in payload.blocked_by)
        dependency_rows.update((item, payload.id) for item in payload.blocks)
    try:
        connection.executemany(
            "INSERT OR IGNORE INTO ticket_dependencies (ticket_id, blocked_by_ticket_id) VALUES (?, ?)",
            sorted(dependency_rows),
        )
    except sqlite3.IntegrityError as error:
        raise ValueError(str(error)) from error


def _ticket_from_markdown(path: Path) -> TicketCreate:
    frontmatter, body = _split_ticket_markdown(path)
    data = _parse_ticket_frontmatter(frontmatter)
    ticket_id = _frontmatter_string(data, "id")
    if not ticket_id:
        raise ValueError(f"ticket markdown missing id: {path}")
    parent = data.get("parent_id", data.get("parent"))
    return TicketCreate(
        id=ticket_id,
        type=_frontmatter_string(data, "type", "feat"),
        priority=_frontmatter_string(data, "priority", "P2"),
        status=_frontmatter_string(data, "status", "open"),
        assignee=_frontmatter_string(data, "assignee", "unassigned"),
        queue=_frontmatter_string(data, "queue", "orchestrator-route"),
        parent_id=None if parent in {None, ""} else str(parent),
        title=_frontmatter_string(data, "title", path.stem),
        body_md=body.lstrip("\n"),
        acceptance=_frontmatter_string(data, "acceptance", ""),
        created_by=_frontmatter_string(data, "created_by", "unknown"),
        closeout_ref=_frontmatter_string(data, "closeout_ref", ""),
        blocked_reason=_frontmatter_string(data, "blocked_reason", ""),
        blocked_by=_frontmatter_list(data.get("blocked_by")),
        blocks=_frontmatter_list(data.get("blocks")),
        code_surface=_frontmatter_list(data.get("code_surface")),
        commits=_frontmatter_list(data.get("commits")),
        labels=_frontmatter_list(data.get("labels")),
        created_at=_parse_ticket_time(data.get("created_at")),
    )


def _ticket_to_markdown(ticket: Ticket) -> str:
    lines = [
        "---",
        f"id: {ticket.id}",
        f"type: {ticket.type}",
        f"priority: {ticket.priority}",
        f"status: {ticket.status}",
        f"assignee: {ticket.assignee}",
        f"queue: {ticket.queue}",
        f"parent: {_yaml_scalar(ticket.parent_id)}",
        f"blocks: {_yaml_array(ticket.blocks)}",
        f"blocked_by: {_yaml_array(ticket.blocked_by)}",
    ]
    lines.extend(_yaml_list("code_surface", ticket.code_surface))
    lines.extend(
        [
            f"created_by: {ticket.created_by}",
            f"created_at: {_format_ticket_time(ticket.created_at)}",
            f"labels: {_yaml_array(ticket.labels)}",
            f"title: {_yaml_scalar(ticket.title)}",
            "acceptance: |",
        ]
    )
    lines.extend(f"  {line}" for line in ticket.acceptance.splitlines())
    if not ticket.acceptance:
        lines.append("  ")
    lines.append(f"commits: {_yaml_array(ticket.commits)}")
    lines.append(f"closeout_ref: {_yaml_scalar(ticket.closeout_ref)}")
    if ticket.blocked_reason:
        lines.append(f"blocked_reason: {_yaml_scalar(ticket.blocked_reason)}")
    lines.append("---")
    lines.append("")
    if ticket.body_md:
        lines.append(ticket.body_md.rstrip())
        lines.append("")
    return "\n".join(lines)


def _split_ticket_markdown(path: Path) -> tuple[str, str]:
    text = path.read_text(encoding="utf-8")
    match = re.match(r"\A---\r?\n(.*?)\r?\n---\r?\n?(.*)\Z", text, re.DOTALL)
    if not match:
        raise ValueError(f"ticket markdown missing frontmatter: {path}")
    return match.group(1), match.group(2)


def _parse_ticket_frontmatter(frontmatter: str) -> dict[str, object]:
    lines = frontmatter.splitlines()
    parsed: dict[str, object] = {}
    index = 0
    while index < len(lines):
        line = lines[index]
        if not line.strip():
            index += 1
            continue
        key, separator, raw_value = line.partition(":")
        if not separator:
            index += 1
            continue
        key = key.strip()
        value = raw_value.strip()
        if value == "|":
            block: list[str] = []
            index += 1
            while index < len(lines):
                child = lines[index]
                if child.startswith("  "):
                    block.append(child[2:])
                    index += 1
                    continue
                if not child.strip():
                    block.append("")
                    index += 1
                    continue
                break
            parsed[key] = "\n".join(block).rstrip()
            continue
        if value == "":
            items: list[object] = []
            index += 1
            while index < len(lines):
                child = lines[index]
                if not child.strip():
                    index += 1
                    continue
                if not child.startswith(" "):
                    break
                stripped = child.strip()
                if stripped.startswith("- "):
                    item = _parse_yaml_value(stripped[2:])
                    if item is not None:
                        items.append(item)
                index += 1
            parsed[key] = items
            continue
        parsed[key] = _parse_yaml_value(value)
        index += 1
    return parsed


def _parse_yaml_value(raw: str) -> object:
    value = _strip_inline_comment(raw).strip()
    if value in {"", "null", "Null", "NULL", "~"}:
        return None
    if value.startswith("[") and value.endswith("]"):
        return _parse_inline_list(value[1:-1])
    if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return value[1:-1]
    if len(value) >= 2 and value[0] == "'" and value[-1] == "'":
        return value[1:-1]
    return value


def _strip_inline_comment(value: str) -> str:
    in_single = False
    in_double = False
    escaped = False
    for index, char in enumerate(value):
        if escaped:
            escaped = False
            continue
        if char == "\\" and in_double:
            escaped = True
            continue
        if char == "'" and not in_double:
            in_single = not in_single
            continue
        if char == '"' and not in_single:
            in_double = not in_double
            continue
        if char == "#" and not in_single and not in_double:
            return value[:index].rstrip()
    return value


def _parse_inline_list(value: str) -> list[object]:
    items: list[object] = []
    current: list[str] = []
    in_single = False
    in_double = False
    escaped = False
    for char in value:
        if escaped:
            current.append(char)
            escaped = False
            continue
        if char == "\\" and in_double:
            current.append(char)
            escaped = True
            continue
        if char == "'" and not in_double:
            in_single = not in_single
            current.append(char)
            continue
        if char == '"' and not in_single:
            in_double = not in_double
            current.append(char)
            continue
        if char == "," and not in_single and not in_double:
            item = _parse_yaml_value("".join(current).strip())
            if item is not None:
                items.append(item)
            current = []
            continue
        current.append(char)
    tail = _parse_yaml_value("".join(current).strip())
    if tail is not None:
        items.append(tail)
    return items


def _frontmatter_string(data: dict[str, object], key: str, default: str = "") -> str:
    value = data.get(key)
    if value is None:
        return default
    return str(value)


def _frontmatter_list(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    text = str(value).strip()
    return [text] if text else []


def _parse_ticket_time(value: object) -> int | None:
    if value is None:
        return None
    if isinstance(value, int):
        return value
    text = str(value).strip()
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        pass
    if text.endswith("Z"):
        text = f"{text[:-1]}+00:00"
    return int(datetime.fromisoformat(text).timestamp() * 1000)


def _format_ticket_time(value: int) -> str:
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
    if re.fullmatch(r"[A-Za-z0-9_./@:+-]+", value):
        return value
    return json.dumps(value, ensure_ascii=False)


def _ticket_from_row(connection: sqlite3.Connection, row: sqlite3.Row) -> Ticket:
    data = dict(row)
    ticket_id = data["id"]
    data["parent_id"] = data.pop("parent_id")
    data["blocked_by"] = [
        item["blocked_by_ticket_id"]
        for item in connection.execute(
            "SELECT blocked_by_ticket_id FROM ticket_dependencies WHERE ticket_id = ? ORDER BY blocked_by_ticket_id",
            (ticket_id,),
        )
    ]
    data["blocks"] = [
        item["ticket_id"]
        for item in connection.execute(
            "SELECT ticket_id FROM ticket_dependencies WHERE blocked_by_ticket_id = ? ORDER BY ticket_id",
            (ticket_id,),
        )
    ]
    data["code_surface"] = [
        item["path_glob"]
        for item in connection.execute(
            "SELECT path_glob FROM ticket_code_surfaces WHERE ticket_id = ? ORDER BY path_glob",
            (ticket_id,),
        )
    ]
    data["commits"] = [
        item["sha"]
        for item in connection.execute(
            "SELECT sha FROM ticket_commits WHERE ticket_id = ? ORDER BY sha",
            (ticket_id,),
        )
    ]
    data["labels"] = [
        item["label"]
        for item in connection.execute(
            "SELECT label FROM ticket_labels WHERE ticket_id = ? ORDER BY label",
            (ticket_id,),
        )
    ]
    return Ticket.model_validate(data)


def _enforce_ticket_unblocked(connection: sqlite3.Connection, ticket_id: str) -> None:
    blockers = connection.execute(
        """
        SELECT b.id, b.status
        FROM ticket_dependencies d
        JOIN tickets b ON b.id = d.blocked_by_ticket_id
        WHERE d.ticket_id = ?
          AND b.status != 'done'
        ORDER BY b.id
        """,
        (ticket_id,),
    ).fetchall()
    if blockers:
        blocker = blockers[0]
        raise ValueError(f"blocked_by {blocker['id']} not done")


def _enforce_ticket_no_surface_conflict(connection: sqlite3.Connection, ticket_id: str) -> None:
    current_surfaces = _ticket_surfaces(connection, ticket_id)
    if not current_surfaces:
        return
    rows = connection.execute(
        "SELECT id FROM tickets WHERE status = 'in-progress' AND id != ? ORDER BY id",
        (ticket_id,),
    ).fetchall()
    for row in rows:
        other_surfaces = _ticket_surfaces(connection, row["id"])
        for left in current_surfaces:
            for right in other_surfaces:
                if _surfaces_overlap(left, right):
                    raise ValueError(f"conflict with {row['id']} on {left} vs {right}")


def _ticket_surfaces(connection: sqlite3.Connection, ticket_id: str) -> list[str]:
    return [
        row["path_glob"]
        for row in connection.execute(
            "SELECT path_glob FROM ticket_code_surfaces WHERE ticket_id = ?",
            (ticket_id,),
        )
    ]


def _surfaces_overlap(left: str, right: str) -> bool:
    left_norm = _surface_norm(left)
    right_norm = _surface_norm(right)
    if left_norm == right_norm:
        return True
    if any(char in left_norm for char in "*?[") or any(char in right_norm for char in "*?["):
        return fnmatch(left_norm, right_norm) or fnmatch(right_norm, left_norm)
    left_prefix = left_norm.rstrip("/") + "/"
    right_prefix = right_norm.rstrip("/") + "/"
    return left_prefix.startswith(right_prefix) or right_prefix.startswith(left_prefix)


def _surface_norm(value: str) -> str:
    return value.split("#", 1)[0].strip().rstrip()


def _task_from_row(row: sqlite3.Row) -> Task:
    data = dict(row)
    evidence = data.get("evidence")
    data["evidence"] = json.loads(evidence) if evidence else {}
    return Task.model_validate(data)


def _exists(connection: sqlite3.Connection, table: str, item_id: str) -> bool:
    row = connection.execute(
        f"SELECT 1 FROM {table} WHERE id = ?",
        (item_id,),
    ).fetchone()
    return row is not None


def _migrate_extensible_agent_roles(connection: sqlite3.Connection) -> None:
    row = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'agents'"
    ).fetchone()
    if not row or "CHECK (role IN" not in (row["sql"] or ""):
        return
    connection.executescript(
        """
        PRAGMA foreign_keys = OFF;
        CREATE TABLE agents_new (
            id              TEXT PRIMARY KEY,
            display_name    TEXT NOT NULL,
            role            TEXT NOT NULL,
            status          TEXT NOT NULL DEFAULT 'pending'
                            CHECK (status IN ('active','idle','blocked','pending','done','unused')),
            current_task    TEXT REFERENCES tasks(id) ON DELETE SET NULL,
            last_seen       INTEGER,
            created_at      INTEGER NOT NULL
        );
        INSERT INTO agents_new
            (id, display_name, role, status, current_task, last_seen, created_at)
        SELECT id, display_name, role, status, current_task, last_seen, created_at
        FROM agents;
        DROP TABLE agents;
        ALTER TABLE agents_new RENAME TO agents;
        PRAGMA foreign_keys = ON;
        """
    )


def _migrate_ticket_ops_type(connection: sqlite3.Connection) -> None:
    row = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'tickets'"
    ).fetchone()
    table_sql = row["sql"] if row else ""
    if not table_sql or "'ops'" in table_sql or "CHECK (type IN" not in table_sql:
        return
    connection.executescript(
        """
        PRAGMA foreign_keys = OFF;
        CREATE TABLE tickets_new (
            id              TEXT PRIMARY KEY,
            type            TEXT NOT NULL
                            CHECK (type IN ('bug','feat','perf','audit','spec','hardening','diagnostic','cleanup','ops')),
            priority        TEXT NOT NULL DEFAULT 'P2'
                            CHECK (priority IN ('P0','P1','P2','P3')),
            status          TEXT NOT NULL DEFAULT 'open'
                            CHECK (status IN ('open','claimed','in-progress','review','blocked','done','refuted','wontfix')),
            assignee        TEXT NOT NULL DEFAULT 'unassigned',
            queue           TEXT NOT NULL DEFAULT 'orchestrator-route',
            parent_id       TEXT REFERENCES tickets(id) ON DELETE SET NULL,
            title           TEXT NOT NULL,
            body_md         TEXT NOT NULL DEFAULT '',
            acceptance      TEXT NOT NULL DEFAULT '',
            created_by      TEXT NOT NULL DEFAULT 'unknown',
            created_at      INTEGER NOT NULL,
            updated_at      INTEGER NOT NULL,
            closeout_ref    TEXT NOT NULL DEFAULT '',
            blocked_reason  TEXT NOT NULL DEFAULT ''
        );
        INSERT INTO tickets_new
            (id, type, priority, status, assignee, queue, parent_id, title,
             body_md, acceptance, created_by, created_at, updated_at, closeout_ref, blocked_reason)
        SELECT id, type, priority, status, assignee, queue, parent_id, title,
               body_md, acceptance, created_by, created_at, updated_at, closeout_ref, blocked_reason
        FROM tickets;
        DROP TABLE tickets;
        ALTER TABLE tickets_new RENAME TO tickets;
        CREATE INDEX IF NOT EXISTS idx_tickets_queue ON tickets(queue, priority, status);
        CREATE INDEX IF NOT EXISTS idx_tickets_status ON tickets(status);
        PRAGMA foreign_keys = ON;
        """
    )


def _now_ms() -> int:
    return int(time.time() * 1000)


def _seed(connection: sqlite3.Connection) -> None:
    now = _now_ms()
    if connection.execute("SELECT COUNT(*) FROM agents").fetchone()[0] == 0:
        connection.executemany(
            """
            INSERT INTO agents (id, display_name, role, status, current_task, last_seen, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            [
                ("architect", "Architect", "orchestrator", "active", None, None, now),
                ("alpha", "Alpha", "implementation", "active", None, None, now),
                ("bravo", "Bravo", "implementation", "active", None, None, now),
                ("charlie", "Charlie", "implementation", "active", None, None, now),
                ("delta", "Delta", "research", "active", None, None, now),
                ("echo", "Echo", "audit", "idle", None, None, now),
                ("foxtrot", "Foxtrot", "builder", "active", None, None, now),
            ],
        )

    if connection.execute("SELECT COUNT(*) FROM territories").fetchone()[0] == 0:
        connection.executemany(
            """
            INSERT INTO territories (
                id, display_name, domain, svg_path, centroid_x, centroid_y, state, notes
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            _territory_seed_rows(),
        )

    if connection.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 0:
        task_rows = [
            (
                "comms-v4-phase-0",
                "Daemon skeleton and health endpoint",
                "quadtree-terrain/docs/agent-briefs/foxtrot-comms-v4-charter.md",
                "done",
                "foxtrot",
                "puglia",
                "normal",
                json.dumps({
                    "commits": ["b927f1c"],
                    "checks": ["curl /health 200"],
                    "concern": "Comms protocol",
                    "tags": ["comms"],
                    "docs": [
                        {
                            "kind": "brief",
                            "label": "Foxtrot comms v4 charter",
                            "path": "quadtree-terrain/docs/agent-briefs/foxtrot-comms-v4-charter.md",
                        },
                        {
                            "kind": "implementation-guide",
                            "label": "comms v4 implementation guide",
                            "path": "quadtree-terrain/comms-v4/IMPL_GUIDE.md",
                        },
                    ],
                }),
                now,
                now,
            ),
            (
                "comms-v4-phase-1",
                "DB schema, seed data, and read API",
                "quadtree-terrain/comms-v4/IMPL_GUIDE.md",
                "in_progress",
                "foxtrot",
                "puglia",
                "normal",
                json.dumps({
                    "concern": "Comms protocol",
                    "tags": ["comms"],
                    "docs": [
                        {
                            "kind": "implementation-guide",
                            "label": "comms v4 implementation guide",
                            "path": "quadtree-terrain/comms-v4/IMPL_GUIDE.md",
                        },
                        {
                            "kind": "design",
                            "label": "comms v4 design",
                            "path": "quadtree-terrain/comms-v4/DESIGN.md",
                        },
                    ],
                }),
                now,
                now,
            ),
            (
                "demo-0-visual",
                "Visual terrain demo readiness",
                None,
                "todo",
                None,
                "tuscany",
                "high",
                json.dumps({}),
                now,
                now,
            ),
        ]
        connection.executemany(
            """
            INSERT INTO tasks (
                id, title, brief_path, state, assigned_to, territory_id, priority,
                evidence, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            task_rows,
        )
        connection.execute(
            "INSERT INTO task_dependencies (task_id, depends_on) VALUES (?, ?)",
            ("comms-v4-phase-1", "comms-v4-phase-0"),
        )
        connection.execute(
            "UPDATE agents SET current_task = ? WHERE id = ?",
            ("comms-v4-phase-1", "foxtrot"),
        )


def _territory_seed_rows() -> list[tuple[str, str, str, None, float, float, str, str]]:
    return [
        ("abruzzo", "Abruzzo", "Performance budgets", None, 666.0, 371.0, "unconquered", "Budget enforcement territory."),
        ("basilicata", "Basilicata", "Future v0.2 work", None, 684.0, 520.0, "unconquered", "Reserved for later scope."),
        ("calabria", "Calabria", "Compression/encoding", None, 728.0, 612.0, "unconquered", "R16 and EXR format details."),
        ("campania", "Campania", "Rust core", None, 620.0, 491.0, "unconquered", "Core engine workhorse."),
        ("emilia_romagna", "Emilia-Romagna", "Audit/compliance", None, 482.0, 262.0, "unconquered", "Compliance and review territory."),
        ("friuli", "Friuli-Venezia Giulia", "Performance/benchmarking", None, 642.0, 169.0, "unconquered", "Empirical border territory."),
        ("lazio", "Lazio", "API contract", None, 556.0, 385.0, "unconquered", "Cross-cutting hub."),
        ("liguria", "Liguria", "Streaming I/O", None, 374.0, 263.0, "unconquered", "Data flow in and out."),
        ("lombardy", "Lombardy", "LOD selection", None, 446.0, 156.0, "unconquered", "Industrial precision."),
        ("marche", "Marche", "Tests/validation", None, 594.0, 317.0, "unconquered", "Quiet central validation."),
        ("molise", "Molise", "Reserved", None, 637.0, 428.0, "unconquered", "Small future task reserve."),
        ("piedmont", "Piedmont", "CLI/tooling", None, 330.0, 173.0, "unconquered", "Auxiliary tooling support."),
        ("puglia", "Puglia", "Comms protocol", None, 741.0, 481.0, "partial", "Comms v4 build territory."),
        ("sardinia", "Sardinia", "Bake outputs/data artifacts", None, 318.0, 527.0, "unconquered", "Artifact storage island."),
        ("sicily", "Sicily", "Pipeline/data wrangling", None, 574.0, 673.0, "unconquered", "Raw data frontier."),
        ("trentino", "Trentino-Alto Adige", "Geometry/math", None, 505.0, 105.0, "unconquered", "CDLOD math territory."),
        ("tuscany", "Tuscany", "Godot adapter/rendering", None, 462.0, 326.0, "unconquered", "Rendering territory."),
        ("umbria", "Umbria", "Documentation", None, 547.0, 337.0, "unconquered", "Contemplative documentation center."),
        ("valle_aosta", "Valle d'Aosta", "Small-task reserve", None, 305.0, 109.0, "unconquered", "Reserved northern slot."),
        ("veneto", "Veneto", "Research", None, 586.0, 193.0, "unconquered", "Merchant intelligence quarter."),
    ]
