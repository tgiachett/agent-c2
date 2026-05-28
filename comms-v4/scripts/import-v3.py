#!/usr/bin/env python3
"""Import active v3 markdown comms into a comms v4 SQLite database."""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

COMMS_V4_ROOT = Path(__file__).resolve().parents[1]
DAEMON_ROOT = COMMS_V4_ROOT / "daemon"
sys.path.insert(0, str(DAEMON_ROOT))

from comms_v4_daemon.db import SCHEMA_PATH, _territory_seed_rows  # noqa: E402
from comms_v4_daemon.export import export_all  # noqa: E402

ALLOWED_AGENT_STATES = {"active", "idle", "blocked", "pending", "done", "unused"}
ALLOWED_TASK_STATES = {"todo", "in_progress", "blocked", "done", "needs_remediation", "superseded"}
ALLOWED_PRIORITIES = {"low", "normal", "high"}
ALLOWED_MESSAGE_STATUS = {"open", "answered", "resolved"}
ALLOWED_VERBOSITY = {"terse", "normal", "verbose"}
MESSAGE_RE = re.compile(
    r"(?ms)^---[ \t]*\n(?:[ \t]*\n)?##\s+(\S+)\s+(?:—|-)\s+(.+?)\n(.*?)(?=^---[ \t]*\n|\Z)"
)


@dataclass(frozen=True)
class AgentImport:
    id: str
    display_name: str
    role: str
    status: str
    current_task_raw: str | None
    current_task_id: str | None
    status_path: str
    note: str | None
    since_ms: int


def import_v3(
    v3_root: Path,
    db_path: Path,
    *,
    replace: bool = False,
    export_root: Path | None = None,
) -> dict[str, int]:
    v3_root = v3_root.resolve()
    db_path = db_path.resolve()
    if not v3_root.exists():
        raise FileNotFoundError(f"v3 root not found: {v3_root}")
    if db_path.exists():
        if not replace:
            raise FileExistsError(f"db exists; pass --replace to overwrite: {db_path}")
        db_path.unlink()
    db_path.parent.mkdir(parents=True, exist_ok=True)

    agents = _parse_agents(v3_root)
    messages = _parse_messages(v3_root)
    brief_tasks = _parse_brief_tasks(v3_root)
    all_agent_ids = sorted(
        set(agents)
        | {message["from_agent"] for message in messages}
        | {message["to_agent"] for message in messages if message["to_agent"]}
    )

    now = _now_ms()
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    try:
        connection.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        _insert_territories(connection)
        _insert_agents(connection, agents, all_agent_ids, now)
        _insert_tasks(connection, agents, brief_tasks, v3_root, _repo_root_for_v3(v3_root), now)
        _update_agent_current_tasks(connection, agents)
        _insert_status_events(connection, agents)
        _insert_messages(connection, messages)
        connection.commit()
        export_all(connection, export_root)
        counts = {
            table: connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("agents", "territories", "tasks", "task_dependencies", "messages")
        }
    finally:
        connection.close()
    return counts


def _parse_agents(v3_root: Path) -> dict[str, AgentImport]:
    repo_root = _repo_root_for_v3(v3_root)
    agents = {}
    for path in sorted((v3_root / "agents").glob("*/status.md")):
        agent_id = path.parent.name
        fields = _parse_status_fields(path.read_text(encoding="utf-8"))
        status = fields.get("status", "pending").strip().lower()
        if status not in ALLOWED_AGENT_STATES:
            status = "pending"
        current_task_raw = _none_if_empty(fields.get("current_task"))
        current_task_id = _current_task_id(agent_id, current_task_raw, status)
        agents[agent_id] = AgentImport(
            id=agent_id,
            display_name=agent_id.capitalize(),
            role=_role_for_agent(agent_id),
            status=status,
            current_task_raw=current_task_raw,
            current_task_id=current_task_id,
            status_path=_relative_to(path, repo_root),
            note=_none_if_empty(fields.get("notes")),
            since_ms=_parse_time_ms(fields.get("since")),
        )
    return agents


def _parse_status_fields(text: str) -> dict[str, str]:
    fields = {}
    for line in text.splitlines():
        if line.startswith("## "):
            break
        if ":" not in line or line.startswith("#"):
            continue
        key, value = line.split(":", 1)
        fields[key.strip().lower()] = value.strip()
    return fields


def _parse_messages(v3_root: Path) -> list[dict[str, Any]]:
    messages = []
    for path in sorted((v3_root / "channels").glob("*/from-*.md")):
        from_agent = path.stem.removeprefix("from-")
        to_agent = _channel_recipient(path.parent.name, from_agent)
        messages.extend(_messages_from_file(path, from_agent, to_agent))
    for path in sorted((v3_root / "broadcasts").glob("from-*.md")):
        from_agent = path.stem.removeprefix("from-")
        messages.extend(_messages_from_file(path, from_agent, None))
    return sorted(messages, key=lambda item: (item["created_at"], item["id"]))


def _messages_from_file(path: Path, from_agent: str, to_agent: str | None) -> list[dict[str, Any]]:
    text = path.read_text(encoding="utf-8")
    messages = []
    for index, match in enumerate(MESSAGE_RE.finditer(text)):
        stamp, subject, content = match.groups()
        metadata, body = _parse_message_content(content)
        created_at = _parse_time_ms(stamp)
        priority = metadata.get("priority", "normal").lower()
        status = metadata.get("status", "open").lower()
        verbosity = metadata.get("v", metadata.get("verbosity", "terse")).lower()
        messages.append(
            {
                "id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"{path}:{index}:{stamp}:{subject}")),
                "from_agent": from_agent,
                "to_agent": to_agent,
                "task_id": None,
                "re_message_id": None,
                "subject": " ".join(subject.split()),
                "body": body,
                "priority": priority if priority in ALLOWED_PRIORITIES else "normal",
                "status": status if status in ALLOWED_MESSAGE_STATUS else "open",
                "verbosity": verbosity if verbosity in ALLOWED_VERBOSITY else "terse",
                "created_at": created_at,
            }
        )
    return messages


def _parse_message_content(content: str) -> tuple[dict[str, str], str]:
    lines = content.splitlines()
    while lines and not lines[0].strip():
        lines.pop(0)
    metadata = {}
    body_start = len(lines)
    for index, line in enumerate(lines):
        if not line.strip():
            body_start = index + 1
            break
        if ":" not in line:
            body_start = index
            break
        key, value = line.split(":", 1)
        metadata[key.strip().lower()] = value.strip()
    body = "\n".join(lines[body_start:]).strip()
    return metadata, body


def _parse_brief_tasks(v3_root: Path) -> list[dict[str, Any]]:
    repo_root = _repo_root_for_v3(v3_root)
    docs_root = v3_root.parent / "docs" / "agent-briefs"
    if not docs_root.exists():
        return []

    tasks = []
    for path in sorted(docs_root.glob("*.md")):
        task_id = _slug(path.stem)
        title = _title_from_markdown(path)
        territory_id = _territory_for_brief(task_id, title)
        tasks.append(
            {
                "id": task_id,
                "title": title,
                "brief_path": _relative_to(path, repo_root),
                "state": "todo",
                "assigned_to": None,
                "territory_id": territory_id,
                "priority": _priority_for_brief(task_id, title),
                "evidence": {
                    "source": "v3 agent brief import",
                    "concern": _concern_for_territory(territory_id),
                    "tags": _tags_for_task(task_id, title),
                    "summary": _summary_from_markdown(path),
                    "headings": _headings_from_markdown(path),
                    "docs": _brief_connected_docs(path, repo_root),
                },
            }
        )
    return tasks


def _insert_territories(connection: sqlite3.Connection) -> None:
    connection.executemany(
        """
        INSERT INTO territories (
            id, display_name, domain, svg_path, centroid_x, centroid_y, state, notes
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        _territory_seed_rows(),
    )


def _insert_agents(
    connection: sqlite3.Connection,
    agents: dict[str, AgentImport],
    all_agent_ids: list[str],
    now: int,
) -> None:
    for agent_id in all_agent_ids:
        agent = agents.get(agent_id)
        connection.execute(
            """
            INSERT INTO agents (id, display_name, role, status, current_task, last_seen, created_at)
            VALUES (?, ?, ?, ?, NULL, ?, ?)
            """,
            (
                agent_id,
                agent.display_name if agent else agent_id.capitalize(),
                agent.role if agent else "implementer",
                agent.status if agent else "pending",
                agent.since_ms if agent else now,
                agent.since_ms if agent else now,
            ),
        )


def _insert_tasks(
    connection: sqlite3.Connection,
    agents: dict[str, AgentImport],
    brief_tasks: list[dict[str, Any]],
    v3_root: Path,
    repo_root: Path,
    now: int,
) -> None:
    for task in brief_tasks:
        _insert_task(connection, task, now)

    for agent in agents.values():
        if not agent.current_task_id or not agent.current_task_raw:
            continue
        state = _state_from_agent_status(agent.status)
        _insert_task(
            connection,
            {
                "id": agent.current_task_id,
                "title": agent.current_task_raw,
                "brief_path": None,
                "state": state,
                "assigned_to": agent.id,
                "territory_id": _territory_for_agent(agent.id),
                "priority": "normal",
                "evidence": {
                    "source": "v3 status current_task",
                    "concern": _concern_for_territory(_territory_for_agent(agent.id)),
                    "tags": ["current-state", agent.id],
                    "summary": agent.note,
                    "docs": _agent_connected_docs(agent, agents, v3_root, repo_root),
                },
            },
            now,
        )


def _insert_task(connection: sqlite3.Connection, task: dict[str, Any], now: int) -> None:
    state = task["state"] if task["state"] in ALLOWED_TASK_STATES else "todo"
    connection.execute(
        """
        INSERT OR IGNORE INTO tasks (
            id, title, brief_path, state, assigned_to, territory_id, priority,
            evidence, created_at, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            task["id"],
            task["title"],
            task["brief_path"],
            state,
            task["assigned_to"],
            task["territory_id"],
            task["priority"],
            json.dumps(task["evidence"]),
            now,
            now,
        ),
    )


def _update_agent_current_tasks(connection: sqlite3.Connection, agents: dict[str, AgentImport]) -> None:
    for agent in agents.values():
        if not agent.current_task_id:
            continue
        connection.execute(
            "UPDATE agents SET current_task = ? WHERE id = ?",
            (agent.current_task_id, agent.id),
        )


def _insert_status_events(connection: sqlite3.Connection, agents: dict[str, AgentImport]) -> None:
    for agent in agents.values():
        connection.execute(
            """
            INSERT INTO status_events (
                id, agent_id, from_state, to_state, task_id, note, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(uuid.uuid5(uuid.NAMESPACE_URL, f"v3-status:{agent.id}:{agent.since_ms}")),
                agent.id,
                "pending",
                agent.status,
                agent.current_task_id,
                agent.note,
                agent.since_ms,
            ),
        )


def _insert_messages(connection: sqlite3.Connection, messages: list[dict[str, Any]]) -> None:
    for message in messages:
        connection.execute(
            """
            INSERT OR IGNORE INTO messages (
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


def _channel_recipient(channel_name: str, from_agent: str) -> str | None:
    parts = channel_name.split("-and-")
    if len(parts) != 2:
        return None
    left, right = parts
    if from_agent == left:
        return right
    if from_agent == right:
        return left
    return None


def _current_task_id(agent_id: str, raw: str | None, status: str) -> str | None:
    if not raw or raw.lower() in {"(none)", "none", "idle", "_none_"}:
        return None
    if status in {"idle", "done", "unused"} and raw.lower().startswith("idle"):
        return None
    return f"v3-current-{_slug(agent_id)}"


def _state_from_agent_status(status: str) -> str:
    if status == "active":
        return "in_progress"
    if status == "blocked":
        return "blocked"
    if status == "done":
        return "done"
    return "todo"


def _role_for_agent(agent_id: str) -> str:
    return {
        "architect": "orchestrator",
        "delta": "research",
        "echo": "audit",
        "foxtrot": "builder",
    }.get(agent_id, "implementer")


def _territory_for_agent(agent_id: str) -> str | None:
    return {
        "alpha": "tuscany",
        "bravo": "liguria",
        "charlie": "lazio",
        "delta": "veneto",
        "echo": "emilia_romagna",
        "foxtrot": "puglia",
        "architect": "lazio",
    }.get(agent_id)


def _territory_for_brief(task_id: str, title: str) -> str | None:
    haystack = f"{task_id} {title}".lower()
    mappings = [
        (("foxtrot", "comms"), "puglia"),
        (("echo", "validation", "test", "progress", "verification"), "emilia_romagna"),
        (("a2", "cross-tile", "corridor-bake", "rebake", "parallelize", "rasterization", "overlap"), "sicily"),
        (("b7", "multi-tile", "corridor-selection"), "liguria"),
        (("exr", "pipeline", "optimization"), "calabria"),
        (("delta", "research", "license", "audit", "recon"), "veneto"),
        (("c1", "c2", "c3", "c4", "godot", "adapter", "collision", "main-game"), "tuscany"),
        (("b4", "b5", "cdlod", "selection", "lod"), "lombardy"),
        (("b6", "morph", "geometry"), "trentino"),
    ]
    for needles, territory_id in mappings:
        if any(needle in haystack for needle in needles):
            return territory_id
    return None


def _priority_for_brief(task_id: str, title: str) -> str:
    haystack = f"{task_id} {title}".lower()
    if any(term in haystack for term in ("demo", "c4", "collision", "visual", "morph")):
        return "high"
    return "normal"


def _concern_for_territory(territory_id: str | None) -> str | None:
    return {
        "abruzzo": "Performance budgets",
        "basilicata": "Future v0.2 work",
        "calabria": "Compression/encoding",
        "campania": "Rust core",
        "emilia_romagna": "Audit/compliance",
        "friuli": "Performance/benchmarking",
        "lazio": "API contract",
        "liguria": "Streaming I/O",
        "lombardy": "LOD selection",
        "marche": "Tests/validation",
        "molise": "Reserved",
        "piedmont": "CLI/tooling",
        "puglia": "Comms protocol",
        "sardinia": "Bake outputs/data artifacts",
        "sicily": "Pipeline/data wrangling",
        "trentino": "Geometry/math",
        "tuscany": "Godot adapter/rendering",
        "umbria": "Documentation",
        "valle_aosta": "Small-task reserve",
        "veneto": "Research",
    }.get(territory_id or "")


def _tags_for_task(task_id: str, title: str) -> list[str]:
    haystack = f"{task_id} {title}".lower()
    tags = []
    for tag, needles in {
        "pipeline": ("pipeline", "raster", "rebake", "exr", "a2"),
        "godot": ("godot", "adapter", "c1", "c2", "c3", "c4"),
        "terrain-core": ("cdlod", "lod", "morph", "b4", "b5", "b6", "b7"),
        "validation": ("echo", "validation", "test", "progress", "verification"),
        "research": ("delta", "research", "audit", "license", "recon"),
        "comms": ("foxtrot", "comms"),
    }.items():
        if any(needle in haystack for needle in needles):
            tags.append(tag)
    return tags or ["uncategorized"]


def _brief_connected_docs(path: Path, repo_root: Path) -> list[dict[str, str]]:
    return [
        {
            "kind": "brief",
            "label": _title_from_markdown(path),
            "path": _relative_to(path, repo_root),
        }
    ]


def _agent_connected_docs(
    agent: AgentImport,
    agents: dict[str, AgentImport],
    v3_root: Path,
    repo_root: Path,
) -> list[dict[str, str]]:
    docs = [
        {
            "kind": "agent-status",
            "label": f"{agent.display_name} status",
            "path": agent.status_path,
        }
    ]
    if agent.id == "architect":
        broadcast = v3_root / "broadcasts" / "from-architect.md"
        if broadcast.exists():
            docs.append(
                {
                    "kind": "broadcasts",
                    "label": "Architect broadcasts",
                    "path": _relative_to(broadcast, repo_root),
                }
            )
        return docs

    channel_name = f"architect-and-{agent.id}"
    channel_root = v3_root / "channels" / channel_name
    for from_agent in ("architect", agent.id):
        channel_path = channel_root / f"from-{from_agent}.md"
        if channel_path.exists():
            label_agent = agents.get(from_agent)
            docs.append(
                {
                    "kind": "channel",
                    "label": f"{label_agent.display_name if label_agent else from_agent.capitalize()} channel",
                    "path": _relative_to(channel_path, repo_root),
                }
            )
    return docs


def _summary_from_markdown(path: Path) -> str | None:
    lines = []
    in_fence = False
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if line.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence or not line or line.startswith("#") or line.startswith("---"):
            continue
        lines.append(line)
        if len(" ".join(lines)) >= 420:
            break
    summary = " ".join(lines)
    return summary[:520] if summary else None


def _headings_from_markdown(path: Path) -> list[str]:
    headings = []
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if line.startswith("#"):
            heading = line.lstrip("#").strip()
            if heading:
                headings.append(heading)
        if len(headings) >= 8:
            break
    return headings


def _parse_time_ms(raw: str | None) -> int:
    if not raw:
        return _now_ms()
    value = raw.strip()
    if not value:
        return _now_ms()
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            dt = datetime.fromisoformat(value).replace(tzinfo=UTC)
        else:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return int(dt.timestamp() * 1000)
    except ValueError:
        return _now_ms()


def _now_ms() -> int:
    return int(datetime.now(UTC).timestamp() * 1000)


def _none_if_empty(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def _slug(value: str) -> str:
    slug = re.sub(r"[^a-z0-9._-]+", "-", value.lower()).strip("-")
    return slug or "item"


def _title_from_markdown(path: Path) -> str:
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("# "):
            return line.removeprefix("# ").strip()
    return path.stem.replace("-", " ")


def _repo_root_for_v3(v3_root: Path) -> Path:
    if v3_root.name == "comms" and v3_root.parent.name == "quadtree-terrain":
        return v3_root.parent.parent
    return v3_root.parent


def _relative_to(path: Path, root: Path) -> str:
    try:
        return str(path.relative_to(root))
    except ValueError:
        return str(path)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--v3-root", type=Path, default=COMMS_V4_ROOT.parent / "comms")
    parser.add_argument("--db", type=Path, default=COMMS_V4_ROOT / "state" / "state.db")
    parser.add_argument("--export-root", type=Path, default=COMMS_V4_ROOT / "exported")
    parser.add_argument("--replace", action="store_true")
    args = parser.parse_args()

    counts = import_v3(
        args.v3_root,
        args.db,
        replace=args.replace,
        export_root=args.export_root,
    )
    print(json.dumps(counts, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
