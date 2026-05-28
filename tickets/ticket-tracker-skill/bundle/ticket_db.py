#!/usr/bin/env python3
"""
ticket_db.py - in-repo SQLite ticket tracker.

Single-file stdlib tool. The markdown files at tickets/T-*.md
are the canonical human-readable text source; this DB is the query +
enforcement layer. Round-trip: import populates DB from frontmatter; every
mutating CLI command (create/transition/note) re-exports the affected ticket
back to markdown so the diff is git-friendly.

See T-FEAT-005 for the full spec.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import glob as _glob
import json
import os
import re
import sqlite3
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

# ---------------------------------------------------------------------------
# Paths + constants
# ---------------------------------------------------------------------------

TICKETS_DIR = Path(__file__).resolve().parent
DEFAULT_DB_PATH = TICKETS_DIR / ".tickets.db"
TICKET_GLOB = str(TICKETS_DIR / "T-*.md")
# The agent roster round-trips here so the DB stays rebuildable from committed
# files (agents have no per-record markdown the way tickets do).
AGENTS_JSON = TICKETS_DIR / "agents.json"

# Lifecycle states. Order in this tuple is roughly the natural progression.
STATUSES = (
    "open",
    "claimed",
    "in-progress",
    "review",
    "blocked",
    "done",
    "refuted",
    "wontfix",
)

COMMENT_TYPES = ("note", "retro", "diagnostic", "evidence", "process", "update")

# Conventional agent role archetypes. NOT enforced — `role` is a free-form
# string — but documented so a team converges on shared vocabulary. Projects
# can still use custom roles; unknown values are accepted.
BUILTIN_ARCHETYPES: Tuple[Dict[str, Any], ...] = (
    {
        "id": "orchestrator",
        "label": "Orchestrator",
        "summary": "Routes work, owns priority, queue placement, dispatch, and system cadence.",
        "default_queues": ["orchestrator-route"],
        "aliases": ["lead", "dispatcher"],
    },
    {
        "id": "architect",
        "label": "Architect",
        "summary": "Turns goals into specs, integration boundaries, acceptance criteria, and review gates.",
        "default_queues": ["architecture", "design"],
        "aliases": ["spec", "systems"],
    },
    {
        "id": "implementation",
        "label": "Implementation",
        "summary": "Ships code against tickets and specs, with tests and closeout evidence.",
        "default_queues": ["implementation", "build"],
        "aliases": ["implementer", "developer", "dev"],
    },
    {
        "id": "research",
        "label": "Research",
        "summary": "Investigates unknowns, validates assumptions, gathers references, and reports options.",
        "default_queues": ["research", "audit-pool"],
        "aliases": ["analysis"],
    },
    {
        "id": "qa",
        "label": "QA",
        "summary": "Validates acceptance criteria, regressions, smoke checks, and human-test queues.",
        "default_queues": ["qa", "review", "validation"],
        "aliases": ["test", "validation"],
    },
    {
        "id": "audit",
        "label": "Audit",
        "summary": "Reviews behavior, risks, invariants, code surfaces, and evidence quality.",
        "default_queues": ["audit", "review"],
        "aliases": ["reviewer"],
    },
    {
        "id": "data",
        "label": "Data",
        "summary": "Owns data pipelines, imports, exports, migrations, and source-data integrity.",
        "default_queues": ["data", "pipeline"],
        "aliases": ["etl"],
    },
    {
        "id": "tooling",
        "label": "Tooling",
        "summary": "Maintains developer tooling, scripts, packaging, CI, and local automation.",
        "default_queues": ["tooling", "infra"],
        "aliases": ["infra", "devtools"],
    },
    {
        "id": "builder",
        "label": "Builder",
        "summary": "Assembles demos, prototypes, integration surfaces, and visible end-to-end slices.",
        "default_queues": ["builder", "demo"],
        "aliases": ["prototype"],
    },
)
KNOWN_ROLES = tuple(
    sorted(
        {
            role
            for archetype in BUILTIN_ARCHETYPES
            for role in [archetype["id"], *archetype.get("aliases", [])]
        }
    )
)

# Frontmatter keys that map to top-level columns on the tickets table.
SCALAR_FIELDS = (
    "id",
    "type",
    "priority",
    "status",
    "assignee",
    "queue",
    "title",
    "created_by",
    "created_at",
    "updated_at",
    "closeout_ref",
)
# Multi-line scalar (block) fields → tickets columns.
BLOCK_FIELDS = {"acceptance": "acceptance_md"}
# Sequence fields → relation tables.
LIST_FIELDS = ("blocks", "blocked_by", "code_surface", "labels", "commits")
# Single-scalar that may be null sentinel ("null" / "None" / empty).
SCALAR_NULLABLE = {"parent": "parent_id"}

NULL_SENTINELS = {"", "null", "None", "~"}

# ANSI color codes used only when stdout is a tty.
_TTY = sys.stdout.isatty()


def _c(code: str, s: str) -> str:
    if not _TTY:
        return s
    return f"\033[{code}m{s}\033[0m"


def red(s: str) -> str: return _c("31", s)
def green(s: str) -> str: return _c("32", s)
def yellow(s: str) -> str: return _c("33", s)
def blue(s: str) -> str: return _c("34", s)
def magenta(s: str) -> str: return _c("35", s)
def cyan(s: str) -> str: return _c("36", s)
def bold(s: str) -> str: return _c("1", s)
def dim(s: str) -> str: return _c("2", s)


def _now_iso() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _die(msg: str, code: int = 2) -> "None":
    print(msg, file=sys.stderr)
    sys.exit(code)


# ---------------------------------------------------------------------------
# Minimal YAML frontmatter parser
#
# We only support the patterns the existing tickets use:
#   scalar:           key: value           ("null" / "[]" handled as None / [])
#   inline list:      key: [a, b, c]
#   block list:       key:
#                       - item1
#                       - item2
#   multiline scalar: key: |
#                       line 1
#                       line 2
# Quoting on the value side is stripped (single + double quotes).
# Comments after `#` are stripped on scalar lines (but not inside block
# literals; matches YAML well enough for our corpus).
# ---------------------------------------------------------------------------

_FRONTMATTER_RE = re.compile(r"^---\n(.*?)\n---\n?(.*)$", re.DOTALL)
_SCALAR_LINE_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*:\s*(.*?)\s*$")
_BLOCK_KEY_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*:\s*$")
_PIPE_KEY_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*:\s*\|\s*$")
_LIST_ITEM_RE = re.compile(r"^\s*-\s+(.*?)\s*$")
_INLINE_LIST_RE = re.compile(r"^\[\s*(.*?)\s*\]$")


def _strip_quotes(s: str) -> str:
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ("'", '"'):
        return s[1:-1]
    return s


def _strip_inline_comment(s: str) -> str:
    """Remove `# comment` tail unless inside quotes. YAML requires `#` to be
    preceded by whitespace (or start of line) to count as a comment; `foo#bar`
    is a single token. We honor that so URL fragments / hash refs survive."""
    in_quote = None
    out: List[str] = []
    prev = " "  # treat start-of-line as if preceded by whitespace
    for ch in s:
        if in_quote is None:
            if ch in ('"', "'"):
                in_quote = ch
                out.append(ch)
            elif ch == "#" and prev.isspace():
                break
            else:
                out.append(ch)
        else:
            out.append(ch)
            if ch == in_quote:
                in_quote = None
        prev = ch
    return "".join(out).rstrip()


def _parse_inline_list(raw: str) -> List[str]:
    m = _INLINE_LIST_RE.match(raw)
    if not m:
        return []
    inner = m.group(1).strip()
    if not inner:
        return []
    # Split on commas — items don't contain commas in our corpus.
    return [_strip_quotes(p.strip()) for p in inner.split(",") if p.strip()]


def parse_frontmatter(text: str) -> Tuple[Dict[str, Any], str]:
    """Return (frontmatter_dict, body_md). Raises ValueError on missing
    frontmatter."""
    m = _FRONTMATTER_RE.match(text)
    if not m:
        raise ValueError("missing or malformed frontmatter (expected '---\\n...\\n---\\n')")
    block, body = m.group(1), m.group(2)

    fields: Dict[str, Any] = {}
    lines = block.split("\n")
    i = 0
    while i < len(lines):
        line = lines[i]
        if not line.strip() or line.lstrip().startswith("#"):
            i += 1
            continue

        # multiline block scalar (|)
        pm = _PIPE_KEY_RE.match(line)
        if pm:
            key = pm.group(1)
            i += 1
            collected: List[str] = []
            # Detect indent of first non-empty content line.
            indent: Optional[int] = None
            while i < len(lines):
                cur = lines[i]
                if cur.strip() == "":
                    collected.append("")
                    i += 1
                    continue
                cur_indent = len(cur) - len(cur.lstrip(" "))
                if indent is None:
                    indent = cur_indent
                if cur_indent < indent and cur.lstrip(" "):
                    break
                collected.append(cur[indent:] if cur.startswith(" " * indent) else cur)
                i += 1
            # Trim trailing empties.
            while collected and collected[-1] == "":
                collected.pop()
            fields[key] = "\n".join(collected)
            continue

        # block list (key:\n  - a\n  - b)
        bm = _BLOCK_KEY_RE.match(line)
        if bm:
            key = bm.group(1)
            i += 1
            items: List[str] = []
            while i < len(lines):
                cur = lines[i]
                if not cur.strip():
                    i += 1
                    continue
                lim = _LIST_ITEM_RE.match(cur)
                if not lim:
                    break
                raw_item = _strip_inline_comment(lim.group(1)).strip()
                items.append(_strip_quotes(raw_item))
                i += 1
            fields[key] = items
            continue

        # scalar / inline list
        sm = _SCALAR_LINE_RE.match(line)
        if sm:
            key = sm.group(1)
            raw_val = _strip_inline_comment(sm.group(2)).strip()
            if raw_val.startswith("[") and raw_val.endswith("]"):
                fields[key] = _parse_inline_list(raw_val)
            elif raw_val == "":
                # bare key with empty scalar — treat as None for nullable
                # fields, empty string otherwise. We can't disambiguate here;
                # default to empty string and let load_ticket normalize.
                fields[key] = ""
            elif raw_val in NULL_SENTINELS:
                fields[key] = None
            else:
                fields[key] = _strip_quotes(raw_val)
            i += 1
            continue

        # Unrecognized line — skip but warn for visibility (silent in tests).
        i += 1

    return fields, body.lstrip("\n")


# ---------------------------------------------------------------------------
# YAML frontmatter emitter (for export)
# ---------------------------------------------------------------------------


# Recognizable as ISO-8601 timestamps: "YYYY-MM-DDTHH:MM:SSZ". We leave these
# unquoted in the emitted YAML to keep diffs minimal even though they contain
# `:` chars (our reparser handles them fine; standard YAML does too).
_ISO_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(Z|[+-]\d{2}:?\d{2})?$")


def _emit_scalar(key: str, value: Any) -> str:
    if value is None:
        return f"{key}: null"
    sval = str(value)
    if sval == "":
        return f"{key}: \"\""
    # Ticket-id references (start with `T-`) and ISO timestamps stay unquoted.
    if sval.startswith("T-") or _ISO_TS_RE.match(sval):
        return f"{key}: {sval}"
    # Quote if the value contains chars that would confuse a YAML parser (or
    # our reparser): newlines, leading `#`, or `: ` (key-value-ish).
    needs_quote = ("\n" in sval) or (": " in sval) or sval.startswith("#")
    # Also quote if the value contains a `#` after a space (inline comment-ish).
    if not needs_quote and " #" in sval:
        needs_quote = True
    if needs_quote:
        escaped = sval.replace('"', '\\"')
        return f'{key}: "{escaped}"'
    return f"{key}: {sval}"


def _emit_inline_list(key: str, items: Sequence[str]) -> str:
    if not items:
        return f"{key}: []"
    return f"{key}: [{', '.join(items)}]"


def _emit_block_list(key: str, items: Sequence[str]) -> str:
    if not items:
        return f"{key}: []"
    lines = [f"{key}:"]
    for it in items:
        lines.append(f"  - {it}")
    return "\n".join(lines)


def _emit_pipe(key: str, text: str) -> str:
    if not text:
        return f"{key}: \"\""
    indented = "\n".join("  " + ln if ln else "" for ln in text.split("\n"))
    return f"{key}: |\n{indented}"


def render_frontmatter(t: Dict[str, Any]) -> str:
    """Render a ticket dict back to YAML frontmatter in the same order
    contributors have been using. Multi-line scalars use `|` block."""
    parts: List[str] = []
    parts.append(_emit_scalar("id", t["id"]))
    parts.append(_emit_scalar("type", t["type"]))
    parts.append(_emit_scalar("priority", t["priority"]))
    parts.append(_emit_scalar("status", t["status"]))
    parts.append(_emit_scalar("assignee", t.get("assignee") or "unassigned"))
    parts.append(_emit_scalar("queue", t["queue"]))
    parts.append(_emit_scalar("parent", t.get("parent_id")))
    parts.append(_emit_inline_list("blocks", t.get("blocks", [])))
    parts.append(_emit_inline_list("blocked_by", t.get("blocked_by", [])))
    code_surface = t.get("code_surface", [])
    if code_surface:
        parts.append(_emit_block_list("code_surface", code_surface))
    else:
        parts.append(_emit_inline_list("code_surface", []))
    parts.append(_emit_scalar("created_by", t["created_by"]))
    parts.append(_emit_scalar("created_at", t["created_at"]))
    if t.get("updated_at"):
        parts.append(_emit_scalar("updated_at", t["updated_at"]))
    parts.append(_emit_inline_list("labels", t.get("labels", [])))
    parts.append(_emit_scalar("title", t["title"]))
    if t.get("acceptance_md"):
        parts.append(_emit_pipe("acceptance", t["acceptance_md"]))
    commits = t.get("commits", [])
    if commits:
        parts.append(_emit_block_list("commits", commits))
    else:
        parts.append(_emit_inline_list("commits", []))
    parts.append(_emit_scalar("closeout_ref", t.get("closeout_ref") or ""))
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# DB layer
# ---------------------------------------------------------------------------

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS tickets (
    id TEXT PRIMARY KEY,
    type TEXT NOT NULL,
    priority TEXT NOT NULL,
    status TEXT NOT NULL,
    assignee TEXT,
    queue TEXT NOT NULL,
    parent_id TEXT,
    title TEXT NOT NULL,
    body_md TEXT NOT NULL,
    acceptance_md TEXT,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    closeout_ref TEXT
);

CREATE TABLE IF NOT EXISTS ticket_deps (
    ticket_id TEXT NOT NULL,
    blocked_by_ticket_id TEXT NOT NULL,
    PRIMARY KEY (ticket_id, blocked_by_ticket_id)
);

CREATE TABLE IF NOT EXISTS ticket_code_surfaces (
    ticket_id TEXT NOT NULL,
    path_glob TEXT NOT NULL,
    PRIMARY KEY (ticket_id, path_glob)
);

CREATE TABLE IF NOT EXISTS ticket_status_transitions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_id TEXT NOT NULL,
    from_status TEXT,
    to_status TEXT NOT NULL,
    agent TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    reason TEXT
);

CREATE TABLE IF NOT EXISTS ticket_commits (
    ticket_id TEXT NOT NULL,
    sha TEXT NOT NULL,
    full_sha TEXT,
    subject TEXT,
    author TEXT,
    committed_at TEXT,
    linked_at TEXT,
    PRIMARY KEY (ticket_id, sha)
);

CREATE TABLE IF NOT EXISTS ticket_labels (
    ticket_id TEXT NOT NULL,
    label TEXT NOT NULL,
    PRIMARY KEY (ticket_id, label)
);

CREATE TABLE IF NOT EXISTS ticket_comments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_id TEXT NOT NULL,
    type TEXT NOT NULL,
    author TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    body_md TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS agents (
    name TEXT PRIMARY KEY,
    role TEXT NOT NULL,
    specialization TEXT,
    label TEXT,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    notes TEXT
);

CREATE TABLE IF NOT EXISTS agent_queues (
    agent_name TEXT NOT NULL,
    queue TEXT NOT NULL,
    PRIMARY KEY (agent_name, queue)
);

CREATE INDEX IF NOT EXISTS idx_tickets_queue   ON tickets(queue);
CREATE INDEX IF NOT EXISTS idx_tickets_status  ON tickets(status);
CREATE INDEX IF NOT EXISTS idx_tickets_type    ON tickets(type);
CREATE INDEX IF NOT EXISTS idx_deps_ticket     ON ticket_deps(ticket_id);
CREATE INDEX IF NOT EXISTS idx_deps_blocker    ON ticket_deps(blocked_by_ticket_id);
CREATE INDEX IF NOT EXISTS idx_surfaces_ticket ON ticket_code_surfaces(ticket_id);
CREATE INDEX IF NOT EXISTS idx_surfaces_path   ON ticket_code_surfaces(path_glob);
CREATE INDEX IF NOT EXISTS idx_comments_ticket ON ticket_comments(ticket_id);
CREATE INDEX IF NOT EXISTS idx_transitions_ticket ON ticket_status_transitions(ticket_id);
CREATE INDEX IF NOT EXISTS idx_agent_queues_agent ON agent_queues(agent_name);
"""


def open_db(path: Path = DEFAULT_DB_PATH) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA_SQL)
    _migrate_schema(conn)
    conn.commit()


# Columns added after a table's original definition. SQLite has no
# `ADD COLUMN IF NOT EXISTS`, so each is checked against PRAGMA table_info.
# Additive + non-destructive: an existing DB keeps its rows.
_SCHEMA_ADDITIONS: Dict[str, List[Tuple[str, str]]] = {
    "ticket_commits": [
        ("full_sha", "full_sha TEXT"),
        ("subject", "subject TEXT"),
        ("author", "author TEXT"),
        ("committed_at", "committed_at TEXT"),
        ("linked_at", "linked_at TEXT"),
    ],
}


def _migrate_schema(conn: sqlite3.Connection) -> None:
    for table, columns in _SCHEMA_ADDITIONS.items():
        existing = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        for name, ddl in columns:
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {ddl}")


# ---------------------------------------------------------------------------
# Git integration
# ---------------------------------------------------------------------------

_GIT_ROOT_CACHE: Dict[str, Optional[Path]] = {}


def _git(cmd_args: List[str], cwd: Path) -> Optional[str]:
    """Run a git command; return stdout on success, None on any failure
    (git absent, not a repo, non-zero exit, timeout)."""
    try:
        proc = subprocess.run(
            ["git", *cmd_args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout


def git_repo_root(start: Path = TICKETS_DIR) -> Optional[Path]:
    """Resolve the git work-tree root containing `start`. Cached. Returns None
    when `start` is not inside a git repo or git is unavailable."""
    key = str(start)
    if key not in _GIT_ROOT_CACHE:
        out = _git(["rev-parse", "--show-toplevel"], start)
        _GIT_ROOT_CACHE[key] = Path(out.strip()) if out and out.strip() else None
    return _GIT_ROOT_CACHE[key]


def git_commit_meta(sha: str, repo_root: Optional[Path]) -> Dict[str, Optional[str]]:
    """Resolve one commit's metadata. All values are None when git is
    unavailable or the sha does not resolve in `repo_root`."""
    blank: Dict[str, Optional[str]] = {
        "full_sha": None, "subject": None, "author": None, "committed_at": None,
    }
    if not repo_root or not sha:
        return blank
    out = _git(
        ["show", "-s", "--no-color", "--format=%H%x1f%s%x1f%an%x1f%cI", sha],
        repo_root,
    )
    if not out:
        return blank
    parts = out.strip().split("\x1f")
    if len(parts) != 4:
        return blank
    return {
        "full_sha": parts[0] or None,
        "subject": parts[1] or None,
        "author": parts[2] or None,
        "committed_at": parts[3] or None,
    }


def store_commit(
    conn: sqlite3.Connection, tid: str, sha: str, repo_root: Optional[Path]
) -> Dict[str, Optional[str]]:
    """Insert/refresh one ticket↔commit link, enriching from git when possible.
    `sha` is stored verbatim (as the caller typed it); the resolved 40-char
    `full_sha` is cached alongside for range matching. Returns the metadata."""
    meta = git_commit_meta(sha, repo_root)
    conn.execute(
        """
        INSERT INTO ticket_commits
            (ticket_id, sha, full_sha, subject, author, committed_at, linked_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(ticket_id, sha) DO UPDATE SET
            full_sha=excluded.full_sha,
            subject=excluded.subject,
            author=excluded.author,
            committed_at=excluded.committed_at
        """,
        (tid, sha, meta["full_sha"], meta["subject"], meta["author"],
         meta["committed_at"], _now_iso()),
    )
    return meta


def link_commits(
    conn: sqlite3.Connection, tid: str, shas: Iterable[str]
) -> List[Tuple[str, Dict[str, Optional[str]]]]:
    """Link commit shas to a ticket. Returns [(sha, meta), ...]. Commits."""
    repo_root = git_repo_root()
    linked: List[Tuple[str, Dict[str, Optional[str]]]] = []
    for raw in shas:
        sha = raw.strip()
        if not sha:
            continue
        meta = store_commit(conn, tid, sha, repo_root)
        linked.append((sha, meta))
    conn.commit()
    return linked


def fetch_commit_rows(conn: sqlite3.Connection, tid: str) -> List[Dict[str, Any]]:
    """Full ticket_commits rows for a ticket, in link order."""
    return [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM ticket_commits WHERE ticket_id=? ORDER BY rowid", (tid,)
        ).fetchall()
    ]


# ---------------------------------------------------------------------------
# Agent roster
# ---------------------------------------------------------------------------


def _split_csv(value: Optional[str]) -> List[str]:
    """Parse a comma-separated CLI argument into a clean list."""
    if not value:
        return []
    return [s.strip() for s in value.split(",") if s.strip()]


def upsert_agent(
    conn: sqlite3.Connection,
    *,
    name: str,
    role: str,
    specialization: Optional[str],
    label: Optional[str],
    active: bool,
    queues: Optional[Iterable[str]],
    notes: Optional[str],
) -> None:
    """Insert or update one agent. `queues=None` leaves the queue set
    untouched; a list (even empty) replaces it. Commits."""
    now = _now_iso()
    existing = conn.execute(
        "SELECT created_at FROM agents WHERE name=?", (name,)
    ).fetchone()
    created_at = existing[0] if existing else now
    conn.execute(
        """
        INSERT INTO agents
            (name, role, specialization, label, active, created_at, updated_at, notes)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(name) DO UPDATE SET
            role=excluded.role,
            specialization=excluded.specialization,
            label=excluded.label,
            active=excluded.active,
            updated_at=excluded.updated_at,
            notes=excluded.notes
        """,
        (name, role, specialization, label, 1 if active else 0,
         created_at, now, notes),
    )
    if queues is not None:
        conn.execute("DELETE FROM agent_queues WHERE agent_name=?", (name,))
        for q in queues:
            conn.execute(
                "INSERT OR IGNORE INTO agent_queues (agent_name, queue) VALUES (?, ?)",
                (name, q),
            )
    conn.commit()


def fetch_agent(conn: sqlite3.Connection, name: str) -> Optional[Dict[str, Any]]:
    row = conn.execute("SELECT * FROM agents WHERE name=?", (name,)).fetchone()
    if not row:
        return None
    agent = dict(row)
    agent["queues"] = [
        r[0]
        for r in conn.execute(
            "SELECT queue FROM agent_queues WHERE agent_name=? ORDER BY rowid",
            (name,),
        ).fetchall()
    ]
    return agent


def fetch_all_agents(
    conn: sqlite3.Connection, *, active_only: bool = False
) -> List[Dict[str, Any]]:
    sql = "SELECT name FROM agents"
    if active_only:
        sql += " WHERE active=1"
    sql += " ORDER BY rowid"
    return [fetch_agent(conn, r[0]) for r in conn.execute(sql).fetchall()]


def export_agents(conn: sqlite3.Connection, path: Path = AGENTS_JSON) -> Path:
    """Round-trip the whole roster to a git-friendly JSON file so the DB stays
    rebuildable from committed source."""
    agents = fetch_all_agents(conn)
    for a in agents:
        a.pop("created_at", None)  # churn-free diffs; re-stamped on import
    path.write_text(
        json.dumps(agents, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return path


def import_agents(conn: sqlite3.Connection, path: Path = AGENTS_JSON) -> int:
    """Load agents from the JSON roster file. Returns the count imported."""
    if not path.exists():
        return 0
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return 0
    count = 0
    for a in data:
        name = a.get("name")
        if not name:
            continue
        upsert_agent(
            conn,
            name=name,
            role=a.get("role") or "implementation",
            specialization=a.get("specialization"),
            label=a.get("label"),
            active=bool(a.get("active", 1)),
            queues=a.get("queues") or [],
            notes=a.get("notes"),
        )
        count += 1
    return count


# ---------------------------------------------------------------------------
# Ticket load + persist
# ---------------------------------------------------------------------------


def load_ticket_file(path: Path) -> Dict[str, Any]:
    raw = path.read_text(encoding="utf-8")
    fm, body = parse_frontmatter(raw)
    t: Dict[str, Any] = {
        "id": fm.get("id") or path.stem,
        "type": fm.get("type") or "bug",
        "priority": fm.get("priority") or "P2",
        "status": fm.get("status") or "open",
        "assignee": fm.get("assignee") if fm.get("assignee") not in NULL_SENTINELS else None,
        "queue": fm.get("queue") or "orchestrator-route",
        "parent_id": (fm.get("parent") if fm.get("parent") not in NULL_SENTINELS else None),
        "title": fm.get("title") or "(no title)",
        "body_md": body,
        "acceptance_md": fm.get("acceptance") or "",
        "created_by": fm.get("created_by") or "unknown",
        "created_at": fm.get("created_at") or _now_iso(),
        "updated_at": fm.get("updated_at") or fm.get("created_at") or _now_iso(),
        "closeout_ref": fm.get("closeout_ref") or "",
        "blocks": _as_list(fm.get("blocks")),
        "blocked_by": _as_list(fm.get("blocked_by")),
        "code_surface": _as_list(fm.get("code_surface")),
        "labels": _as_list(fm.get("labels")),
        "commits": _as_list(fm.get("commits")),
    }
    # Normalize id by stripping any trailing whitespace.
    t["id"] = t["id"].strip() if isinstance(t["id"], str) else t["id"]
    return t


def _as_list(v: Any) -> List[str]:
    if v is None:
        return []
    if isinstance(v, list):
        return [str(x).strip() for x in v if str(x).strip()]
    return [str(v).strip()] if str(v).strip() else []


def _body_text_or_file(value: str) -> str:
    """Read body text from an existing file path, otherwise use inline text."""
    body_path = Path(value)
    try:
        if body_path.exists() and body_path.is_file():
            return body_path.read_text(encoding="utf-8")
    except OSError:
        # Long inline bodies can exceed filename limits; they are not paths.
        pass
    return value


def upsert_ticket(conn: sqlite3.Connection, t: Dict[str, Any]) -> None:
    """Insert or replace ticket + all relation rows. Does NOT touch
    comments (those are append-only)."""
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO tickets (id, type, priority, status, assignee, queue,
            parent_id, title, body_md, acceptance_md, created_by, created_at,
            updated_at, closeout_ref)
        VALUES (:id, :type, :priority, :status, :assignee, :queue,
            :parent_id, :title, :body_md, :acceptance_md, :created_by,
            :created_at, :updated_at, :closeout_ref)
        ON CONFLICT(id) DO UPDATE SET
            type=excluded.type,
            priority=excluded.priority,
            status=excluded.status,
            assignee=excluded.assignee,
            queue=excluded.queue,
            parent_id=excluded.parent_id,
            title=excluded.title,
            body_md=excluded.body_md,
            acceptance_md=excluded.acceptance_md,
            created_by=excluded.created_by,
            created_at=excluded.created_at,
            updated_at=excluded.updated_at,
            closeout_ref=excluded.closeout_ref
        """,
        t,
    )
    # Replace relation rows.
    cur.execute("DELETE FROM ticket_deps WHERE ticket_id=?", (t["id"],))
    for dep in t.get("blocked_by", []):
        cur.execute(
            "INSERT OR IGNORE INTO ticket_deps (ticket_id, blocked_by_ticket_id) VALUES (?, ?)",
            (t["id"], dep),
        )
    cur.execute("DELETE FROM ticket_code_surfaces WHERE ticket_id=?", (t["id"],))
    for s in t.get("code_surface", []):
        cur.execute(
            "INSERT OR IGNORE INTO ticket_code_surfaces (ticket_id, path_glob) VALUES (?, ?)",
            (t["id"], s),
        )
    cur.execute("DELETE FROM ticket_labels WHERE ticket_id=?", (t["id"],))
    for lab in t.get("labels", []):
        cur.execute(
            "INSERT OR IGNORE INTO ticket_labels (ticket_id, label) VALUES (?, ?)",
            (t["id"], lab),
        )
    cur.execute("DELETE FROM ticket_commits WHERE ticket_id=?", (t["id"],))
    _repo_root = git_repo_root()
    for sha in t.get("commits", []):
        store_commit(conn, t["id"], sha, _repo_root)
    conn.commit()


def fetch_ticket(conn: sqlite3.Connection, tid: str) -> Optional[Dict[str, Any]]:
    cur = conn.cursor()
    row = cur.execute("SELECT * FROM tickets WHERE id=?", (tid,)).fetchone()
    if not row:
        return None
    t = dict(row)
    t["blocked_by"] = [
        r[0]
        for r in cur.execute(
            "SELECT blocked_by_ticket_id FROM ticket_deps WHERE ticket_id=? ORDER BY rowid",
            (tid,),
        ).fetchall()
    ]
    t["blocks"] = [
        r[0]
        for r in cur.execute(
            "SELECT ticket_id FROM ticket_deps WHERE blocked_by_ticket_id=? ORDER BY rowid",
            (tid,),
        ).fetchall()
    ]
    t["code_surface"] = [
        r[0]
        for r in cur.execute(
            "SELECT path_glob FROM ticket_code_surfaces WHERE ticket_id=? ORDER BY rowid",
            (tid,),
        ).fetchall()
    ]
    t["labels"] = [
        r[0]
        for r in cur.execute(
            "SELECT label FROM ticket_labels WHERE ticket_id=? ORDER BY rowid",
            (tid,),
        ).fetchall()
    ]
    t["commits"] = [
        r[0]
        for r in cur.execute(
            "SELECT sha FROM ticket_commits WHERE ticket_id=? ORDER BY rowid",
            (tid,),
        ).fetchall()
    ]
    return t


def fetch_all_tickets(conn: sqlite3.Connection) -> List[Dict[str, Any]]:
    cur = conn.cursor()
    rows = cur.execute("SELECT id FROM tickets ORDER BY id").fetchall()
    return [fetch_ticket(conn, r["id"]) for r in rows if fetch_ticket(conn, r["id"])]


# ---------------------------------------------------------------------------
# Export (DB → markdown)
# ---------------------------------------------------------------------------


def export_ticket(conn: sqlite3.Connection, tid: str, out_dir: Path = TICKETS_DIR) -> Path:
    t = fetch_ticket(conn, tid)
    if not t:
        raise KeyError(f"ticket {tid!r} not found")
    fm = render_frontmatter(t)
    body = t.get("body_md", "")
    out_path = out_dir / f"{tid}.md"
    text = f"---\n{fm}\n---\n\n{body}".rstrip() + "\n"
    out_path.write_text(text, encoding="utf-8")
    return out_path


def export_all(conn: sqlite3.Connection, out_dir: Path = TICKETS_DIR) -> List[Path]:
    written: List[Path] = []
    for t in fetch_all_tickets(conn):
        written.append(export_ticket(conn, t["id"], out_dir))
    return written


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


def cmd_init(args: argparse.Namespace) -> int:
    db_path = Path(args.db)
    if db_path.exists() and not args.force:
        print(yellow(f"db already exists at {db_path}; pass --force to drop and re-init"))
        # Open + ensure schema present (idempotent).
        with open_db(db_path) as conn:
            init_schema(conn)
        return 0
    if db_path.exists() and args.force:
        db_path.unlink()
    with open_db(db_path) as conn:
        init_schema(conn)
    print(green(f"initialized schema at {db_path}"))
    return 0


def cmd_import(args: argparse.Namespace) -> int:
    pattern = args.glob or TICKET_GLOB
    paths = sorted(Path(p) for p in _glob.glob(pattern))
    if not paths:
        _die(f"no files matched glob {pattern!r}")
    conn = open_db(Path(args.db))
    init_schema(conn)
    imported, errors = [], []
    for p in paths:
        try:
            t = load_ticket_file(p)
            upsert_ticket(conn, t)
            imported.append(t["id"])
        except Exception as exc:  # noqa: BLE001
            errors.append((str(p), str(exc)))
    print(green(f"imported {len(imported)} tickets"))
    for tid in imported:
        print(f"  {tid}")
    n_agents = import_agents(conn)
    if n_agents:
        print(green(f"imported {n_agents} agents from {AGENTS_JSON.name}"))
    if errors:
        print(red(f"\n{len(errors)} errors:"))
        for path, err in errors:
            print(f"  {path}: {err}", file=sys.stderr)
        return 1
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    out_dir = Path(args.dir) if args.dir else TICKETS_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    conn = open_db(Path(args.db))
    init_schema(conn)
    paths = export_all(conn, out_dir)
    print(green(f"exported {len(paths)} tickets → {out_dir}"))
    for p in paths:
        print(f"  {p.name}")
    return 0


def _filter_tickets(
    tickets: Iterable[Dict[str, Any]],
    *,
    queue: Optional[str] = None,
    status: Optional[str] = None,
    type_: Optional[str] = None,
    priority: Optional[str] = None,
    assignee: Optional[str] = None,
) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for t in tickets:
        if queue and t["queue"] != queue:
            continue
        if status and t["status"] != status:
            continue
        if type_ and t["type"] != type_:
            continue
        if priority and t["priority"] != priority:
            continue
        if assignee and (t.get("assignee") or "") != assignee:
            continue
        out.append(t)
    return out


_STATUS_COLOR = {
    "open": yellow,
    "claimed": cyan,
    "in-progress": magenta,
    "review": blue,
    "blocked": red,
    "done": green,
    "refuted": dim,
    "wontfix": dim,
}


def _color_status(s: str) -> str:
    fn = _STATUS_COLOR.get(s, lambda x: x)
    return fn(s)


def cmd_list(args: argparse.Namespace) -> int:
    conn = open_db(Path(args.db))
    init_schema(conn)
    tickets = fetch_all_tickets(conn)
    rows = _filter_tickets(
        tickets,
        queue=args.queue,
        status=args.status,
        type_=args.type,
        priority=args.priority,
        assignee=args.assignee,
    )
    if args.json:
        # Strip body_md from list output for readability; keep everything else.
        print(json.dumps([
            {k: v for k, v in r.items() if k != "body_md"} for r in rows
        ], indent=2, default=str))
        return 0
    if not rows:
        print(dim("(no tickets matched)"))
        return 0
    # Column widths.
    id_w = max(len("id"), *(len(r["id"]) for r in rows))
    type_w = max(len("type"), *(len(r["type"]) for r in rows))
    pri_w = max(len("pri"), *(len(r["priority"]) for r in rows))
    stat_w = max(len("status"), *(len(r["status"]) for r in rows))
    queue_w = max(len("queue"), *(len(r["queue"]) for r in rows))
    assn_w = max(len("assignee"), *(len(r.get("assignee") or "—") for r in rows))
    header = "  ".join([
        bold("id".ljust(id_w)),
        bold("type".ljust(type_w)),
        bold("pri".ljust(pri_w)),
        bold("status".ljust(stat_w)),
        bold("queue".ljust(queue_w)),
        bold("assignee".ljust(assn_w)),
        bold("title"),
    ])
    print(header)
    print(dim("-" * 80))
    for r in rows:
        line = "  ".join([
            r["id"].ljust(id_w),
            r["type"].ljust(type_w),
            r["priority"].ljust(pri_w),
            _color_status(r["status"]).ljust(stat_w + 9 if _TTY else stat_w),
            r["queue"].ljust(queue_w),
            (r.get("assignee") or "—").ljust(assn_w),
            r["title"],
        ])
        print(line)
    print(dim(f"\n{len(rows)} ticket(s)"))
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    conn = open_db(Path(args.db))
    init_schema(conn)
    t = fetch_ticket(conn, args.id)
    if not t:
        _die(f"ticket {args.id} not found")
    if args.json:
        comments = [
            dict(r) for r in conn.execute(
                "SELECT * FROM ticket_comments WHERE ticket_id=? ORDER BY id DESC",
                (args.id,),
            ).fetchall()
        ]
        transitions = [
            dict(r) for r in conn.execute(
                "SELECT * FROM ticket_status_transitions WHERE ticket_id=? ORDER BY id",
                (args.id,),
            ).fetchall()
        ]
        out = dict(t)
        out["comments"] = comments
        out["transitions"] = transitions
        out["commit_details"] = fetch_commit_rows(conn, args.id)
        print(json.dumps(out, indent=2, default=str))
        return 0
    print(bold(f"{t['id']}  ") + t["title"])
    print(dim("-" * 80))
    print(f"  type:      {t['type']}")
    print(f"  priority:  {t['priority']}")
    print(f"  status:    {_color_status(t['status'])}")
    print(f"  assignee:  {t.get('assignee') or '—'}")
    print(f"  queue:     {t['queue']}")
    if t.get("parent_id"):
        print(f"  parent:    {t['parent_id']}")
    print(f"  created:   {t['created_at']} by {t['created_by']}")
    print(f"  updated:   {t.get('updated_at') or '—'}")
    if t["blocked_by"]:
        print(f"  blocked_by:{' ' + ', '.join(t['blocked_by'])}")
    if t["blocks"]:
        print(f"  blocks:    {', '.join(t['blocks'])}")
    if t["code_surface"]:
        print("  surfaces:")
        for s in t["code_surface"]:
            print(f"    - {s}")
    if t["labels"]:
        print(f"  labels:    {', '.join(t['labels'])}")
    commit_rows = fetch_commit_rows(conn, args.id)
    if commit_rows:
        print(bold(f"\ncommits ({len(commit_rows)}):"))
        for cr in commit_rows:
            short = (cr.get("full_sha") or cr["sha"])[:9]
            line = f"  {short}"
            if cr.get("subject"):
                line += f"  {cr['subject']}"
            if cr.get("author"):
                line += dim(f"  ({cr['author']})")
            if not cr.get("full_sha"):
                line += yellow("  [unresolved]")
            print(line)
    if t.get("closeout_ref"):
        print(f"  closeout:  {t['closeout_ref']}")
    if t.get("acceptance_md"):
        print(bold("\nacceptance:"))
        print(textwrap.indent(t["acceptance_md"], "  "))
    print(bold("\nbody:"))
    body = t.get("body_md", "")
    if body.strip():
        print(textwrap.indent(body.strip(), "  "))
    else:
        print(dim("  (no body)"))

    # Comments timeline (newest first).
    comments = conn.execute(
        "SELECT * FROM ticket_comments WHERE ticket_id=? ORDER BY id DESC",
        (args.id,),
    ).fetchall()
    if comments:
        print(bold(f"\ncomments ({len(comments)}):"))
        for c in comments:
            head = f"  [{c['type']}] {c['author']} @ {c['timestamp']}"
            print(cyan(head))
            print(textwrap.indent(c["body_md"], "    "))
    # Transitions timeline.
    transitions = conn.execute(
        "SELECT * FROM ticket_status_transitions WHERE ticket_id=? ORDER BY id",
        (args.id,),
    ).fetchall()
    if transitions:
        print(bold(f"\nstatus history ({len(transitions)}):"))
        for tr in transitions:
            from_s = tr["from_status"] or "(initial)"
            line = f"  {tr['timestamp']}  {from_s} → {_color_status(tr['to_status'])}  by {tr['agent']}"
            if tr["reason"]:
                line += f"  — {tr['reason']}"
            print(line)
    return 0


def cmd_create(args: argparse.Namespace) -> int:
    conn = open_db(Path(args.db))
    init_schema(conn)
    if fetch_ticket(conn, args.id):
        _die(f"ticket {args.id} already exists")
    body = ""
    if args.body:
        body = _body_text_or_file(args.body)
    now = _now_iso()
    t = {
        "id": args.id,
        "type": args.type,
        "priority": args.priority or "P2",
        "status": args.status or "open",
        "assignee": args.assignee,
        "queue": args.queue or "orchestrator-route",
        "parent_id": args.parent,
        "title": args.title,
        "body_md": body,
        "acceptance_md": args.acceptance or "",
        "created_by": args.created_by or "ticket_db.py",
        "created_at": now,
        "updated_at": now,
        "closeout_ref": "",
        "blocks": [],
        "blocked_by": args.blocked_by.split(",") if args.blocked_by else [],
        "code_surface": args.code_surface.split(",") if args.code_surface else [],
        "labels": args.labels.split(",") if args.labels else [],
        "commits": [],
    }
    # Strip whitespace on list items
    for k in ("blocked_by", "code_surface", "labels"):
        t[k] = [x.strip() for x in t[k] if x.strip()]
    upsert_ticket(conn, t)
    # Initial status transition row.
    conn.execute(
        """INSERT INTO ticket_status_transitions
           (ticket_id, from_status, to_status, agent, timestamp, reason)
           VALUES (?, NULL, ?, ?, ?, ?)""",
        (args.id, t["status"], args.created_by or "ticket_db.py", now, "ticket created"),
    )
    conn.commit()
    out_path = export_ticket(conn, args.id)
    print(green(f"created ticket {args.id}"))
    print(f"  markdown: {out_path}")
    return 0


# ---------------------------------------------------------------------------
# Conflict + blocked enforcement
# ---------------------------------------------------------------------------


def _overlapping_surfaces(
    conn: sqlite3.Connection, tid: str
) -> List[Tuple[str, List[str]]]:
    """Return list of (other_ticket_id, overlapping_surface_list) for OTHER
    in-progress tickets sharing path_glob equality with `tid`'s surfaces."""
    my_surfaces = [
        r[0]
        for r in conn.execute(
            "SELECT path_glob FROM ticket_code_surfaces WHERE ticket_id=?", (tid,)
        ).fetchall()
    ]
    if not my_surfaces:
        return []
    placeholders = ",".join("?" * len(my_surfaces))
    rows = conn.execute(
        f"""
        SELECT cs.ticket_id, cs.path_glob
          FROM ticket_code_surfaces cs
          JOIN tickets t ON t.id = cs.ticket_id
         WHERE t.status = 'in-progress'
           AND cs.ticket_id != ?
           AND cs.path_glob IN ({placeholders})
        """,
        [tid, *my_surfaces],
    ).fetchall()
    by_ticket: Dict[str, List[str]] = {}
    for r in rows:
        by_ticket.setdefault(r[0], []).append(r[1])
    return list(by_ticket.items())


def _unresolved_blockers(conn: sqlite3.Connection, tid: str) -> List[Tuple[str, str]]:
    """Return list of (blocker_id, blocker_status) for blocked_by deps whose
    status is not 'done'."""
    rows = conn.execute(
        """
        SELECT d.blocked_by_ticket_id, t.status
          FROM ticket_deps d
          LEFT JOIN tickets t ON t.id = d.blocked_by_ticket_id
         WHERE d.ticket_id = ?
        """,
        (tid,),
    ).fetchall()
    return [(r[0], r[1] or "(unknown)") for r in rows if (r[1] or "open") != "done"]


def _single_owner_batch_exemption(
    conn: sqlite3.Connection, tid: str, blockers: List[Tuple[str, str]]
) -> Optional[str]:
    """Return exemption reason when a one-owner serial ticket may start.

    This is deliberately narrow: only one unresolved blocker, that blocker must
    already be in review, and both tickets must share the same concrete assignee
    and queue. Conflict checks still run before this function.
    """
    if len(blockers) != 1:
        return None
    blocker_id, blocker_status = blockers[0]
    if blocker_status != "review":
        return None
    ticket = fetch_ticket(conn, tid)
    blocker = fetch_ticket(conn, blocker_id)
    if not ticket or not blocker:
        return None
    assignee = str(ticket.get("assignee") or "")
    blocker_assignee = str(blocker.get("assignee") or "")
    if assignee in ("", "unassigned", "null", "None"):
        return None
    if assignee != blocker_assignee:
        return None
    if ticket.get("queue") != blocker.get("queue"):
        return None
    return (
        f"single-owner sequential batch: {tid} may start because "
        f"{blocker_id} is in review and both are owned by {assignee}"
    )


def cmd_transition(args: argparse.Namespace) -> int:
    conn = open_db(Path(args.db))
    init_schema(conn)
    t = fetch_ticket(conn, args.id)
    if not t:
        _die(f"ticket {args.id} not found")
    new_status = args.new_status
    if new_status not in STATUSES:
        _die(f"invalid status {new_status!r}; expected one of {', '.join(STATUSES)}")
    if new_status == t["status"]:
        print(yellow(f"ticket {args.id} already in status {new_status}; no-op"))
        return 0

    # Rule enforcement when entering in-progress.
    if new_status == "in-progress":
        conflicts = _overlapping_surfaces(conn, args.id)
        if conflicts:
            parts = []
            for other_id, surfaces in conflicts:
                parts.append(f"{other_id} on {', '.join(surfaces)}")
            msg = red(
                f"[conflict] {args.id} cannot enter in-progress: "
                + "; ".join(parts)
                + "; cannot proceed"
            )
            _die(msg, code=3)
        blockers = _unresolved_blockers(conn, args.id)
        if blockers:
            exemption = _single_owner_batch_exemption(conn, args.id, blockers)
            if exemption:
                print(yellow(f"[batch] {exemption}"))
            else:
                parts = [f"{b} status={s}" for b, s in blockers]
                msg = red(
                    f"[blocked] {args.id} cannot enter in-progress: "
                    + "; ".join(parts)
                    + "; cannot proceed until done"
                )
                _die(msg, code=3)

    now = _now_iso()
    agent = args.agent or "ticket_db.py"
    conn.execute(
        """INSERT INTO ticket_status_transitions
           (ticket_id, from_status, to_status, agent, timestamp, reason)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (args.id, t["status"], new_status, agent, now, args.reason),
    )
    # Auto-set assignee when an agent claims or starts work on an unassigned
    # ticket. Don't override an existing assignee (legitimate handoff scenarios
    # need an explicit reassignment path, not silent stomping).
    auto_assign = (
        new_status in ("claimed", "in-progress")
        and args.agent
        and args.agent != "ticket_db.py"
        and (t.get("assignee") or "") in ("", "unassigned", "null", "None")
    )
    if auto_assign:
        conn.execute(
            "UPDATE tickets SET status=?, assignee=?, updated_at=? WHERE id=?",
            (new_status, args.agent, now, args.id),
        )
    else:
        conn.execute(
            "UPDATE tickets SET status=?, updated_at=? WHERE id=?",
            (new_status, now, args.id),
        )
    conn.commit()
    linked = []
    if getattr(args, "commits", ""):
        shas = [s.strip() for s in args.commits.split(",") if s.strip()]
        linked = link_commits(conn, args.id, shas)
    out_path = export_ticket(conn, args.id)
    print(green(f"{args.id}: {t['status']} → {new_status}"))
    print(f"  agent:    {agent}")
    if auto_assign:
        print(f"  assignee: {args.agent} (auto-set from unassigned)")
    if args.reason:
        print(f"  reason:   {args.reason}")
    if linked:
        print(f"  commits:  {len(linked)} linked")
        _print_linked_commits(linked)
    print(f"  markdown: {out_path}")
    return 0


def _print_linked_commits(
    linked: List[Tuple[str, Dict[str, Optional[str]]]]
) -> None:
    """Shared rendering for `transition --commits` and `link` output."""
    git_present = git_repo_root() is not None
    for sha, meta in linked:
        if meta.get("subject"):
            print(f"    {sha}  {meta['subject']}" + dim(f"  ({meta['author']})"))
        elif not git_present:
            print(dim(f"    {sha}  (git unavailable — sha stored unverified)"))
        else:
            print(yellow(f"    {sha}  (sha did not resolve in git — stored as-is)"))


def cmd_link(args: argparse.Namespace) -> int:
    conn = open_db(Path(args.db))
    init_schema(conn)
    if not fetch_ticket(conn, args.id):
        _die(f"ticket {args.id} not found")
    shas: List[str] = []
    for token in args.commits:
        shas.extend(p.strip() for p in token.split(",") if p.strip())
    if not shas:
        _die("no commit shas given")
    linked = link_commits(conn, args.id, shas)
    out_path = export_ticket(conn, args.id)
    print(green(f"{args.id}: linked {len(linked)} commit(s)"))
    _print_linked_commits(linked)
    print(f"  markdown: {out_path}")
    return 0


# ---------------------------------------------------------------------------
# Gantt (ASCII dep tree)
# ---------------------------------------------------------------------------


def cmd_gantt(args: argparse.Namespace) -> int:
    conn = open_db(Path(args.db))
    init_schema(conn)
    all_tickets = fetch_all_tickets(conn)
    if args.queue:
        all_tickets = [t for t in all_tickets if t["queue"] == args.queue]
    if not all_tickets:
        print(dim("(no tickets)"))
        return 0
    by_id = {t["id"]: t for t in all_tickets}
    # Edges: ticket → list of tickets it blocks (i.e., children depend on it).
    # We render trees rooted at tickets that nothing in the visible set
    # depends on, walking the "blocks" relation downward.
    blocks_edges: Dict[str, List[str]] = {tid: [] for tid in by_id}
    incoming: Dict[str, int] = {tid: 0 for tid in by_id}
    for t in all_tickets:
        for child in t.get("blocks", []):
            if child in by_id:
                blocks_edges[t["id"]].append(child)
                incoming[child] = incoming.get(child, 0) + 1
    roots = sorted([tid for tid, n in incoming.items() if n == 0])
    if not roots:
        # cycle or no clear root; just dump everything
        roots = sorted(by_id.keys())

    def label(tid: str) -> str:
        t = by_id[tid]
        return f"{tid} [{_color_status(t['status'])}] {t['type']} P{t['priority'][1:] if t['priority'].startswith('P') else t['priority']}  {t['title'][:60]}"

    printed: set = set()

    def walk(tid: str, prefix: str = "", is_last: bool = True) -> None:
        if tid in printed:
            # Show repeats as references so we don't infinite-loop on cycles.
            branch = "└── " if is_last else "├── "
            print(prefix + branch + dim(f"{tid} (repeat)"))
            return
        printed.add(tid)
        branch = "└── " if is_last else "├── "
        if prefix == "" and is_last and tid == roots[0]:
            # root has no branch prefix; print it bare.
            print(label(tid))
            new_prefix = ""
        else:
            print(prefix + branch + label(tid))
            new_prefix = prefix + ("    " if is_last else "│   ")
        children = sorted(blocks_edges.get(tid, []))
        for idx, child in enumerate(children):
            walk(child, new_prefix, idx == len(children) - 1)

    print(bold("dependency graph (root → blocks → ...)"))
    print(dim("-" * 80))
    for i, root in enumerate(roots):
        if i > 0:
            print()
        # Force per-root: render with explicit branch glyph using a synthetic call.
        if blocks_edges.get(root):
            print(label(root))
            children = sorted(blocks_edges[root])
            for idx, child in enumerate(children):
                walk(child, "", idx == len(children) - 1)
            printed.add(root)
        else:
            print(label(root))
            printed.add(root)
    # Any tickets not yet printed (e.g., disconnected) — print as flat list.
    leftover = sorted(set(by_id.keys()) - printed)
    if leftover:
        print()
        print(dim("(disconnected / cycles):"))
        for tid in leftover:
            print(f"  {label(tid)}")
    return 0


# ---------------------------------------------------------------------------
# Conflicts report
# ---------------------------------------------------------------------------


def cmd_conflicts(args: argparse.Namespace) -> int:
    conn = open_db(Path(args.db))
    init_schema(conn)
    # In-progress code-surface overlaps (between any pair).
    rows = conn.execute(
        """
        SELECT a.ticket_id AS a_id, b.ticket_id AS b_id, a.path_glob AS path
          FROM ticket_code_surfaces a
          JOIN ticket_code_surfaces b
            ON a.path_glob = b.path_glob
           AND a.ticket_id < b.ticket_id
          JOIN tickets ta ON ta.id = a.ticket_id
          JOIN tickets tb ON tb.id = b.ticket_id
         WHERE ta.status = 'in-progress'
           AND tb.status = 'in-progress'
        """
    ).fetchall()
    by_pair: Dict[Tuple[str, str], List[str]] = {}
    for r in rows:
        by_pair.setdefault((r["a_id"], r["b_id"]), []).append(r["path"])
    print(bold("in-progress code-surface conflicts:"))
    if by_pair:
        for (a, b), paths in by_pair.items():
            print(red(f"  {a}  <->  {b}"))
            for p in paths:
                print(f"      {p}")
    else:
        print(dim("  (none)"))

    # Surfaces locked by in-progress tickets.
    print(bold("\nin-progress surfaces locked:"))
    locked = conn.execute(
        """
        SELECT cs.ticket_id, cs.path_glob
          FROM ticket_code_surfaces cs
          JOIN tickets t ON t.id = cs.ticket_id
         WHERE t.status = 'in-progress'
         ORDER BY cs.ticket_id, cs.path_glob
        """
    ).fetchall()
    if locked:
        cur_tid = None
        for r in locked:
            if r["ticket_id"] != cur_tid:
                cur_tid = r["ticket_id"]
                print(yellow(f"  {cur_tid}:"))
            print(f"    {r['path_glob']}")
    else:
        print(dim("  (no in-progress tickets)"))

    # Unresolved blocked_by deps (any ticket in non-terminal state with a blocker not done).
    print(bold("\nunresolved blocked_by deps (non-done ticket → blocker status):"))
    rows = conn.execute(
        """
        SELECT d.ticket_id, d.blocked_by_ticket_id, t1.status AS my_status,
               t2.status AS blocker_status
          FROM ticket_deps d
          LEFT JOIN tickets t1 ON t1.id = d.ticket_id
          LEFT JOIN tickets t2 ON t2.id = d.blocked_by_ticket_id
         WHERE COALESCE(t1.status, 'open') NOT IN ('done', 'refuted', 'wontfix')
           AND COALESCE(t2.status, 'open') != 'done'
         ORDER BY d.ticket_id
        """
    ).fetchall()
    if rows:
        for r in rows:
            print(
                f"  {r['ticket_id']} (status={r['my_status']}) "
                f"← blocked_by {r['blocked_by_ticket_id']} "
                f"(status={r['blocker_status'] or 'missing'})"
            )
    else:
        print(dim("  (none)"))
    return 0


# ---------------------------------------------------------------------------
# Notes (comments)
# ---------------------------------------------------------------------------


def cmd_note(args: argparse.Namespace) -> int:
    conn = open_db(Path(args.db))
    init_schema(conn)
    t = fetch_ticket(conn, args.ticket_id)
    if not t:
        _die(f"ticket {args.ticket_id} not found")
    if args.type not in COMMENT_TYPES:
        _die(f"invalid type {args.type!r}; expected one of {', '.join(COMMENT_TYPES)}")
    body = ""
    if args.body:
        body = _body_text_or_file(args.body)
    if not body.strip():
        _die("comment body is empty; pass --body=<path or inline text>")
    now = _now_iso()
    conn.execute(
        """INSERT INTO ticket_comments
           (ticket_id, type, author, timestamp, body_md)
           VALUES (?, ?, ?, ?, ?)""",
        (args.ticket_id, args.type, args.author or "ticket_db.py", now, body),
    )
    # touch updated_at but DON'T change status.
    conn.execute(
        "UPDATE tickets SET updated_at=? WHERE id=?",
        (now, args.ticket_id),
    )
    conn.commit()
    # Comments don't round-trip to markdown frontmatter (they're append-only
    # DB-side timeline), but we still re-export so updated_at stays current.
    out_path = export_ticket(conn, args.ticket_id)
    print(green(f"{args.ticket_id}: added {args.type} note"))
    print(f"  author: {args.author or 'ticket_db.py'}")
    print(f"  body:   {body.splitlines()[0][:80] if body.splitlines() else ''}")
    print(f"  markdown updated: {out_path}")
    return 0


def cmd_notes(args: argparse.Namespace) -> int:
    conn = open_db(Path(args.db))
    init_schema(conn)
    t = fetch_ticket(conn, args.ticket_id)
    if not t:
        _die(f"ticket {args.ticket_id} not found")
    rows = conn.execute(
        "SELECT * FROM ticket_comments WHERE ticket_id=? ORDER BY id DESC",
        (args.ticket_id,),
    ).fetchall()
    if args.json:
        print(json.dumps([dict(r) for r in rows], indent=2, default=str))
        return 0
    if not rows:
        print(dim(f"(no comments on {args.ticket_id})"))
        return 0
    print(bold(f"comments on {args.ticket_id} (newest first, {len(rows)} total):"))
    for c in rows:
        head = f"  [{c['type']}] {c['author']} @ {c['timestamp']}"
        print(cyan(head))
        print(textwrap.indent(c["body_md"], "    "))
        print()
    return 0


# ---------------------------------------------------------------------------
# Argparse wiring
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Git sync + changelog
# ---------------------------------------------------------------------------

_TICKET_ID_RE = re.compile(r"\bT-[A-Z]+-\d+\b")

# Human-friendly section headings for the changelog, keyed by ticket type.
_TYPE_HEADINGS = {
    "feat": "Features",
    "bug": "Bug Fixes",
    "perf": "Performance",
    "audit": "Audits",
    "spec": "Specs",
    "hardening": "Hardening",
    "diagnostic": "Diagnostics",
    "cleanup": "Cleanup",
}


def cmd_sync_git(args: argparse.Namespace) -> int:
    """Scan git history; link every commit that names a known ticket id in
    its message back to that ticket. This is the 'recreate links from git'
    path — idempotent, safe to re-run."""
    conn = open_db(Path(args.db))
    init_schema(conn)
    repo_root = git_repo_root()
    if not repo_root:
        _die("not inside a git repository (or git unavailable); cannot sync")

    # %x1f separates sha from message body, %x1e terminates each record.
    log_args = ["log", "--no-color", "--format=%H%x1f%B%x1e"]
    if args.since:
        log_args.append(f"{args.since}..{args.until or 'HEAD'}")
    elif args.max_count:
        log_args.append(f"--max-count={args.max_count}")
    out = _git(log_args, repo_root)
    if out is None:
        _die("git log failed")

    known = {r["id"] for r in conn.execute("SELECT id FROM tickets")}
    pairs: set = set()
    for record in out.split("\x1e"):
        record = record.strip("\n")
        if "\x1f" not in record:
            continue
        sha, msg = record.split("\x1f", 1)
        sha = sha.strip()
        if not sha:
            continue
        for tid in set(_TICKET_ID_RE.findall(msg)):
            if tid in known:
                pairs.add((tid, sha))

    if not pairs:
        print(dim("sync-git: no commit messages reference a known ticket id"))
        return 0

    touched: Dict[str, int] = {}
    for tid, sha in sorted(pairs):
        store_commit(conn, tid, sha, repo_root)
        touched[tid] = touched.get(tid, 0) + 1
    conn.commit()
    for tid in sorted(touched):
        export_ticket(conn, tid)
    print(green(
        f"sync-git: linked {len(pairs)} commit↔ticket reference(s) "
        f"across {len(touched)} ticket(s)"
    ))
    for tid in sorted(touched):
        print(f"  {tid}: {touched[tid]} commit(s)")
    return 0


def cmd_changelog(args: argparse.Namespace) -> int:
    """Generate a grouped markdown changelog from tickets + their commits.
    With --since, scopes to tickets whose commits fall in a git range — i.e.
    release notes for everything after a tag."""
    conn = open_db(Path(args.db))
    init_schema(conn)

    rows = conn.execute(
        "SELECT * FROM tickets WHERE status=? ORDER BY type, id", (args.status,)
    ).fetchall()
    tickets = [dict(r) for r in rows]

    range_shas: Optional[set] = None
    range_label = ""
    if args.since:
        repo_root = git_repo_root()
        if not repo_root:
            _die("--since requires a git repository")
        range_label = f"{args.since}..{args.until or 'HEAD'}"
        out = _git(["log", "--no-color", "--format=%H", range_label], repo_root)
        if out is None:
            _die(f"git log {range_label} failed")
        range_shas = {ln.strip() for ln in out.splitlines() if ln.strip()}

    sections: Dict[str, List[Dict[str, Any]]] = {}
    total = 0
    for t in tickets:
        crows = fetch_commit_rows(conn, t["id"])
        if range_shas is not None:
            crows = [
                c for c in crows
                if (c.get("full_sha") in range_shas) or (c["sha"] in range_shas)
            ]
            if not crows:
                continue  # no commits in range → not part of this release
        t["_commits"] = crows
        sections.setdefault(t["type"], []).append(t)
        total += 1

    lines: List[str] = [f"# {args.title or 'Changelog'}", ""]
    meta = f"_Generated {_now_iso()} · {total} ticket(s) · status={args.status}"
    if range_label:
        meta += f" · range {range_label}"
    lines += [meta + "_", ""]
    if total == 0:
        lines += ["_No tickets matched._", ""]

    for typ in sorted(sections, key=lambda x: _TYPE_HEADINGS.get(x, x)):
        lines.append(f"## {_TYPE_HEADINGS.get(typ, typ.capitalize())}")
        lines.append("")
        for t in sorted(sections[typ], key=lambda x: x["id"]):
            lines.append(f"- **{t['id']}** {t['title']}")
            for c in t["_commits"]:
                short = (c.get("full_sha") or c["sha"])[:9]
                subj = c.get("subject")
                lines.append(f"  - `{short}` {subj}" if subj else f"  - `{short}`")
        lines.append("")

    text = "\n".join(lines).rstrip() + "\n"
    if args.output:
        Path(args.output).write_text(text, encoding="utf-8")
        print(green(f"changelog written to {args.output} ({total} ticket(s))"))
    else:
        sys.stdout.write(text)
    return 0


# ---------------------------------------------------------------------------
# Agent roster commands
# ---------------------------------------------------------------------------


def cmd_agent_add(args: argparse.Namespace) -> int:
    conn = open_db(Path(args.db))
    init_schema(conn)
    if fetch_agent(conn, args.name):
        _die(f"agent {args.name} already exists; use `agent update`")
    queues = _split_csv(args.queues)
    upsert_agent(
        conn,
        name=args.name,
        role=args.role,
        specialization=args.specialization,
        label=args.label,
        active=True,
        queues=queues,
        notes=args.notes,
    )
    export_agents(conn)
    print(green(f"registered agent {args.name}  role={args.role}"))
    if queues:
        print(f"  queues: {', '.join(queues)}")
    if args.role not in KNOWN_ROLES:
        print(dim(f"  note: '{args.role}' is not a conventional role "
                  f"({', '.join(KNOWN_ROLES)}) — accepted anyway"))
    return 0


def cmd_agent_update(args: argparse.Namespace) -> int:
    conn = open_db(Path(args.db))
    init_schema(conn)
    agent = fetch_agent(conn, args.name)
    if not agent:
        _die(f"agent {args.name} not found")
    if args.active and args.inactive:
        _die("pass at most one of --active / --inactive")
    active = bool(agent["active"])
    if args.active:
        active = True
    if args.inactive:
        active = False
    upsert_agent(
        conn,
        name=args.name,
        role=args.role if args.role is not None else agent["role"],
        specialization=(
            args.specialization if args.specialization is not None
            else agent["specialization"]
        ),
        label=args.label if args.label is not None else agent["label"],
        active=active,
        queues=_split_csv(args.queues) if args.queues is not None else None,
        notes=args.notes if args.notes is not None else agent["notes"],
    )
    export_agents(conn)
    print(green(f"updated agent {args.name}"))
    return 0


def cmd_agent_retire(args: argparse.Namespace) -> int:
    conn = open_db(Path(args.db))
    init_schema(conn)
    if not fetch_agent(conn, args.name):
        _die(f"agent {args.name} not found")
    conn.execute(
        "UPDATE agents SET active=0, updated_at=? WHERE name=?",
        (_now_iso(), args.name),
    )
    conn.commit()
    export_agents(conn)
    print(green(f"retired agent {args.name} (marked inactive)"))
    return 0


def cmd_agent_list(args: argparse.Namespace) -> int:
    conn = open_db(Path(args.db))
    init_schema(conn)
    agents = fetch_all_agents(conn, active_only=not args.all)
    if args.json:
        print(json.dumps(agents, indent=2, default=str))
        return 0
    if not agents:
        print(dim("(no agents registered — use `agent add`)"))
        return 0
    print(f"{'name':<14}{'role':<16}{'specialization':<30}queues")
    print(dim("-" * 86))
    for a in agents:
        flag = "" if a["active"] else dim(" [inactive]")
        spec = a["specialization"] or "—"
        if len(spec) > 29:
            spec = spec[:28] + "…"
        queues = ", ".join(a["queues"]) or "—"
        print(f"{a['name']:<14}{a['role']:<16}{spec:<30}{queues}{flag}")
    print(f"\n{len(agents)} agent(s)")
    return 0


def cmd_agent_show(args: argparse.Namespace) -> int:
    conn = open_db(Path(args.db))
    init_schema(conn)
    agent = fetch_agent(conn, args.name)
    if not agent:
        _die(f"agent {args.name} not found")
    workload = conn.execute(
        "SELECT status, COUNT(*) FROM tickets WHERE assignee=? GROUP BY status",
        (args.name,),
    ).fetchall()
    if args.json:
        agent["workload"] = {r[0]: r[1] for r in workload}
        print(json.dumps(agent, indent=2, default=str))
        return 0
    print(bold(f"{agent['name']}  ") + dim(f"({agent['role']})"))
    print(dim("-" * 70))
    print(f"  role:           {agent['role']}")
    print(f"  specialization: {agent['specialization'] or '—'}")
    print(f"  label:          {agent['label'] or '—'}")
    print(f"  queues:         {', '.join(agent['queues']) or '—'}")
    print(f"  active:         {'yes' if agent['active'] else 'no'}")
    if agent["notes"]:
        print(f"  notes:          {agent['notes']}")
    if workload:
        print(bold("\n  assigned tickets:"))
        for status, count in workload:
            print(f"    {_color_status(status)}: {count}")
    return 0


def cmd_archetypes(args: argparse.Namespace) -> int:
    if args.json:
        print(json.dumps(list(BUILTIN_ARCHETYPES), indent=2, sort_keys=True))
        return 0
    print(f"{'id':<16}{'label':<18}{'default queues':<34}{'aliases':<28}summary")
    print(dim("-" * 120))
    for archetype in BUILTIN_ARCHETYPES:
        queues = ", ".join(archetype.get("default_queues") or []) or "-"
        aliases = ", ".join(archetype.get("aliases") or []) or "-"
        print(
            f"{archetype['id']:<16}{archetype['label']:<18}"
            f"{queues:<34}{aliases:<28}{archetype['summary']}"
        )
    print(dim("\nRoles are advisory. Custom role strings are accepted."))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="ticket_db.py",
        description="In-repo SQLite ticket tracker.",
    )
    p.add_argument(
        "--db",
        default=str(DEFAULT_DB_PATH),
        help=f"path to SQLite DB (default: {DEFAULT_DB_PATH})",
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("init", help="create schema, fresh DB")
    sp.add_argument("--force", action="store_true", help="drop existing DB first")
    sp.set_defaults(func=cmd_init)

    sp = sub.add_parser("import", help="parse T-*.md frontmatter into DB")
    sp.add_argument("glob", nargs="?", default=TICKET_GLOB, help="glob (default tickets/T-*.md)")
    sp.set_defaults(func=cmd_import)

    sp = sub.add_parser("export", help="DB → markdown round-trip")
    sp.add_argument("dir", nargs="?", default=str(TICKETS_DIR), help="output dir")
    sp.set_defaults(func=cmd_export)

    sp = sub.add_parser("archetypes", help="list advisory role archetypes")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_archetypes)

    sp = sub.add_parser("list", help="table list of tickets")
    sp.add_argument("--queue")
    sp.add_argument("--status")
    sp.add_argument("--type")
    sp.add_argument("--priority")
    sp.add_argument("--assignee")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_list)

    sp = sub.add_parser("show", help="detailed ticket view")
    sp.add_argument("id")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_show)

    sp = sub.add_parser("create", help="create a new ticket")
    sp.add_argument("--id", required=True)
    sp.add_argument("--type", required=True)
    sp.add_argument("--title", required=True)
    sp.add_argument("--queue", default="orchestrator-route")
    sp.add_argument("--priority", default="P2")
    sp.add_argument("--status", default="open")
    sp.add_argument("--assignee", default=None)
    sp.add_argument("--parent", default=None)
    sp.add_argument("--blocked-by", default="", help="comma-separated ticket ids")
    sp.add_argument("--code-surface", default="", help="comma-separated paths")
    sp.add_argument("--labels", default="", help="comma-separated labels")
    sp.add_argument("--acceptance", default="", help="acceptance markdown text")
    sp.add_argument("--body", default="", help="body markdown text or file path")
    sp.add_argument("--created-by", default="ticket_db.py")
    sp.set_defaults(func=cmd_create)

    sp = sub.add_parser("transition", help="change ticket status (enforces rules)")
    sp.add_argument("id")
    sp.add_argument("new_status", choices=STATUSES)
    sp.add_argument("--reason", default=None)
    sp.add_argument("--agent", default=None, help="agent making the change")
    sp.add_argument(
        "--commits", default="",
        help="comma-separated commit shas to link with this transition",
    )
    sp.set_defaults(func=cmd_transition)

    sp = sub.add_parser("gantt", help="ascii dependency graph")
    sp.add_argument("--queue", default=None)
    sp.set_defaults(func=cmd_gantt)

    sp = sub.add_parser("conflicts", help="show in-progress overlaps + unresolved blocked_by")
    sp.set_defaults(func=cmd_conflicts)

    sp = sub.add_parser("note", help="attach a comment to a ticket")
    sp.add_argument("ticket_id")
    sp.add_argument("--type", required=True, choices=COMMENT_TYPES)
    sp.add_argument("--body", required=True, help="body text or path to file")
    sp.add_argument("--author", default=None)
    sp.set_defaults(func=cmd_note)

    sp = sub.add_parser("notes", help="list comments on a ticket (newest first)")
    sp.add_argument("ticket_id")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_notes)

    sp = sub.add_parser("link", help="link commit sha(s) to a ticket")
    sp.add_argument("id")
    sp.add_argument(
        "commits", nargs="+",
        help="one or more commit shas (comma-separated also accepted)",
    )
    sp.set_defaults(func=cmd_link)

    sp = sub.add_parser(
        "sync-git",
        help="scan git log; link commits to tickets named in their messages",
    )
    sp.add_argument("--since", default=None, help="git ref; scan SINCE..UNTIL only")
    sp.add_argument("--until", default=None, help="git ref (default HEAD)")
    sp.add_argument(
        "--max-count", type=int, default=None,
        help="cap number of commits scanned (ignored when --since given)",
    )
    sp.set_defaults(func=cmd_sync_git)

    sp = sub.add_parser(
        "changelog",
        help="generate a markdown changelog from tickets + linked commits",
    )
    sp.add_argument(
        "--status", default="done",
        help="ticket status to include (default: done)",
    )
    sp.add_argument(
        "--since", default=None,
        help="git ref; include only tickets with commits in SINCE..UNTIL",
    )
    sp.add_argument("--until", default=None, help="git ref (default HEAD)")
    sp.add_argument("--title", default=None, help="changelog heading title")
    sp.add_argument("--output", default=None, help="write to file instead of stdout")
    sp.set_defaults(func=cmd_changelog)

    ap = sub.add_parser("agent", help="manage the agent roster (roles + queues)")
    asub = ap.add_subparsers(dest="agent_cmd", required=True)

    a = asub.add_parser("add", help="register a new agent")
    a.add_argument("name")
    a.add_argument(
        "--role", required=True,
        help=f"agent role — conventional: {', '.join(KNOWN_ROLES)}",
    )
    a.add_argument("--specialization", default=None, help="short focus description")
    a.add_argument("--label", default=None, help="short display label for the GUI")
    a.add_argument("--queues", default=None, help="comma-separated owned queues")
    a.add_argument("--notes", default=None)
    a.set_defaults(func=cmd_agent_add)

    a = asub.add_parser("update", help="modify an existing agent")
    a.add_argument("name")
    a.add_argument("--role", default=None)
    a.add_argument("--specialization", default=None)
    a.add_argument("--label", default=None)
    a.add_argument("--queues", default=None, help="comma-separated; replaces the set")
    a.add_argument("--notes", default=None)
    a.add_argument("--active", action="store_true", help="mark agent active")
    a.add_argument("--inactive", action="store_true", help="mark agent inactive")
    a.set_defaults(func=cmd_agent_update)

    a = asub.add_parser("retire", help="mark an agent inactive")
    a.add_argument("name")
    a.set_defaults(func=cmd_agent_retire)

    a = asub.add_parser("list", help="list agents")
    a.add_argument("--all", action="store_true", help="include inactive agents")
    a.add_argument("--json", action="store_true")
    a.set_defaults(func=cmd_agent_list)

    a = asub.add_parser("show", help="show one agent + current workload")
    a.add_argument("name")
    a.add_argument("--json", action="store_true")
    a.set_defaults(func=cmd_agent_show)

    return p


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
