#!/usr/bin/env python3
"""
ticket_viewer.py - Tk GUI for the ticket SQLite DB.

Launch:
    cd tickets && python3 ticket_viewer.py
    python3 ticket_viewer.py --db /path/to/.tickets.db

Stdlib only (tkinter + sqlite3 + subprocess + re + shlex + datetime).
Python 3.8+.

The DB connection is read-only. Mutations go through the ticket_db.py CLI via
subprocess shell-out so the SQLite source-of-truth rule is preserved — the
viewer never writes to the DB directly. Writes are OFF by default; toggle the
'Enable writes' checkbox in the topbar to enable the right-click context menu
(transition / claim / comment) on rows and the action buttons on the detail
popup.

Caveats:
  - Linux: needs `python3-tk` (`sudo apt install python3-tk`). The pyenv
    Python in this repo lacks the module; /usr/bin/python3 usually has it.
  - Dark mode theme. Status row colors stay bright so they pop against the
    dark background. Yellow "review" rows mean a human needs to confirm.
  - ttk theme is forced to "clam" because the platform default (e.g. "aqua",
    "vista") ignores most style.configure() color overrides.
  - Right-click is Button-3 on X11/Win and Button-2 (or Ctrl-click) on Aqua;
    all three are bound so the context menu works cross-platform.
"""
from __future__ import annotations

import argparse
import os
import re
import shlex
import sqlite3
import subprocess
import sys
import tempfile
import tkinter as tk
import traceback
from datetime import datetime, timezone
from pathlib import Path
from tkinter import font as tkfont
from tkinter import messagebox, ttk
from typing import Any, Dict, List, Optional, Set, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_DB_PATH = SCRIPT_DIR / ".tickets.db"

# ---------------------------------------------------------------------------
# Dark theme palette (VS Code Dark+ inspired)
# ---------------------------------------------------------------------------

DARK = {
    "bg":          "#1e1e1e",  # window background
    "panel":       "#252526",  # frames, panels
    "panel_alt":   "#2d2d30",  # slightly lighter panel (header strips)
    "fg":          "#d4d4d4",  # body text
    "fg_dim":      "#9d9d9d",  # secondary text
    "fg_heading":  "#cccccc",  # headers/labels
    "border":      "#3e3e42",
    "select_bg":   "#264f78",  # hover/selection highlight
    "select_fg":   "#ffffff",
    "entry_bg":    "#3c3c3c",
    "entry_fg":    "#d4d4d4",
    "button_bg":   "#3c3c3c",
    "button_active": "#505050",
    "link":        "#4ec9b0",
}

# Status -> (background, foreground). Bright on purpose so rows stand out
# against the dark theme. Yellow for "review" because that state means
# "awaiting human confirmation" - highest visibility wins.
STATUS_COLORS: Dict[str, Tuple[str, str]] = {
    "open":         ("#666666", "#ffffff"),
    "claimed":      ("#3a5f8a", "#ffffff"),
    "in-progress":  ("#4a90e2", "#ffffff"),
    "review":       ("#ffd700", "#000000"),
    "done":         ("#52a852", "#ffffff"),
    "blocked":      ("#8a4ad4", "#ffffff"),
    "refuted":      ("#e07b2c", "#ffffff"),
    "wontfix":      ("#444444", "#cccccc"),
}

# Sort weights used for the default "priority then status" view.
PRIORITY_ORDER = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}
STATUS_ORDER = {
    "review": 0,
    "in-progress": 1,
    "claimed": 2,
    "open": 3,
    "blocked": 4,
    "refuted": 5,
    "wontfix": 6,
    "done": 7,
}

# Last-resort roster, used only when the DB has no `agents` table and no
# ticket assignees to derive a roster from. Real rosters come from the agents
# table (`ticket_db.py agent add ...`); load_roster() rebuilds the two globals
# below on every refresh, so editing these tuples by hand is not needed.
_LEGACY_AGENTS = ("alpha", "bravo", "charlie", "delta", "echo", "foxtrot")

# Board columns: (label, key). DB-driven — replaced at runtime by load_roster().
BOARD_AGENTS = tuple((a, a) for a in _LEGACY_AGENTS) + (
    ("Orch", "orchestrator-route"),
)
BOARD_STATUSES = ("open", "claimed", "in-progress", "review", "blocked")
ACTIVE_GANTT_STATUSES = ("open", "claimed", "in-progress", "review", "blocked")
GANTT_COL_WIDTH = 320
GANTT_BAR_WIDTH = 260
GANTT_BAR_HEIGHT = 34
GANTT_ROW_HEIGHT = 76
GANTT_LEFT_PAD = 420
GANTT_TOP_PAD = 112
STALE_IN_PROGRESS_HOURS = 24
STALE_IN_PROGRESS_BG = "#d89a24"
STALE_IN_PROGRESS_FG = "#000000"

# Used by the T-FEAT-013 write-action menus. The transition order matches the
# canonical lifecycle (`open → claimed → in-progress → review → done`) with the
# alt states (`blocked / refuted / wontfix`) trailing so the menu reads
# top-to-bottom as "happy path first".
ALL_STATUSES_ORDERED = (
    "open", "claimed", "in-progress", "review", "done",
    "blocked", "refuted", "wontfix",
)
# Agents offered in the claim/transition/comment dropdowns. DB-driven —
# replaced at runtime by load_roster() from the agents table.
CLAIMABLE_AGENTS = _LEGACY_AGENTS + ("architect",)
# `ticket_db.py note --type=` accepted values (mirrors the CLI doc string).
COMMENT_TYPES = (
    "note", "update", "evidence", "diagnostic", "retro", "process",
)
TICKET_DB_SCRIPT = SCRIPT_DIR / "ticket_db.py"
HUMAN_VALIDATION_PATH = SCRIPT_DIR.parent / "HUMAN_VALIDATION.md"

COLUMNS = ("id", "type", "priority", "status", "test_flag", "queue", "assignee", "title")
COLUMN_LABELS = {
    "id": "ID",
    "type": "Type",
    "priority": "Priority",
    "status": "Status",
    "test_flag": "Test?",
    "queue": "Queue",
    "assignee": "Assignee",
    "title": "Title",
}
COLUMN_WIDTHS = {
    "id": 120,
    "type": 90,
    "priority": 60,
    "status": 100,
    "test_flag": 60,
    "queue": 140,
    "assignee": 140,
    "title": 700,  # flex column; gets the rest of the width
}

# Label used to mark tickets that need human-visible manual validation.
HUMAN_TEST_LABEL = "needs-human-test"
# Bright pink/magenta override for review + needs-human-test combo, to make
# them impossible to miss in the main tree. Black foreground for contrast.
HUMAN_TEST_REVIEW_BG = "#ff66cc"
HUMAN_TEST_REVIEW_FG = "#000000"

# Regex to find doc-style paths in body / closeout text. Pulls out things
# like `docs/foo/bar.md`, `quadtree-terrain/comms/...`, etc.
_PATH_RE = re.compile(
    r"(?:\b|[`'\"(])"
    r"((?:docs|quadtree-terrain|tools|crates|scripts|data|run_profiles|tickets)"
    r"/[A-Za-z0-9_./\-]+)"
)
_TICKET_ID_RE = re.compile(r"\b([A-Z]+(?:-[A-Z0-9]+)+-\d+)\b")


def fetch_human_validation_index(
    path: Path = HUMAN_VALIDATION_PATH,
) -> Dict[str, Dict[str, Any]]:
    """Return ticket-id -> HUMAN_VALIDATION.md heading metadata.

    The validation doc is intentionally human-maintained markdown, so keep the
    parser narrow: ticket IDs are discovered from heading lines and linked back
    to the line that should be opened in the user's editor.
    """
    if not path.exists():
        return {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return {}

    index: Dict[str, Dict[str, Any]] = {}
    section = "unknown"
    for line_no, line in enumerate(lines, start=1):
        stripped = line.strip()
        if stripped.startswith("## "):
            heading = stripped.lstrip("#").strip().lower()
            if heading.startswith("active items"):
                section = "active"
            elif heading.startswith("archived"):
                section = "archived"
        if not stripped.startswith("### "):
            continue

        ids = _TICKET_ID_RE.findall(stripped)
        if not ids:
            continue
        heading = stripped.lstrip("#").strip()
        entry = {
            "path": path,
            "line": line_no,
            "heading": heading,
            "section": section,
            "active": section == "active",
        }
        for tid in ids:
            existing = index.get(tid)
            # Prefer the active validation queue over archived duplicates.
            if existing is not None and existing.get("active") and not entry["active"]:
                continue
            index[tid] = entry

    return index


def should_show_validation_badge(
    _ticket: Dict[str, Any],
    entry: Optional[Dict[str, Any]],
) -> bool:
    """Validation queue rows are active HUMAN_VALIDATION.md seeds."""
    if entry is None:
        return False
    return bool(entry.get("active"))


def parse_ticket_timestamp(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        normalized = value.replace("Z", "+00:00") if value.endswith("Z") else value
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def stale_in_progress_hours(
    ticket: Dict[str, Any],
    latest_transition: Optional[Dict[str, Any]],
    now: Optional[datetime] = None,
) -> Optional[float]:
    if (ticket.get("status") or "") != "in-progress" or latest_transition is None:
        return None
    ts = parse_ticket_timestamp(latest_transition.get("timestamp"))
    if ts is None:
        return None
    now_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    hours = (now_utc - ts).total_seconds() / 3600.0
    if hours > STALE_IN_PROGRESS_HOURS:
        return max(0.0, hours)
    return None


def format_hours(hours: float) -> str:
    if hours >= 48:
        return f"{hours / 24.0:.1f}d"
    return f"{hours:.1f}h"


# ---------------------------------------------------------------------------
# DB access (read-only)
# ---------------------------------------------------------------------------


def open_db_ro(path: Path) -> sqlite3.Connection:
    """Open a read-only sqlite connection. Falls back to a normal open if the
    URI form is rejected by the sqlite build."""
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    except sqlite3.OperationalError:
        conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    return conn


def load_roster(
    conn: sqlite3.Connection,
) -> Tuple[Tuple[Tuple[str, str], ...], Tuple[str, ...]]:
    """Derive (board_agents, claimable_agents) from the DB.

    Priority: (1) the `agents` table active rows, (2) distinct ticket
    assignees, (3) the legacy default. The board tuple always ends with the
    orchestrator-route bucket column."""
    names: List[str] = []
    labels: Dict[str, str] = {}
    try:
        rows = conn.execute(
            "SELECT name, COALESCE(NULLIF(label, ''), name) "
            "FROM agents WHERE active=1 ORDER BY rowid"
        ).fetchall()
        names = [r[0] for r in rows]
        labels = {r[0]: r[1] for r in rows}
    except sqlite3.Error:
        pass  # DB predates the agents table
    if not names:
        try:
            rows = conn.execute(
                "SELECT DISTINCT assignee FROM tickets "
                "WHERE assignee IS NOT NULL "
                "AND assignee NOT IN ('', 'unassigned') ORDER BY assignee"
            ).fetchall()
            names = [r[0] for r in rows]
        except sqlite3.Error:
            names = []
        labels = {n: n for n in names}
    if not names:
        names = list(_LEGACY_AGENTS) + ["architect"]
        labels = {n: n for n in names}
    board = tuple((labels.get(n, n), n) for n in names) + (
        ("Orch", "orchestrator-route"),
    )
    return board, tuple(names)


def fetch_all_tickets(conn: sqlite3.Connection) -> List[Dict[str, Any]]:
    rows = conn.execute(
        "SELECT id, type, priority, status, assignee, queue, title, "
        "created_at, updated_at, closeout_ref, acceptance_md, body_md, "
        "parent_id, created_by "
        "FROM tickets"
    ).fetchall()
    out: List[Dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        d["blocked_by"] = [
            x[0]
            for x in conn.execute(
                "SELECT blocked_by_ticket_id FROM ticket_deps WHERE ticket_id=?",
                (d["id"],),
            ).fetchall()
        ]
        d["blocks"] = [
            x[0]
            for x in conn.execute(
                "SELECT ticket_id FROM ticket_deps WHERE blocked_by_ticket_id=?",
                (d["id"],),
            ).fetchall()
        ]
        d["code_surface"] = [
            x[0]
            for x in conn.execute(
                "SELECT path_glob FROM ticket_code_surfaces WHERE ticket_id=?",
                (d["id"],),
            ).fetchall()
        ]
        d["commits"] = [
            x[0]
            for x in conn.execute(
                "SELECT sha FROM ticket_commits WHERE ticket_id=?",
                (d["id"],),
            ).fetchall()
        ]
        d["labels"] = [
            x[0]
            for x in conn.execute(
                "SELECT label FROM ticket_labels WHERE ticket_id=?",
                (d["id"],),
            ).fetchall()
        ]
        out.append(d)
    return out


def fetch_ticket(conn: sqlite3.Connection, tid: str) -> Optional[Dict[str, Any]]:
    """Re-query a single ticket. Used by detail popup refresh."""
    row = conn.execute(
        "SELECT id, type, priority, status, assignee, queue, title, "
        "created_at, updated_at, closeout_ref, acceptance_md, body_md, "
        "parent_id, created_by "
        "FROM tickets WHERE id=?",
        (tid,),
    ).fetchone()
    if not row:
        return None
    d = dict(row)
    d["blocked_by"] = [
        x[0]
        for x in conn.execute(
            "SELECT blocked_by_ticket_id FROM ticket_deps WHERE ticket_id=?",
            (tid,),
        ).fetchall()
    ]
    d["blocks"] = [
        x[0]
        for x in conn.execute(
            "SELECT ticket_id FROM ticket_deps WHERE blocked_by_ticket_id=?",
            (tid,),
        ).fetchall()
    ]
    d["code_surface"] = [
        x[0]
        for x in conn.execute(
            "SELECT path_glob FROM ticket_code_surfaces WHERE ticket_id=?",
            (tid,),
        ).fetchall()
    ]
    d["commits"] = [
        x[0]
        for x in conn.execute(
            "SELECT sha FROM ticket_commits WHERE ticket_id=?",
            (tid,),
        ).fetchall()
    ]
    d["labels"] = [
        x[0]
        for x in conn.execute(
            "SELECT label FROM ticket_labels WHERE ticket_id=?",
            (tid,),
        ).fetchall()
    ]
    return d


def fetch_transitions(
    conn: sqlite3.Connection, tid: str, limit: Optional[int] = None
) -> List[Dict[str, Any]]:
    """Full transition history (oldest first) unless limit given."""
    if limit is None:
        rows = conn.execute(
            "SELECT from_status, to_status, agent, timestamp, reason "
            "FROM ticket_status_transitions WHERE ticket_id=? "
            "ORDER BY id ASC",
            (tid,),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT from_status, to_status, agent, timestamp, reason "
            "FROM ticket_status_transitions WHERE ticket_id=? "
            "ORDER BY id DESC LIMIT ?",
            (tid, limit),
        ).fetchall()
    return [dict(r) for r in rows]


def fetch_latest_transition_map(conn: sqlite3.Connection) -> Dict[str, Dict[str, Any]]:
    rows = conn.execute(
        "SELECT ticket_id, from_status, to_status, agent, timestamp, reason "
        "FROM ticket_status_transitions "
        "WHERE id IN ("
        "  SELECT MAX(id) FROM ticket_status_transitions GROUP BY ticket_id"
        ")"
    ).fetchall()
    return {r["ticket_id"]: dict(r) for r in rows}


def fetch_comment_text_map(conn: sqlite3.Connection) -> Dict[str, str]:
    rows = conn.execute(
        "SELECT ticket_id, GROUP_CONCAT(body_md, '\n') AS body "
        "FROM ticket_comments GROUP BY ticket_id"
    ).fetchall()
    return {r["ticket_id"]: (r["body"] or "") for r in rows}


def build_search_blob(ticket: Dict[str, Any], comments: str = "") -> str:
    parts = [
        ticket.get("id") or "",
        ticket.get("title") or "",
        ticket.get("body_md") or "",
        ticket.get("acceptance_md") or "",
        comments,
    ]
    return "\n".join(parts).lower()


def fetch_comments(
    conn: sqlite3.Connection, tid: str, limit: Optional[int] = None
) -> List[Dict[str, Any]]:
    """Full comment timeline (oldest first) unless limit given."""
    if limit is None:
        rows = conn.execute(
            "SELECT type, author, timestamp, body_md FROM ticket_comments "
            "WHERE ticket_id=? ORDER BY id ASC",
            (tid,),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT type, author, timestamp, body_md FROM ticket_comments "
            "WHERE ticket_id=? ORDER BY id DESC LIMIT ?",
            (tid, limit),
        ).fetchall()
    return [dict(r) for r in rows]


def fetch_status_map(conn: sqlite3.Connection, tids: List[str]) -> Dict[str, str]:
    """For coloring dep badges - return tid -> status for the given IDs."""
    if not tids:
        return {}
    placeholders = ",".join("?" * len(tids))
    rows = conn.execute(
        f"SELECT id, status FROM tickets WHERE id IN ({placeholders})", tids
    ).fetchall()
    return {r["id"]: r["status"] for r in rows}


# ---------------------------------------------------------------------------
# T-FEAT-010: code-surface conflict detection
# ---------------------------------------------------------------------------


def compute_code_surface_conflicts(
    tickets: List[Dict[str, Any]],
) -> Dict[str, List[Tuple[str, List[str]]]]:
    """For every ticket, find other in-progress tickets sharing a code surface.

    Mirrors `ticket_db.py`'s `_overlapping_surfaces` semantics: a "conflict"
    means at least one `path_glob` appears verbatim on this ticket AND on a
    DIFFERENT ticket whose status is `in-progress`. The server-side rule only
    blocks the `→ in-progress` transition, so the badge surfaces the same
    information PROACTIVELY — agents see the conflict before they try to
    claim.

    Returns: {ticket_id: [(other_in_progress_id, [shared_surfaces]), ...]}.

    Tickets with no surfaces (e.g. T-ORCH-NNN routing tickets) are absent
    from the result — there's nothing to overlap.
    """
    # Build the set of (in-progress ticket id → surface set) once.
    in_progress_surfaces: Dict[str, set] = {}
    for t in tickets:
        if (t.get("status") or "") == "in-progress":
            surfaces = {s for s in (t.get("code_surface") or []) if s}
            if surfaces:
                in_progress_surfaces[t["id"]] = surfaces

    if not in_progress_surfaces:
        return {}

    out: Dict[str, List[Tuple[str, List[str]]]] = {}
    for t in tickets:
        my_surfaces = {s for s in (t.get("code_surface") or []) if s}
        if not my_surfaces:
            continue
        for other_id, other_surfaces in in_progress_surfaces.items():
            if other_id == t["id"]:
                continue
            overlap = sorted(my_surfaces & other_surfaces)
            if overlap:
                out.setdefault(t["id"], []).append((other_id, overlap))
    return out


# ---------------------------------------------------------------------------
# Sorting
# ---------------------------------------------------------------------------


def default_sort_key(t: Dict[str, Any]) -> Tuple:
    return (
        PRIORITY_ORDER.get(t.get("priority", ""), 99),
        STATUS_ORDER.get(t.get("status", ""), 99),
        t.get("id", ""),
    )


def column_sort_key(col: str):
    def key(t: Dict[str, Any]):
        v = t.get(col, "") or ""
        if col == "priority":
            return (PRIORITY_ORDER.get(v, 99), t.get("id", ""))
        if col == "status":
            return (STATUS_ORDER.get(v, 99), t.get("id", ""))
        return (str(v).lower(), t.get("id", ""))

    return key


# ---------------------------------------------------------------------------
# Theme
# ---------------------------------------------------------------------------


def apply_dark_theme(root: tk.Tk) -> ttk.Style:
    """Force ttk into clam and recolor everything. Returns the style obj.

    Per-platform theme caveat: "aqua" (macOS) and "vista" (Win) ignore most
    style.configure() color overrides. "clam" honors them across platforms.
    """
    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass  # fall back to whatever's available

    root.configure(bg=DARK["bg"])

    style.configure(".", background=DARK["bg"], foreground=DARK["fg"],
                    fieldbackground=DARK["entry_bg"], bordercolor=DARK["border"],
                    lightcolor=DARK["border"], darkcolor=DARK["border"],
                    troughcolor=DARK["panel"], insertcolor=DARK["fg"])
    style.configure("TFrame", background=DARK["bg"])
    style.configure("TLabel", background=DARK["bg"], foreground=DARK["fg_heading"])
    style.configure("Panel.TFrame", background=DARK["panel"])
    style.configure("Panel.TLabel", background=DARK["panel"], foreground=DARK["fg_heading"])
    style.configure("Dim.TLabel", background=DARK["bg"], foreground=DARK["fg_dim"])
    style.configure("Heading.TLabel", background=DARK["bg"],
                    foreground=DARK["fg_heading"], font=("TkDefaultFont", 10, "bold"))

    style.configure("TButton", background=DARK["button_bg"], foreground=DARK["fg"],
                    bordercolor=DARK["border"], focusthickness=1,
                    focuscolor=DARK["select_bg"], padding=4)
    style.map("TButton",
              background=[("active", DARK["button_active"]),
                          ("pressed", DARK["select_bg"])],
              foreground=[("active", DARK["select_fg"])])

    style.configure("TEntry", fieldbackground=DARK["entry_bg"],
                    foreground=DARK["entry_fg"], insertcolor=DARK["fg"],
                    bordercolor=DARK["border"])
    style.map("TEntry", fieldbackground=[("focus", DARK["entry_bg"])])

    style.configure("TLabelframe", background=DARK["bg"],
                    foreground=DARK["fg_heading"], bordercolor=DARK["border"])
    style.configure("TLabelframe.Label", background=DARK["bg"],
                    foreground=DARK["fg_heading"])

    style.configure("Treeview", background=DARK["panel"], foreground=DARK["fg"],
                    fieldbackground=DARK["panel"], bordercolor=DARK["border"],
                    rowheight=44)
    style.configure("Treeview.Heading", background=DARK["panel_alt"],
                    foreground=DARK["fg_heading"], bordercolor=DARK["border"],
                    relief="flat", padding=4)
    style.map("Treeview.Heading",
              background=[("active", DARK["button_active"])])
    style.map("Treeview",
              background=[("selected", DARK["select_bg"])],
              foreground=[("selected", DARK["select_fg"])])

    style.configure("TScrollbar", background=DARK["panel"],
                    troughcolor=DARK["bg"], bordercolor=DARK["border"],
                    arrowcolor=DARK["fg"])
    style.map("TScrollbar",
              background=[("active", DARK["button_active"])])

    return style


# ---------------------------------------------------------------------------
# CLI shell-out (T-FEAT-013): all write actions go through ticket_db.py so the
# SQLite DB stays single-writer and the markdown round-trip is preserved.
# ---------------------------------------------------------------------------


def run_ticket_cli(args: List[str]) -> Tuple[int, str, str]:
    """Invoke `python3 ticket_db.py <args>` and capture rc/stdout/stderr.

    Uses `sys.executable` so the call inherits the same Python the viewer was
    launched with (needed because the user typically runs `/usr/bin/python3
    ticket_viewer.py` — the pyenv build lacks tkinter). 30s timeout because
    every CLI subcommand is meant to be near-instant; anything slower means
    something is wrong.
    """
    cmd = [sys.executable, str(TICKET_DB_SCRIPT), *args]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except subprocess.TimeoutExpired as exc:
        return 124, exc.stdout or "", (exc.stderr or "") + "\nticket_db.py timed out (>30s)"
    except FileNotFoundError as exc:
        return 127, "", f"ticket_db.py not found at {TICKET_DB_SCRIPT}: {exc}"
    return proc.returncode, proc.stdout, proc.stderr


class _CanvasTicketTable(tk.Canvas):
    """Small Treeview-compatible table for the ticket list.

    The system Tk/ttk stack can native-crash while constructing ttk.Treeview on
    this display. The viewer only needs a narrow subset of Treeview behavior, so
    this canvas table provides that subset without touching the crashing widget.
    """

    HEADER_HEIGHT = 28
    ROW_HEIGHT = 44

    def __init__(self, master: tk.Misc, columns: Tuple[str, ...], **kwargs: Any):
        super().__init__(
            master,
            bg=DARK["panel"],
            highlightthickness=0,
            bd=0,
            **{k: v for k, v in kwargs.items() if k in {"height", "width"}},
        )
        self._columns = columns
        self._headings: Dict[str, Dict[str, Any]] = {
            col: {"text": col, "command": None} for col in columns
        }
        self._column_widths: Dict[str, int] = {
            col: COLUMN_WIDTHS.get(col, 120) for col in columns
        }
        self._tag_styles: Dict[str, Dict[str, Any]] = {}
        self._rows: List[Dict[str, Any]] = []
        self._selected: Optional[str] = None
        self._row_font = ("TkFixedFont", 10)
        self._redraw_suspended = 0
        self._render_pending = False
        self._font_cache: Dict[str, tkfont.Font] = {}
        self.bind("<Button-1>", self._on_button_1, add="+")
        self.bind("<Configure>", lambda _evt: self._render(), add="+")
        self.bind("<MouseWheel>", self._on_mousewheel, add="+")
        self.bind("<Button-4>", self._on_mousewheel, add="+")
        self.bind("<Button-5>", self._on_mousewheel, add="+")

    def heading(self, col: str, text: str, command: Optional[Any] = None) -> None:
        self._headings[col] = {"text": text, "command": command}
        self._request_render()

    def column(
        self,
        col: str,
        width: int,
        anchor: Any = tk.W,
        stretch: bool = False,
        minwidth: int = 40,
    ) -> None:
        _anchor = anchor
        _stretch = stretch
        self._column_widths[col] = max(minwidth, width)
        self._request_render()

    def tag_configure(self, tag: str, **kwargs: Any) -> None:
        self._tag_styles[tag] = kwargs
        if "font" in kwargs and tag == "_default":
            self._row_font = kwargs["font"]
        self._request_render()

    def begin_update(self) -> None:
        self._redraw_suspended += 1

    def end_update(self) -> None:
        if self._redraw_suspended:
            self._redraw_suspended -= 1
        if self._redraw_suspended == 0 and self._render_pending:
            self._render_pending = False
            self._render()

    def insert(
        self,
        parent: str,
        index: Any,
        iid: str,
        values: Tuple[Any, ...],
        tags: Tuple[str, ...] = (),
    ) -> None:
        _parent = parent
        row = {"iid": iid, "values": values, "tags": tags}
        if index == tk.END or index == "end":
            self._rows.append(row)
        else:
            self._rows.insert(int(index), row)
        self._request_render()

    def get_children(self) -> Tuple[str, ...]:
        return tuple(row["iid"] for row in self._rows)

    def delete(self, *items: Any) -> None:
        if len(items) == 1 and items[0] == "all":
            self._rows = []
            self._selected = None
            super().delete("all")
            self._request_render()
            return
        if not items:
            return
        iids = {str(item) for item in items}
        self._rows = [row for row in self._rows if row["iid"] not in iids]
        if self._selected in iids:
            self._selected = None
        self._request_render()

    def selection(self) -> Tuple[str, ...]:
        return (self._selected,) if self._selected else ()

    def selection_set(self, iid: str) -> None:
        if iid in self.get_children():
            self._selected = iid
            self._request_render()

    def identify_row(self, y: int) -> str:
        canvas_y = self.canvasy(y)
        row_index = int((canvas_y - self.HEADER_HEIGHT) // self.ROW_HEIGHT)
        if row_index < 0 or row_index >= len(self._rows):
            return ""
        return str(self._rows[row_index]["iid"])

    def _identify_column(self, x: int) -> Optional[str]:
        canvas_x = self.canvasx(x)
        offset = 0
        for col in self._columns:
            width = self._column_widths[col]
            if offset <= canvas_x < offset + width:
                return col
            offset += width
        return None

    def _on_button_1(self, evt: tk.Event) -> None:
        self.focus_set()
        if self.canvasy(evt.y) < self.HEADER_HEIGHT:
            col = self._identify_column(evt.x)
            command = self._headings.get(col or "", {}).get("command")
            if callable(command):
                command()
            return
        iid = self.identify_row(evt.y)
        if iid:
            self.selection_set(iid)

    def _on_mousewheel(self, evt: tk.Event) -> None:
        if getattr(evt, "num", None) == 4:
            self.yview_scroll(-3, "units")
        elif getattr(evt, "num", None) == 5:
            self.yview_scroll(3, "units")
        else:
            delta = getattr(evt, "delta", 0)
            if delta:
                self.yview_scroll(-3 if delta > 0 else 3, "units")

    def _style_for_tags(self, tags: Tuple[str, ...]) -> Dict[str, Any]:
        style = {
            "background": DARK["panel"],
            "foreground": DARK["fg"],
            "font": self._row_font,
        }
        for tag in tags or ("_default",):
            style.update({k: v for k, v in self._tag_styles.get(tag, {}).items() if v})
        return style

    def _request_render(self) -> None:
        if self._redraw_suspended:
            self._render_pending = True
            return
        self._render()

    def _measure_font(self, font_spec: Any) -> tkfont.Font:
        key = str(font_spec)
        cached = self._font_cache.get(key)
        if cached is not None:
            return cached
        if isinstance(font_spec, tkfont.Font):
            font_obj = font_spec
        else:
            try:
                font_obj = tkfont.Font(font=font_spec)
            except tk.TclError:
                font_obj = tkfont.nametofont("TkDefaultFont")
        self._font_cache[key] = font_obj
        return font_obj

    def _truncate_text(self, text: str, font_spec: Any, max_px: int) -> str:
        if max_px <= 8:
            return ""
        font_obj = self._measure_font(font_spec)
        if font_obj.measure(text) <= max_px:
            return text
        ellipsis = "..."
        if font_obj.measure(ellipsis) > max_px:
            return ""
        lo, hi = 0, len(text)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if font_obj.measure(text[:mid] + ellipsis) <= max_px:
                lo = mid
            else:
                hi = mid - 1
        return text[:lo] + ellipsis

    def _render(self) -> None:
        if not self.winfo_exists():
            return
        super().delete("all")
        total_width = sum(self._column_widths[col] for col in self._columns)
        visible_width = max(total_width, self.winfo_width())

        x = 0
        for col in self._columns:
            width = self._column_widths[col]
            self.create_rectangle(
                x, 0, x + width, self.HEADER_HEIGHT,
                fill=DARK["panel_alt"], outline=DARK["border"],
            )
            self.create_text(
                x + 6, 7, anchor=tk.NW,
                text=self._truncate_text(
                    str(self._headings.get(col, {}).get("text", col)),
                    ("TkDefaultFont", 9, "bold"),
                    max(0, width - 12),
                ),
                fill=DARK["fg_heading"],
                font=("TkDefaultFont", 9, "bold"),
            )
            x += width

        for row_index, row in enumerate(self._rows):
            y = self.HEADER_HEIGHT + row_index * self.ROW_HEIGHT
            tags = row.get("tags") or ()
            style = self._style_for_tags(tags)
            bg = style.get("background", DARK["panel"])
            fg = style.get("foreground", DARK["fg"])
            if row["iid"] == self._selected:
                bg = DARK["select_bg"]
                fg = DARK["select_fg"]
            self.create_rectangle(
                0, y, visible_width, y + self.ROW_HEIGHT,
                fill=bg, outline=DARK["border"],
            )
            x = 0
            values = list(row.get("values") or ())
            for col_index, col in enumerate(self._columns):
                width = self._column_widths[col]
                value = values[col_index] if col_index < len(values) else ""
                font_spec = style.get("font", self._row_font)
                self.create_text(
                    x + 6, y + 7, anchor=tk.NW,
                    text=self._truncate_text(str(value), font_spec, max(0, width - 12)),
                    fill=fg,
                    font=font_spec,
                )
                x += width

        total_height = self.HEADER_HEIGHT + len(self._rows) * self.ROW_HEIGHT
        self.configure(scrollregion=(0, 0, visible_width, max(total_height, self.winfo_height())))


class _TreeRowTooltip:
    """Lightweight hover tooltip for ttk.Treeview rows (T-FEAT-010).

    Tk doesn't ship per-row tooltips for Treeview, so we synthesize one with
    a borderless Toplevel that follows the cursor. We only show the tooltip
    on rows with at least one code-surface conflict; on hover-out / row
    change / scroll we tear it down. Keeping the widget single-instance per
    Treeview means we never accumulate orphan toplevels.

    Provide an `iid_to_text(iid: str) -> Optional[str]` callback to decide
    what to display per row. Return None to suppress the tooltip on that
    row.
    """

    def __init__(self, tree: ttk.Treeview, iid_to_text):
        self.tree = tree
        self.iid_to_text = iid_to_text
        self.tip: Optional[tk.Toplevel] = None
        self.tip_label: Optional[tk.Label] = None
        self.current_iid: Optional[str] = None
        # `after` id for the delayed-show timer so we can cancel on row change.
        self._after_id: Optional[str] = None

        tree.bind("<Motion>", self._on_motion, add="+")
        tree.bind("<Leave>", lambda _e: self._hide(), add="+")
        # Hide on any scroll so the tip doesn't float over stale rows.
        tree.bind("<MouseWheel>", lambda _e: self._hide(), add="+")
        tree.bind("<Button-4>", lambda _e: self._hide(), add="+")
        tree.bind("<Button-5>", lambda _e: self._hide(), add="+")

    def _on_motion(self, evt) -> None:
        try:
            iid = self.tree.identify_row(evt.y)
        except tk.TclError:
            return
        if not iid:
            self._hide()
            return
        if iid == self.current_iid:
            # Same row — just relocate (the cursor moved within the row).
            if self.tip is not None:
                self._move_tip(evt.x_root, evt.y_root)
            return

        self.current_iid = iid
        self._hide()

        text = self.iid_to_text(iid)
        if text is None:
            return

        # Small delay before showing so transient cursor passes don't pop
        # the tip flickering across the screen.
        self._after_id = self.tree.after(
            350,
            lambda x=evt.x_root, y=evt.y_root, t=text: self._show(t, x, y),
        )

    def _show(self, text: str, x_root: int, y_root: int) -> None:
        self._after_id = None
        if self.tip is not None:
            self._hide()
        try:
            tip = tk.Toplevel(self.tree)
        except tk.TclError:
            return
        tip.wm_overrideredirect(True)
        tip.attributes("-topmost", True)
        # Subtle pop above the cursor; "+12" offsets vertically so the tip
        # doesn't sit under the pointer (which would block hover detection).
        tip.geometry(f"+{x_root + 12}+{y_root + 18}")
        # Manual border via wrapper frame because overrideredirect Toplevels
        # have no decoration on most platforms.
        outer = tk.Frame(tip, bg="#d44a4a")
        outer.pack()
        lbl = tk.Label(
            outer, text=text,
            bg="#2a1a1a", fg="#ffd0d0",
            justify=tk.LEFT, anchor=tk.W,
            font=("TkFixedFont", 9),
            padx=8, pady=6,
        )
        lbl.pack(padx=1, pady=1)
        self.tip = tip
        self.tip_label = lbl

    def _move_tip(self, x_root: int, y_root: int) -> None:
        if self.tip is None:
            return
        try:
            self.tip.geometry(f"+{x_root + 12}+{y_root + 18}")
        except tk.TclError:
            self._hide()

    def _hide(self) -> None:
        if self._after_id is not None:
            try:
                self.tree.after_cancel(self._after_id)
            except tk.TclError:
                pass
            self._after_id = None
        if self.tip is not None:
            try:
                self.tip.destroy()
            except tk.TclError:
                pass
            self.tip = None
            self.tip_label = None


class _DialogBase(tk.Toplevel):
    """Shared modal-dialog skeleton: dark-themed, centered on parent, Esc cancels."""

    def __init__(self, parent: tk.Misc, title: str, width: int = 540, height: int = 320):
        super().__init__(parent)
        self.title(title)
        self.configure(bg=DARK["bg"])
        self.transient(parent)
        self.resizable(False, False)
        self.result: Optional[Dict[str, Any]] = None

        # Center on parent
        self.update_idletasks()
        try:
            px = parent.winfo_rootx()
            py = parent.winfo_rooty()
            pw = parent.winfo_width()
            ph = parent.winfo_height()
            x = px + max(0, (pw - width) // 2)
            y = py + max(0, (ph - height) // 3)
            self.geometry(f"{width}x{height}+{x}+{y}")
        except tk.TclError:
            self.geometry(f"{width}x{height}")

        self.bind("<Escape>", lambda _e: self._cancel())
        self.protocol("WM_DELETE_WINDOW", self._cancel)

        # Grab AFTER geometry so the window is visible when modal kicks in.
        try:
            self.grab_set()
        except tk.TclError:
            pass

    def _cancel(self) -> None:
        self.result = None
        self.destroy()


class TransitionDialog(_DialogBase):
    """Confirm a status transition (or claim). Captures agent + free-text reason."""

    def __init__(
        self,
        parent: tk.Misc,
        ticket_id: str,
        current_status: str,
        target_status: str,
        default_agent: Optional[str] = None,
        action_label: str = "Transition",
        fixed_agent: Optional[str] = None,
    ):
        title = f"{action_label}: {ticket_id} → {target_status}"
        super().__init__(parent, title, width=560, height=320)

        body = tk.Frame(self, bg=DARK["bg"], padx=14, pady=12)
        body.pack(fill=tk.BOTH, expand=True)

        # Summary block
        summary_lines = [
            f"Ticket:   {ticket_id}",
            f"Action:   {action_label}",
            f"From:     {current_status}",
            f"To:       {target_status}",
        ]
        for line in summary_lines:
            tk.Label(body, text=line, bg=DARK["bg"], fg=DARK["fg"],
                     anchor=tk.W, font=("TkFixedFont", 10)).pack(
                fill=tk.X, pady=1)

        # Agent row
        agent_row = tk.Frame(body, bg=DARK["bg"])
        agent_row.pack(fill=tk.X, pady=(10, 4))
        tk.Label(agent_row, text="Agent:", bg=DARK["bg"], fg=DARK["fg_dim"],
                 anchor=tk.W, width=10,
                 font=("TkDefaultFont", 9)).pack(side=tk.LEFT)
        _fallback_agent = CLAIMABLE_AGENTS[0] if CLAIMABLE_AGENTS else ""
        self.agent_var = tk.StringVar(
            value=fixed_agent or default_agent or _fallback_agent
        )
        if fixed_agent is not None:
            # Locked: just show the value as a static label.
            tk.Label(agent_row, text=fixed_agent, bg=DARK["bg"],
                     fg=DARK["fg"], font=("TkFixedFont", 10, "bold")).pack(
                side=tk.LEFT)
        else:
            agent_combo = ttk.Combobox(
                agent_row, textvariable=self.agent_var,
                values=list(CLAIMABLE_AGENTS), state="readonly", width=18,
            )
            agent_combo.pack(side=tk.LEFT)

        # Reason
        tk.Label(body, text="Reason (optional):", bg=DARK["bg"],
                 fg=DARK["fg_dim"], anchor=tk.W,
                 font=("TkDefaultFont", 9)).pack(fill=tk.X, pady=(10, 2))
        reason_frame = tk.Frame(body, bg=DARK["bg"])
        reason_frame.pack(fill=tk.X)
        self.reason_text = tk.Text(
            reason_frame, height=4, wrap=tk.WORD,
            bg=DARK["entry_bg"], fg=DARK["entry_fg"],
            insertbackground=DARK["fg"],
            selectbackground=DARK["select_bg"],
            selectforeground=DARK["select_fg"],
            highlightbackground=DARK["border"], highlightthickness=1, bd=0,
            font=("TkDefaultFont", 10),
        )
        self.reason_text.pack(fill=tk.X)
        self.reason_text.focus_set()

        # Buttons
        btn_row = tk.Frame(body, bg=DARK["bg"])
        btn_row.pack(fill=tk.X, pady=(14, 0))
        ttk.Button(btn_row, text="Cancel (Esc)", command=self._cancel).pack(side=tk.RIGHT)
        ttk.Button(btn_row, text=f"{action_label} (Ctrl+Return)",
                   command=self._ok).pack(side=tk.RIGHT, padx=(0, 8))

        self.bind("<Control-Return>", lambda _e: self._ok())
        self.bind("<Control-KP_Enter>", lambda _e: self._ok())

        self._target = target_status
        self._action = action_label

        self.wait_window(self)

    def _ok(self) -> None:
        agent = (self.agent_var.get() or "").strip()
        if not agent:
            messagebox.showerror("Missing agent", "Agent is required.", parent=self)
            return
        reason = self.reason_text.get("1.0", "end").strip()
        self.result = {
            "agent": agent,
            "reason": reason,
            "target": self._target,
            "action": self._action,
        }
        self.destroy()


class CommentDialog(_DialogBase):
    """Capture a comment to attach via `ticket_db.py note`."""

    def __init__(
        self,
        parent: tk.Misc,
        ticket_id: str,
        default_author: Optional[str] = None,
    ):
        super().__init__(parent, f"Add comment: {ticket_id}", width=620, height=460)

        body = tk.Frame(self, bg=DARK["bg"], padx=14, pady=12)
        body.pack(fill=tk.BOTH, expand=True)

        tk.Label(body, text=f"Ticket: {ticket_id}", bg=DARK["bg"],
                 fg=DARK["fg"], anchor=tk.W,
                 font=("TkFixedFont", 10, "bold")).pack(fill=tk.X, pady=(0, 8))

        # Type + author row
        meta_row = tk.Frame(body, bg=DARK["bg"])
        meta_row.pack(fill=tk.X, pady=(0, 6))

        tk.Label(meta_row, text="Type:", bg=DARK["bg"], fg=DARK["fg_dim"],
                 font=("TkDefaultFont", 9)).pack(side=tk.LEFT)
        self.type_var = tk.StringVar(value="note")
        type_combo = ttk.Combobox(meta_row, textvariable=self.type_var,
                                  values=list(COMMENT_TYPES),
                                  state="readonly", width=14)
        type_combo.pack(side=tk.LEFT, padx=(4, 18))

        tk.Label(meta_row, text="Author:", bg=DARK["bg"], fg=DARK["fg_dim"],
                 font=("TkDefaultFont", 9)).pack(side=tk.LEFT)
        self.author_var = tk.StringVar(
            value=default_author or (CLAIMABLE_AGENTS[0] if CLAIMABLE_AGENTS else "")
        )
        author_combo = ttk.Combobox(meta_row, textvariable=self.author_var,
                                    values=list(CLAIMABLE_AGENTS),
                                    width=14)
        author_combo.pack(side=tk.LEFT, padx=(4, 0))

        # Body
        tk.Label(body, text="Body (markdown):", bg=DARK["bg"],
                 fg=DARK["fg_dim"], anchor=tk.W,
                 font=("TkDefaultFont", 9)).pack(fill=tk.X, pady=(10, 2))
        body_frame = tk.Frame(body, bg=DARK["bg"])
        body_frame.pack(fill=tk.BOTH, expand=True)
        self.body_text = tk.Text(
            body_frame, wrap=tk.WORD,
            bg=DARK["entry_bg"], fg=DARK["entry_fg"],
            insertbackground=DARK["fg"],
            selectbackground=DARK["select_bg"],
            selectforeground=DARK["select_fg"],
            highlightbackground=DARK["border"], highlightthickness=1, bd=0,
            font=("TkDefaultFont", 10),
        )
        vsb = ttk.Scrollbar(body_frame, orient="vertical",
                            command=self.body_text.yview)
        self.body_text.configure(yscrollcommand=vsb.set)
        vsb.pack(side=tk.RIGHT, fill=tk.Y)
        self.body_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.body_text.focus_set()

        # Buttons
        btn_row = tk.Frame(body, bg=DARK["bg"])
        btn_row.pack(fill=tk.X, pady=(12, 0))
        ttk.Button(btn_row, text="Cancel (Esc)", command=self._cancel).pack(side=tk.RIGHT)
        ttk.Button(btn_row, text="Submit (Ctrl+Return)",
                   command=self._ok).pack(side=tk.RIGHT, padx=(0, 8))
        self.bind("<Control-Return>", lambda _e: self._ok())
        self.bind("<Control-KP_Enter>", lambda _e: self._ok())

        self.wait_window(self)

    def _ok(self) -> None:
        body = self.body_text.get("1.0", "end").rstrip()
        if not body.strip():
            messagebox.showerror("Empty body", "Comment body is required.", parent=self)
            return
        ctype = (self.type_var.get() or "note").strip()
        author = (self.author_var.get() or "").strip()
        if not author:
            messagebox.showerror("Missing author", "Author is required.", parent=self)
            return
        self.result = {"type": ctype, "author": author, "body": body}
        self.destroy()


# ---------------------------------------------------------------------------
# Main app
# ---------------------------------------------------------------------------


class TicketViewer:
    def __init__(self, root: tk.Tk, db_path: Path):
        self.root = root
        self.db_path = db_path
        self.tickets: List[Dict[str, Any]] = []
        self.filtered: List[Dict[str, Any]] = []
        self.validation_index: Dict[str, Dict[str, Any]] = {}
        self.sort_col: Optional[str] = None
        self.sort_reverse = False
        self.board_mode_on = tk.BooleanVar(value=False)
        self.gantt_mode_on = tk.BooleanVar(value=False)

        # T-FEAT-013: write-back is OPT-IN. Read-only stays the default per
        # the ticket: "Read-only mode remains default." When off, right-click
        # context menus show a single disabled "Enable writes to use" item
        # instead of the transition/claim/comment actions.
        self.writes_enabled = tk.BooleanVar(value=False)
        # Track the last action's brief result so we can surface it in the
        # status bar without yanking a modal.
        self._last_action_msg: Optional[str] = None

        root.title(f"Ticket Viewer - {db_path}")
        root.geometry("1400x900")

        self.style = apply_dark_theme(root)
        self._build_ui()
        self.refresh()

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        # Top bar: refresh + DB indicator
        topbar = ttk.Frame(self.root, padding=(10, 8, 10, 4))
        topbar.pack(side=tk.TOP, fill=tk.X)

        ttk.Button(topbar, text="Refresh", command=self.refresh).pack(side=tk.LEFT)

        ttk.Checkbutton(
            topbar,
            text="Board view",
            variable=self.board_mode_on,
            command=self._on_view_mode_toggle,
        ).pack(side=tk.LEFT, padx=(10, 0))
        ttk.Checkbutton(
            topbar,
            text="Gantt view",
            variable=self.gantt_mode_on,
            command=self._on_gantt_mode_toggle,
        ).pack(side=tk.LEFT, padx=(8, 0))

        # T-FEAT-013: writes are gated behind an explicit toggle. Off by default
        # so accidental right-clicks can never mutate the DB. When toggled on
        # the topbar shows an orange "WRITES ON" indicator so the user is
        # visually aware that mutating actions are available.
        ttk.Checkbutton(
            topbar,
            text="Enable writes",
            variable=self.writes_enabled,
            command=self._on_writes_toggle,
        ).pack(side=tk.LEFT, padx=(10, 0))
        self.writes_indicator = tk.Label(
            topbar, text="", bg=DARK["bg"], fg="#e07b2c",
            font=("TkDefaultFont", 9, "bold"),
        )
        self.writes_indicator.pack(side=tk.LEFT, padx=(4, 0))

        # Auto-refresh: checkbox + interval slider (4-20s)
        ttk.Label(topbar, text="   Auto:", style="Dim.TLabel").pack(side=tk.LEFT)
        self.auto_refresh_on = tk.BooleanVar(value=False)
        ttk.Checkbutton(topbar, variable=self.auto_refresh_on,
                        command=self._on_auto_refresh_toggle).pack(side=tk.LEFT)
        self.auto_refresh_interval = tk.IntVar(value=5)
        self.interval_label = ttk.Label(topbar, text="5s", style="Dim.TLabel", width=4)
        self.interval_label.pack(side=tk.LEFT, padx=(4, 2))
        slider = ttk.Scale(topbar, from_=4, to=20, orient=tk.HORIZONTAL, length=120,
                           variable=self.auto_refresh_interval,
                           command=self._on_interval_change)
        slider.pack(side=tk.LEFT)
        self._auto_refresh_after_id = None

        ttk.Label(topbar, text=f"   DB: {self.db_path.name}",
                  style="Dim.TLabel").pack(side=tk.LEFT)

        # Filter row
        filterbar = ttk.Frame(self.root, padding=(10, 2, 10, 4))
        filterbar.pack(side=tk.TOP, fill=tk.X)

        self.filter_type = tk.StringVar()
        self.filter_status = tk.StringVar()
        self.filter_queue = tk.StringVar()
        self.filter_assignee = tk.StringVar()
        self.filter_label = tk.StringVar()
        self.filter_search = tk.StringVar()

        # Highlighted "Human tests only" quick-filter button. Placed BEFORE the
        # individual filter inputs so it stands out as a primary action and the
        # user can see it without scanning the filter row. Uses a tk.Button
        # (not ttk) so we can paint the background pink directly - ttk styles
        # on this platform/theme are inconsistent for arbitrary colors.
        quick_btn = tk.Button(
            filterbar,
            text="\U0001F9EA Human tests only",
            command=self._quick_filter_human_tests,
            bg=HUMAN_TEST_REVIEW_BG, fg=HUMAN_TEST_REVIEW_FG,
            activebackground="#ff99dd",
            activeforeground=HUMAN_TEST_REVIEW_FG,
            relief="raised", bd=1,
            font=("TkDefaultFont", 9, "bold"),
            padx=8, pady=2,
            cursor="hand2",
        )
        quick_btn.pack(side=tk.LEFT, padx=(0, 12))

        for label, var, width in (
            ("type", self.filter_type, 16),
            ("status", self.filter_status, 16),
            ("queue", self.filter_queue, 16),
            ("assignee", self.filter_assignee, 16),
            ("label", self.filter_label, 22),
            ("search", self.filter_search, 28),
        ):
            ttk.Label(filterbar, text=f"{label}:").pack(side=tk.LEFT, padx=(0, 2))
            entry = ttk.Entry(filterbar, textvariable=var, width=width)
            entry.pack(side=tk.LEFT, padx=(0, 10))
            entry.bind("<Return>", lambda e: self.apply_filters())

        ttk.Button(filterbar, text="Apply", command=self.apply_filters).pack(
            side=tk.LEFT
        )
        ttk.Button(filterbar, text="Clear", command=self.clear_filters).pack(
            side=tk.LEFT, padx=(4, 0)
        )

        # Legend
        legend_frame = ttk.LabelFrame(
            self.root, text="Status legend", padding=(8, 4, 8, 6)
        )
        legend_frame.pack(side=tk.TOP, fill=tk.X, padx=10, pady=(4, 4))
        legend_inner = tk.Frame(legend_frame, bg=DARK["bg"])
        legend_inner.pack(fill=tk.X)
        legend_order = [
            "open", "claimed", "in-progress", "review",
            "blocked", "done", "refuted", "wontfix",
        ]
        for status in legend_order:
            bg, fg = STATUS_COLORS[status]
            extra = " (needs confirmation)" if status == "review" else ""
            chip = tk.Label(
                legend_inner,
                text=f" {status}{extra} ",
                bg=bg, fg=fg,
                padx=6, pady=2,
                relief="flat", borderwidth=0,
                font=("TkDefaultFont", 9, "bold"),
            )
            chip.pack(side=tk.LEFT, padx=3, pady=2)
        tk.Label(
            legend_inner,
            text=f" \u23f0 stale >{STALE_IN_PROGRESS_HOURS}h ",
            bg=STALE_IN_PROGRESS_BG, fg=STALE_IN_PROGRESS_FG,
            padx=6, pady=2,
            relief="flat", borderwidth=0,
            font=("TkDefaultFont", 9, "bold"),
        ).pack(side=tk.LEFT, padx=3, pady=2)

        # Main list view
        self.tree_frame = ttk.Frame(self.root)
        self.tree_frame.pack(side=tk.TOP, fill=tk.BOTH, expand=True, padx=10, pady=(0, 4))

        self.tree = _CanvasTicketTable(
            self.tree_frame, columns=COLUMNS, show="headings", selectmode="browse"
        )
        for col in COLUMNS:
            self.tree.heading(
                col, text=COLUMN_LABELS[col], command=lambda c=col: self.sort_by(c)
            )
            self.tree.column(
                col,
                width=COLUMN_WIDTHS[col],
                anchor=tk.W,
                stretch=(col == "title"),
                minwidth=40,
            )

        # Monospace font for rows; ttk.Treeview only supports per-tag fonts,
        # not per-column - so we use one font for all rows.
        mono = tkfont.nametofont("TkFixedFont").actual()
        self.row_font = tkfont.Font(family=mono["family"], size=10)
        self.search_hit_font = tkfont.Font(
            family=mono["family"], size=10, weight="bold"
        )

        for status, (bg, fg) in STATUS_COLORS.items():
            self.tree.tag_configure(
                status, background=bg, foreground=fg, font=self.row_font
            )
        self.tree.tag_configure(
            "_default", background=DARK["panel"], foreground=DARK["fg"],
            font=self.row_font,
        )
        # Override tag for review-status tickets that ALSO carry the
        # needs-human-test label. Bright pink to scream "highest visibility,
        # user must validate this manually".
        self.tree.tag_configure(
            "needs_human_test_review",
            background=HUMAN_TEST_REVIEW_BG,
            foreground=HUMAN_TEST_REVIEW_FG,
            font=self.row_font,
        )
        self.tree.tag_configure(
            "stale_in_progress",
            background=STALE_IN_PROGRESS_BG,
            foreground=STALE_IN_PROGRESS_FG,
            font=self.row_font,
        )
        self.tree.tag_configure("search_hit", font=self.search_hit_font)

        vsb = ttk.Scrollbar(self.tree_frame, orient="vertical", command=self.tree.yview)
        hsb = ttk.Scrollbar(self.tree_frame, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)

        self.tree.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")
        hsb.grid(row=1, column=0, sticky="ew")
        self.tree_frame.rowconfigure(0, weight=1)
        self.tree_frame.columnconfigure(0, weight=1)

        self.tree.bind("<Double-Button-1>", self._on_row_open)
        self.tree.bind("<Return>", self._on_row_open)
        # T-FEAT-013: right-click → context menu with transition/claim/comment.
        # Button-3 is right-click on X11/Win; Button-2 is right-click on Aqua
        # (macOS). Bind both so the menu works cross-platform without users
        # having to remember the platform-specific chord. Also bind Control-
        # Button-1 since some macOS trackpads emit that as "secondary click"
        # when right-click emulation isn't configured.
        self.tree.bind("<Button-3>", self._on_row_right_click)
        self.tree.bind("<Button-2>", self._on_row_right_click)
        self.tree.bind("<Control-Button-1>", self._on_row_right_click)
        # T-FEAT-010: hover tooltip on rows with a code-surface conflict.
        # The tooltip text is built lazily per-row so we only pay the cost
        # for rows the user actually hovers over.
        self._conflict_tooltip = _TreeRowTooltip(
            self.tree, self._tooltip_text_for_row,
        )

        # Board view. Hidden by default and rendered from the same filtered
        # ticket list as the tree.
        self.board_frame = ttk.Frame(self.root)
        self.board_canvas = tk.Canvas(self.board_frame, bg=DARK["bg"], highlightthickness=0, bd=0)
        self.board_vsb = ttk.Scrollbar(self.board_frame, orient="vertical", command=self.board_canvas.yview)
        self.board_hsb = ttk.Scrollbar(self.board_frame, orient="horizontal", command=self.board_canvas.xview)
        self.board_canvas.configure(
            yscrollcommand=self.board_vsb.set,
            xscrollcommand=self.board_hsb.set,
        )
        self.board_inner = tk.Frame(self.board_canvas, bg=DARK["bg"])
        self.board_window = self.board_canvas.create_window((0, 0), window=self.board_inner, anchor="nw")
        self.board_inner.bind(
            "<Configure>",
            lambda _evt: self.board_canvas.configure(scrollregion=self.board_canvas.bbox("all")),
        )
        self.board_canvas.grid(row=0, column=0, sticky="nsew")
        self.board_vsb.grid(row=0, column=1, sticky="ns")
        self.board_hsb.grid(row=1, column=0, sticky="ew")
        self.board_frame.rowconfigure(0, weight=1)
        self.board_frame.columnconfigure(0, weight=1)

        # Gantt view. Also hidden by default; draws directly on a Canvas.
        self.gantt_frame = ttk.Frame(self.root)
        self.gantt_canvas = tk.Canvas(
            self.gantt_frame, bg=DARK["bg"], highlightthickness=0, bd=0
        )
        self.gantt_vsb = ttk.Scrollbar(
            self.gantt_frame, orient="vertical", command=self.gantt_canvas.yview
        )
        self.gantt_hsb = ttk.Scrollbar(
            self.gantt_frame, orient="horizontal", command=self.gantt_canvas.xview
        )
        self.gantt_canvas.configure(
            yscrollcommand=self.gantt_vsb.set,
            xscrollcommand=self.gantt_hsb.set,
        )
        self.gantt_canvas.grid(row=0, column=0, sticky="nsew")
        self.gantt_vsb.grid(row=0, column=1, sticky="ns")
        self.gantt_hsb.grid(row=1, column=0, sticky="ew")
        self.gantt_frame.rowconfigure(0, weight=1)
        self.gantt_frame.columnconfigure(0, weight=1)

        # Status / count bar
        self.status_var = tk.StringVar(value="loading...")
        status_bar = ttk.Frame(self.root, padding=(10, 4, 10, 8))
        status_bar.pack(side=tk.BOTTOM, fill=tk.X)
        ttk.Label(status_bar, textvariable=self.status_var,
                  anchor=tk.W, style="Dim.TLabel").pack(
            side=tk.LEFT, fill=tk.X, expand=True
        )

    # -------------------------------------------------------- auto-refresh
    def _on_auto_refresh_toggle(self) -> None:
        if self.auto_refresh_on.get():
            self._schedule_auto_refresh()
        else:
            self._cancel_auto_refresh()

    def _on_interval_change(self, _value: str) -> None:
        # Snap slider to integer + update label
        secs = int(self.auto_refresh_interval.get())
        self.interval_label.configure(text=f"{secs}s")
        # Restart timer with new interval if active
        if self.auto_refresh_on.get():
            self._cancel_auto_refresh()
            self._schedule_auto_refresh()

    def _schedule_auto_refresh(self) -> None:
        self._cancel_auto_refresh()
        secs = max(4, int(self.auto_refresh_interval.get()))
        self._auto_refresh_after_id = self.root.after(secs * 1000, self._auto_refresh_tick)

    def _cancel_auto_refresh(self) -> None:
        if self._auto_refresh_after_id is not None:
            self.root.after_cancel(self._auto_refresh_after_id)
            self._auto_refresh_after_id = None

    def _auto_refresh_tick(self) -> None:
        self.refresh()
        if self.auto_refresh_on.get():
            self._schedule_auto_refresh()

    # ----------------------------------------------------------- data ops
    def refresh(self) -> None:
        if not self.db_path.exists():
            self.tickets = []
            self.filtered = []
            self.validation_index = {}
            self._render_current_view()
            self.status_var.set(
                f"No DB at {self.db_path}. Run "
                "`python ticket_db.py import 'tickets/T-*.md'` to populate."
            )
            return
        try:
            conn = open_db_ro(self.db_path)
            global BOARD_AGENTS, CLAIMABLE_AGENTS
            BOARD_AGENTS, CLAIMABLE_AGENTS = load_roster(conn)
            self.tickets = fetch_all_tickets(conn)
            latest_transitions = fetch_latest_transition_map(conn)
            comment_text = fetch_comment_text_map(conn)
            conn.close()
        except Exception as exc:  # noqa: BLE001
            self.tickets = []
            self.filtered = []
            self.validation_index = {}
            self._render_current_view()
            self.status_var.set(f"DB read error: {exc}")
            return

        if not self.tickets:
            self.filtered = []
            self.validation_index = fetch_human_validation_index()
            self._render_current_view()
            self.status_var.set(
                "No tickets loaded. Run "
                "`python ticket_db.py import 'tickets/T-*.md'` to populate."
            )
            return

        # T-FEAT-010: annotate every ticket with the in-progress code-surface
        # conflicts it currently has. Computed in O(N + sum(surfaces)) on the
        # whole ticket set — cheap enough to run on every refresh.
        conflicts_map = compute_code_surface_conflicts(self.tickets)
        self.validation_index = fetch_human_validation_index()
        now_utc = datetime.now(timezone.utc)
        for t in self.tickets:
            t["_conflicts"] = conflicts_map.get(t["id"], [])
            t["_search_blob"] = build_search_blob(t, comment_text.get(t["id"], ""))
            entry = self.validation_index.get(t["id"])
            if should_show_validation_badge(t, entry):
                t["_validation_entry"] = entry
            latest = latest_transitions.get(t["id"])
            if latest is not None:
                t["_latest_transition"] = latest
            hours = stale_in_progress_hours(t, latest, now_utc)
            if hours is not None:
                t["_stale_hours"] = hours

        self.apply_filters()

    def apply_filters(self) -> None:
        t = (self.filter_type.get() or "").strip().lower()
        s = (self.filter_status.get() or "").strip().lower()
        q = (self.filter_queue.get() or "").strip().lower()
        a = (self.filter_assignee.get() or "").strip().lower()
        lab = (self.filter_label.get() or "").strip().lower()
        search = (self.filter_search.get() or "").strip().lower()

        def keep(row: Dict[str, Any]) -> bool:
            row["_search_hit"] = False
            if t and t not in (row.get("type") or "").lower():
                return False
            if s and s not in (row.get("status") or "").lower():
                return False
            if q and q not in (row.get("queue") or "").lower():
                return False
            if a and a not in (row.get("assignee") or "").lower():
                return False
            if lab:
                labels = [str(x).lower() for x in (row.get("labels") or [])]
                if not any(lab in lbl for lbl in labels):
                    return False
            if search:
                blob = row.get("_search_blob") or ""
                if search not in blob:
                    return False
                row["_search_hit"] = True
            return True

        self.filtered = [r for r in self.tickets if keep(r)]
        self._apply_sort()
        self._render_current_view()
        self._update_count()

    def clear_filters(self) -> None:
        self.filter_type.set("")
        self.filter_status.set("")
        self.filter_queue.set("")
        self.filter_assignee.set("")
        self.filter_label.set("")
        self.filter_search.set("")
        self.apply_filters()

    def _quick_filter_human_tests(self) -> None:
        """One-click filter: show only review-status tickets needing manual test.

        Sets label filter to `needs-human-test` and status to `review` so the
        user sees exactly the rows where their attention is required. They can
        broaden by clearing status if they want all human-test tickets.
        """
        self.filter_label.set(HUMAN_TEST_LABEL)
        self.filter_status.set("review")
        self.apply_filters()

    def sort_by(self, col: str) -> None:
        if self.sort_col == col:
            self.sort_reverse = not self.sort_reverse
        else:
            self.sort_col = col
            self.sort_reverse = False
        self._apply_sort()
        self._render_current_view()

    def _apply_sort(self) -> None:
        if self.sort_col is None:
            self.filtered.sort(key=default_sort_key)
        else:
            self.filtered.sort(
                key=column_sort_key(self.sort_col), reverse=self.sort_reverse
            )

    # ---------------------------------------------------------- rendering
    def _on_view_mode_toggle(self) -> None:
        if self.board_mode_on.get():
            self.gantt_mode_on.set(False)
        self._show_selected_view()
        self._render_current_view()

    def _on_gantt_mode_toggle(self) -> None:
        if self.gantt_mode_on.get():
            self.board_mode_on.set(False)
        self._show_selected_view()
        self._render_current_view()

    def _show_selected_view(self) -> None:
        self.tree_frame.pack_forget()
        self.board_frame.pack_forget()
        self.gantt_frame.pack_forget()
        if self.board_mode_on.get():
            self.board_frame.pack(side=tk.TOP, fill=tk.BOTH, expand=True, padx=10, pady=(0, 4))
        elif self.gantt_mode_on.get():
            self.gantt_frame.pack(side=tk.TOP, fill=tk.BOTH, expand=True, padx=10, pady=(0, 4))
        else:
            self.tree_frame.pack(side=tk.TOP, fill=tk.BOTH, expand=True, padx=10, pady=(0, 4))

    def _render_current_view(self) -> None:
        if self.gantt_mode_on.get():
            self._populate_gantt()
        elif self.board_mode_on.get():
            self._populate_board()
        else:
            self._populate_tree()

    def _populate_tree(self) -> None:
        begin_update = getattr(self.tree, "begin_update", None)
        end_update = getattr(self.tree, "end_update", None)
        if callable(begin_update):
            begin_update()
        try:
            self.tree.delete(*self.tree.get_children())
            for t in self.filtered:
                status = t.get("status") or ""
                labels = t.get("labels") or []
                has_human_test = HUMAN_TEST_LABEL in labels
                stale_hours = t.get("_stale_hours")
                # Tag priority: needs_human_test_review (pink override) wins over
                # the plain review tag when both conditions are met.
                if has_human_test and status == "review":
                    tag = "needs_human_test_review"
                elif stale_hours is not None:
                    tag = "stale_in_progress"
                elif status in STATUS_COLORS:
                    tag = status
                else:
                    tag = "_default"
                # For blocked rows, append the blocker chain to the title cell
                # so the user can see "what is this waiting on?" without having
                # to open the detail popup. Limit to 4 IDs to keep it readable.
                row_values = []
                for c in COLUMNS:
                    if c == "test_flag":
                        flags = []
                        if has_human_test:
                            flags.append("\U0001F9EA")
                        if t.get("_validation_entry"):
                            flags.append("\U0001F4CB")
                        if stale_hours is not None:
                            flags.append("\u23f0")
                        if t.get("_search_hit"):
                            flags.append("\U0001F50E")
                        v = "".join(flags)
                    else:
                        v = t.get(c) or ""
                    if c == "title" and status == "blocked":
                        blocked_by = t.get("blocked_by") or []
                        if blocked_by:
                            head = blocked_by[:4]
                            suffix = f"  [blocked by: {', '.join(head)}"
                            if len(blocked_by) > 4:
                                suffix += f", +{len(blocked_by) - 4} more"
                            suffix += "]"
                            v = f"{v}{suffix}"
                    if c == "title" and t.get("_validation_entry"):
                        entry = t["_validation_entry"]
                        suffix = f"  [\U0001F4CB validation queue: line {entry.get('line', '?')}]"
                        v = f"{v}{suffix}"
                    if c == "title" and stale_hours is not None:
                        v = f"{v}  [\u23f0 stale: {format_hours(float(stale_hours))} since transition]"
                    if c == "title" and t.get("_search_hit"):
                        v = f"{v}  [\U0001F50E search hit]"
                    # T-FEAT-010: append a code-surface-conflict suffix on the
                    # title cell. Same shape as the blocked-by suffix so the
                    # eye can scan "[blocked by: ...]" and "[conflict: ...]"
                    # in the same column without learning a new place to look.
                    # `⚠` (U+26A0) is part of the acceptance text — the architect
                    # explicitly specified the symbol on the ticket.
                    if c == "title":
                        conflicts = t.get("_conflicts") or []
                        if conflicts:
                            ids = [oid for oid, _surfaces in conflicts[:4]]
                            suffix = f"  [⚠ conflict: {', '.join(ids)}"
                            if len(conflicts) > 4:
                                suffix += f", +{len(conflicts) - 4} more"
                            suffix += "]"
                            v = f"{v}{suffix}"
                    row_values.append(v)
                tags = (tag, "search_hit") if t.get("_search_hit") else (tag,)
                self.tree.insert(
                    "", tk.END, iid=t["id"], values=tuple(row_values), tags=tags
                )
        finally:
            if callable(end_update):
                end_update()

    def _board_agent_key(self, ticket: Dict[str, Any]) -> Optional[str]:
        queue = (ticket.get("queue") or "").lower()
        assignee = (ticket.get("assignee") or "").lower()
        if queue == "orchestrator-route":
            return "orchestrator-route"
        for _label, key in BOARD_AGENTS:
            if key == "orchestrator-route":
                continue
            if assignee == key or queue.startswith(f"{key}-") or queue == key:
                return key
        return None

    def _populate_board(self) -> None:
        for child in self.board_inner.winfo_children():
            child.destroy()

        buckets: Dict[str, Dict[str, List[Dict[str, Any]]]] = {
            key: {status: [] for status in BOARD_STATUSES}
            for _label, key in BOARD_AGENTS
        }
        for ticket in self.filtered:
            status = ticket.get("status") or ""
            if status not in BOARD_STATUSES:
                continue
            agent_key = self._board_agent_key(ticket)
            if agent_key in buckets:
                buckets[agent_key][status].append(ticket)

        for col_idx, (label, key) in enumerate(BOARD_AGENTS):
            column = tk.Frame(
                self.board_inner,
                bg=DARK["panel"],
                highlightbackground=DARK["border"],
                highlightthickness=1,
                padx=6,
                pady=6,
                width=210,
            )
            column.grid(row=0, column=col_idx, sticky="nsew", padx=(0, 8), pady=(0, 8))
            column.grid_propagate(False)

            tk.Label(
                column,
                text=label,
                bg=DARK["panel_alt"],
                fg=DARK["fg_heading"],
                font=("TkDefaultFont", 10, "bold"),
                anchor=tk.W,
                padx=6,
                pady=4,
            ).pack(fill=tk.X)

            for status in BOARD_STATUSES:
                tickets = buckets[key][status]
                bg, fg = STATUS_COLORS.get(status, (DARK["panel_alt"], DARK["fg"]))
                tk.Label(
                    column,
                    text=f"{status} ({len(tickets)})",
                    bg=bg,
                    fg=fg,
                    font=("TkDefaultFont", 9, "bold"),
                    anchor=tk.W,
                    padx=6,
                    pady=3,
                ).pack(fill=tk.X, pady=(8, 2))
                if not tickets:
                    tk.Label(
                        column,
                        text="empty",
                        bg=DARK["panel"],
                        fg=DARK["fg_dim"],
                        anchor=tk.W,
                        padx=6,
                    ).pack(fill=tk.X)
                    continue
                for ticket in tickets:
                    self._add_board_ticket(column, ticket)

    def _add_board_ticket(self, parent: tk.Widget, ticket: Dict[str, Any]) -> None:
        status = ticket.get("status") or ""
        bg, fg = STATUS_COLORS.get(status, (DARK["panel_alt"], DARK["fg"]))
        title = (ticket.get("title") or "").strip()
        if len(title) > 72:
            title = f"{title[:69]}..."
        text = f"{ticket.get('id')} [{ticket.get('priority')}] {title}"
        # T-FEAT-010: tack on the conflict ids on a second line so the kanban
        # cell remains scannable. Plain ASCII fallback `!! conflict:` because
        # the existing blocker callout in this codebase uses ASCII `!!` (see
        # `_render_blocker_callout`), and the kanban font may not render the
        # U+26A0 glyph consistently across distros.
        conflicts = ticket.get("_conflicts") or []
        if conflicts:
            ids = [oid for oid, _s in conflicts[:3]]
            tail = ", ".join(ids)
            if len(conflicts) > 3:
                tail += f", +{len(conflicts) - 3} more"
            text = f"{text}\n!! conflict: {tail}"
        entry = ticket.get("_validation_entry")
        if entry:
            text = f"{text}\n\U0001F4CB validation queue: line {entry.get('line', '?')}"
        stale_hours = ticket.get("_stale_hours")
        if stale_hours is not None:
            text = f"{text}\n\u23f0 stale: {format_hours(float(stale_hours))} since transition"
        if ticket.get("_search_hit"):
            text = f"{text}\n\U0001F50E search hit"
        row = tk.Label(
            parent,
            text=text,
            bg=STALE_IN_PROGRESS_BG if stale_hours is not None else bg,
            fg=STALE_IN_PROGRESS_FG if stale_hours is not None else fg,
            anchor=tk.W,
            justify=tk.LEFT,
            wraplength=180,
            padx=6,
            pady=4,
            cursor="hand2",
            font=self.row_font,
        )
        row.pack(fill=tk.X, pady=1)
        tid = ticket["id"]
        row.bind("<Button-1>", lambda _evt, t=tid: self.open_detail(t))
        # T-FEAT-013: also expose context menu on the kanban cells. Same
        # bindings as the main tree (Button-3 + Button-2 + Ctrl-click).
        for seq in ("<Button-3>", "<Button-2>", "<Control-Button-1>"):
            row.bind(
                seq,
                lambda e, t=tid: self._show_context_menu(t, e.x_root, e.y_root),
            )

    def _populate_gantt(self) -> None:
        canvas = self.gantt_canvas
        canvas.delete("all")

        tickets = [
            t for t in self.filtered
            if (t.get("status") or "") in ACTIVE_GANTT_STATUSES
        ]
        tickets_by_id = {t["id"]: t for t in tickets}
        all_tickets_by_id = {t["id"]: t for t in self.tickets}
        visible_ids = set(tickets_by_id)
        if not tickets:
            canvas.create_text(
                24, 24, anchor=tk.NW, fill=DARK["fg_dim"],
                text="No active tickets match the current filters.",
                font=("TkDefaultFont", 11, "italic"),
            )
            canvas.configure(scrollregion=canvas.bbox("all"))
            return

        depths = self._gantt_depths(tickets_by_id)
        critical_path = self._critical_path(tickets_by_id)
        critical_ids = set(critical_path)
        bottleneck_id, bottleneck_count = self._gantt_bottleneck(tickets_by_id)
        visible_edges = sum(
            1
            for ticket in tickets
            for blocker in (ticket.get("blocked_by") or [])
            if blocker in visible_ids
        )
        hidden_blockers = sum(
            1
            for ticket in tickets
            for blocker in (ticket.get("blocked_by") or [])
            if blocker not in visible_ids
        )

        ordered = sorted(
            tickets,
            key=lambda t: (
                depths.get(t["id"], 0),
                PRIORITY_ORDER.get(t.get("priority", ""), 99),
                STATUS_ORDER.get(t.get("status", ""), 99),
                t.get("id", ""),
            ),
        )
        positions: Dict[str, Tuple[int, int, int, int]] = {}

        callout = "Critical path: "
        callout += " -> ".join(critical_path) if critical_path else "none"
        if bottleneck_id:
            callout += f"    |    Bottleneck: {bottleneck_id} gates {bottleneck_count}"
        canvas.create_text(
            16, 16, anchor=tk.NW, fill=DARK["fg_heading"],
            text=callout, font=("TkDefaultFont", 11, "bold"),
        )
        canvas.create_text(
            16, 42, anchor=tk.NW, fill=DARK["fg_dim"],
            text=(
                "Arrows point dependency -> blocked ticket. "
                f"Visible edges: {visible_edges}; hidden/filter/satisfied deps: {hidden_blockers}. "
                "Click a bar for full detail."
            ),
            font=("TkDefaultFont", 9),
        )
        canvas.create_text(
            16, 66, anchor=tk.NW, fill=DARK["fg_dim"],
            text="Left rail is authoritative: depends on = blockers; blocks = downstream tickets. X position is dependency depth, not calendar time.",
            font=("TkDefaultFont", 9),
        )

        for depth in sorted(set(depths.values())):
            x = GANTT_LEFT_PAD + depth * GANTT_COL_WIDTH
            canvas.create_line(
                x, GANTT_TOP_PAD - 28,
                x, GANTT_TOP_PAD + len(ordered) * GANTT_ROW_HEIGHT,
                fill=DARK["border"], dash=(2, 4),
            )
            canvas.create_text(
                x, GANTT_TOP_PAD - 48, anchor=tk.NW, fill=DARK["fg_dim"],
                text=f"depth {depth}", font=("TkDefaultFont", 8),
            )

        for row_idx, ticket in enumerate(ordered):
            tid = ticket["id"]
            y = GANTT_TOP_PAD + row_idx * GANTT_ROW_HEIGHT
            depth = depths.get(tid, 0)
            x = GANTT_LEFT_PAD + depth * GANTT_COL_WIDTH
            x2 = x + GANTT_BAR_WIDTH
            y2 = y + GANTT_BAR_HEIGHT
            positions[tid] = (x, y, x2, y2)

            depends_text = self._gantt_dep_label(
                ticket.get("blocked_by") or [], all_tickets_by_id, visible_ids
            )
            blocks_text = self._gantt_dep_label(
                ticket.get("blocks") or [], all_tickets_by_id, visible_ids
            )
            canvas.create_text(
                16, y + 2, anchor=tk.NW, fill=DARK["fg_dim"],
                text=(
                    f"{ticket.get('queue') or '-'} / {ticket.get('assignee') or '-'}\n"
                    f"depends on: {depends_text}\n"
                    f"blocks:     {blocks_text}"
                ),
                font=("TkFixedFont", 8),
            )

            status = ticket.get("status") or ""
            bg, fg = STATUS_COLORS.get(status, (DARK["panel_alt"], DARK["fg"]))
            is_stale = ticket.get("_stale_hours") is not None
            outline = (
                STALE_IN_PROGRESS_BG if is_stale
                else "#ff66cc" if tid == bottleneck_id
                else "#ffffff" if tid in critical_ids
                else DARK["border"]
            )
            width = 3 if is_stale or tid in critical_ids or tid == bottleneck_id else 1
            tag = f"gantt_ticket_{tid}"
            canvas.create_rectangle(
                x, y, x2, y2,
                fill=bg, outline=outline, width=width,
                tags=(tag, "gantt_ticket"),
            )
            title = (ticket.get("title") or "").strip()
            if len(title) > 46:
                title = f"{title[:43]}..."
            label = f"{tid} [{ticket.get('priority')}] {title}"
            if ticket.get("_validation_entry"):
                label = f"{label}  \U0001F4CB"
            if ticket.get("_stale_hours") is not None:
                label = f"{label}  \u23f0"
            if ticket.get("_search_hit"):
                label = f"{label}  \U0001F50E"
            canvas.create_text(
                x + 8, y + 7, anchor=tk.NW, fill=fg,
                text=label, font=("TkFixedFont", 9),
                tags=(tag, "gantt_ticket"),
            )
            canvas.tag_bind(tag, "<Button-1>", lambda _evt, ticket_id=tid: self.open_detail(ticket_id))
            for seq in ("<Button-3>", "<Button-2>", "<Control-Button-1>"):
                canvas.tag_bind(
                    tag,
                    seq,
                    lambda e, ticket_id=tid: self._show_context_menu(ticket_id, e.x_root, e.y_root),
                )

        critical_edges = set(zip(critical_path, critical_path[1:]))
        for ticket in ordered:
            to_id = ticket["id"]
            for from_id in ticket.get("blocked_by") or []:
                if from_id in positions and to_id in positions:
                    self._draw_gantt_arrow(
                        canvas,
                        positions[from_id],
                        positions[to_id],
                        critical=(from_id, to_id) in critical_edges,
                    )
        try:
            canvas.tag_lower("gantt_edge", "gantt_ticket")
        except tk.TclError:
            pass

        bbox = canvas.bbox("all")
        if bbox:
            canvas.configure(scrollregion=(0, 0, bbox[2] + 40, bbox[3] + 40))

    def _gantt_depths(self, tickets_by_id: Dict[str, Dict[str, Any]]) -> Dict[str, int]:
        memo: Dict[str, int] = {}
        visiting: Set[str] = set()

        def depth(tid: str) -> int:
            if tid in memo:
                return memo[tid]
            if tid in visiting:
                return 0
            visiting.add(tid)
            blockers = [
                blocker for blocker in (tickets_by_id[tid].get("blocked_by") or [])
                if blocker in tickets_by_id
            ]
            value = max((depth(blocker) + 1 for blocker in blockers), default=0)
            visiting.remove(tid)
            memo[tid] = value
            return value

        for tid in tickets_by_id:
            depth(tid)
        return memo

    def _critical_path(self, tickets_by_id: Dict[str, Dict[str, Any]]) -> List[str]:
        p0_ids = {
            tid for tid, ticket in tickets_by_id.items()
            if ticket.get("priority") == "P0"
        }
        memo: Dict[str, List[str]] = {}
        visiting: Set[str] = set()

        def best_from(tid: str) -> List[str]:
            if tid in memo:
                return memo[tid]
            if tid in visiting:
                return [tid]
            visiting.add(tid)
            successors = [
                child for child in (tickets_by_id[tid].get("blocks") or [])
                if child in p0_ids
            ]
            best = [tid]
            for child in successors:
                candidate = [tid] + best_from(child)
                if len(candidate) > len(best):
                    best = candidate
            visiting.remove(tid)
            memo[tid] = best
            return best

        best_path: List[str] = []
        for tid in sorted(p0_ids):
            candidate = best_from(tid)
            if len(candidate) > len(best_path):
                best_path = candidate
        return best_path

    def _gantt_bottleneck(self, tickets_by_id: Dict[str, Dict[str, Any]]) -> Tuple[Optional[str], int]:
        candidates = [
            tid for tid, ticket in tickets_by_id.items()
            if (ticket.get("status") or "") in {"claimed", "in-progress"}
        ]
        best_id: Optional[str] = None
        best_count = 0
        for tid in candidates:
            seen: Set[str] = set()
            stack = list(tickets_by_id[tid].get("blocks") or [])
            while stack:
                child = stack.pop()
                if child in seen or child not in tickets_by_id:
                    continue
                seen.add(child)
                stack.extend(tickets_by_id[child].get("blocks") or [])
            if len(seen) > best_count:
                best_id = tid
                best_count = len(seen)
        return best_id, best_count

    @staticmethod
    def _gantt_dep_label(
        dep_ids: List[str],
        all_tickets_by_id: Dict[str, Dict[str, Any]],
        visible_ids: Set[str],
        limit: int = 3,
    ) -> str:
        if not dep_ids:
            return "-"
        parts = []
        for dep_id in dep_ids[:limit]:
            if dep_id in visible_ids:
                parts.append(dep_id)
                continue
            dep = all_tickets_by_id.get(dep_id)
            status = dep.get("status") if dep else "hidden"
            parts.append(f"{dep_id}({status})")
        if len(dep_ids) > limit:
            parts.append(f"+{len(dep_ids) - limit}")
        return ", ".join(parts)

    @staticmethod
    def _draw_gantt_arrow(
        canvas: tk.Canvas,
        from_box: Tuple[int, int, int, int],
        to_box: Tuple[int, int, int, int],
        critical: bool,
    ) -> None:
        x1, y1, x2, y2 = from_box
        tx1, ty1, _tx2, ty2 = to_box
        start_x = x2
        start_y = (y1 + y2) // 2
        end_x = tx1
        end_y = (ty1 + ty2) // 2
        color = "#ffcc66" if critical else "#b7c0cc"
        width = 3 if critical else 2
        mid_x = start_x + max((end_x - start_x) // 2, 28)
        canvas.create_line(
            start_x, start_y, mid_x, start_y, mid_x, end_y, end_x, end_y,
            fill=color, width=width, arrow=tk.LAST, smooth=False,
            tags=("gantt_edge",),
        )

    def _update_count(self) -> None:
        by_status: Dict[str, int] = {}
        human_test_count = 0
        validation_count = 0
        stale_count = 0
        search_hit_count = 0
        for t in self.filtered:
            s = t.get("status") or "?"
            by_status[s] = by_status.get(s, 0) + 1
            if HUMAN_TEST_LABEL in (t.get("labels") or []):
                human_test_count += 1
            if t.get("_validation_entry"):
                validation_count += 1
            if t.get("_stale_hours") is not None:
                stale_count += 1
            if t.get("_search_hit"):
                search_hit_count += 1
        review = by_status.get("review", 0)
        parts = [f"Total: {len(self.filtered)}"]
        parts.append(f"Review (needs confirmation): {review}")
        for s in ("in-progress", "open", "claimed", "blocked",
                  "done", "refuted", "wontfix"):
            if by_status.get(s, 0):
                parts.append(f"{s.capitalize()}: {by_status[s]}")
        parts.append(f"\U0001F9EA Needs human test: {human_test_count}")
        parts.append(f"\U0001F4CB Validation queue: {validation_count}")
        parts.append(f"\u23f0 Stale: {stale_count}")
        if (self.filter_search.get() or "").strip():
            parts.append(f"\U0001F50E Search hits: {search_hit_count}")
        self.status_var.set(" | ".join(parts))

    # -------------------------------------------------------- detail popup
    def _on_row_open(self, _evt) -> None:
        sel = self.tree.selection()
        if not sel:
            return
        tid = sel[0]
        self.open_detail(tid)

    def open_detail(self, tid: str) -> None:
        ticket = next((t for t in self.tickets if t["id"] == tid), None)
        if not ticket:
            messagebox.showerror("Not found", f"Ticket {tid} not in current data set.")
            return
        DetailWindow(
            self.root,
            self.db_path,
            tid,
            initial_ticket=ticket,
            writes_enabled=self.writes_enabled,
            on_change=self._on_action_committed,
            run_action=self._invoke_action,
        )

    # ----------------------------------------------------------- writes ops
    def _on_writes_toggle(self) -> None:
        if self.writes_enabled.get():
            self.writes_indicator.configure(text="WRITES ON")
        else:
            self.writes_indicator.configure(text="")

    def _ticket_by_id(self, tid: str) -> Optional[Dict[str, Any]]:
        return next((t for t in self.tickets if t["id"] == tid), None)

    def _tooltip_text_for_row(self, iid: str) -> Optional[str]:
        """Build the hover-tooltip body for a tree row."""
        ticket = self._ticket_by_id(iid)
        if ticket is None:
            return None
        conflicts = ticket.get("_conflicts") or []
        stale_hours = ticket.get("_stale_hours")
        if not conflicts and stale_hours is None:
            return None
        lines = []
        if conflicts:
            lines.append(f"⚠ code-surface conflict ({len(conflicts)}):")
            for other_id, surfaces in conflicts:
                lines.append(f"  {other_id} [in-progress]")
                for s in surfaces:
                    lines.append(f"    · {s}")
            lines.append("")
            lines.append("(transitioning this to in-progress would be rejected)")
        if stale_hours is not None:
            if lines:
                lines.append("")
            latest = ticket.get("_latest_transition") or {}
            timestamp = latest.get("timestamp") or "unknown"
            lines.append("\u23f0 stale in-progress ticket")
            lines.append(
                f"  {format_hours(float(stale_hours))} since latest status transition"
            )
            lines.append(f"  latest transition: {timestamp}")
        return "\n".join(lines)

    def _on_row_right_click(self, evt) -> None:
        """Open context menu on the row under the cursor.

        Selects the row first so the user has visual confirmation of which
        ticket the menu's actions will target. If no row is under the
        cursor, no menu is shown.
        """
        try:
            iid = self.tree.identify_row(evt.y)
        except tk.TclError:
            return
        if not iid:
            return
        self.tree.selection_set(iid)
        self.tree.focus(iid)
        self._show_context_menu(iid, evt.x_root, evt.y_root)

    def _show_context_menu(self, tid: str, x_root: int, y_root: int) -> None:
        ticket = self._ticket_by_id(tid)
        if ticket is None:
            return
        menu = self._build_context_menu(ticket)
        try:
            menu.tk_popup(x_root, y_root)
        finally:
            # Tk best-practice: release grab so the menu doesn't trap focus
            # on platforms where tk_popup leaves it held.
            menu.grab_release()

    def _build_context_menu(self, ticket: Dict[str, Any]) -> tk.Menu:
        tid = ticket["id"]
        current_status = (ticket.get("status") or "").strip()
        menu = tk.Menu(self.root, tearoff=0)

        # Header label (disabled, just for context)
        menu.add_command(
            label=f"{tid}  ({current_status})", state=tk.DISABLED,
        )
        menu.add_separator()

        if not self.writes_enabled.get():
            menu.add_command(
                label="Writes are disabled — toggle 'Enable writes' to use",
                state=tk.DISABLED,
            )
            return menu

        # Transition submenu — every status, server-side enforces lifecycle.
        # Skip the current status; transitioning to self is a no-op the CLI
        # rejects anyway.
        trans_menu = tk.Menu(menu, tearoff=0)
        for status in ALL_STATUSES_ORDERED:
            if status == current_status:
                continue
            trans_menu.add_command(
                label=f"→ {status}",
                command=lambda s=status, t=tid: self._action_transition(t, s),
            )
        menu.add_cascade(label="Transition to...", menu=trans_menu)

        # Claim-as submenu — sets assignee implicitly when transitioning
        # `open` → `claimed` per the CLI's auto-set rule. For non-`open`
        # tickets we still allow re-claiming because tools/ticket_db.py's
        # claimed-state lifecycle accepts repeat transitions with a new
        # agent (orchestrator uses this to reassign).
        claim_menu = tk.Menu(menu, tearoff=0)
        for agent in CLAIMABLE_AGENTS:
            claim_menu.add_command(
                label=f"Claim as {agent}",
                command=lambda a=agent, t=tid: self._action_claim(t, a),
            )
        menu.add_cascade(label="Claim as...", menu=claim_menu)

        menu.add_separator()
        menu.add_command(
            label="Add comment...",
            command=lambda t=tid: self._action_comment(t),
        )
        menu.add_command(
            label="Open detail (Enter / dbl-click)",
            command=lambda t=tid: self.open_detail(t),
        )
        return menu

    def _invoke_action(self, args: List[str]) -> Tuple[int, str, str]:
        """Indirect run_ticket_cli call so DetailWindow can route through the
        same instance + share the post-action refresh hook."""
        return run_ticket_cli(args)

    def _on_action_committed(self) -> None:
        """Hook invoked after a successful CLI mutation. Refresh + bookkeeping."""
        self.refresh()
        if self._last_action_msg:
            current = self.status_var.get()
            tag = f"  |  last action: {self._last_action_msg}"
            self.status_var.set(current + tag)
            self._last_action_msg = None

    def _confirm(self, summary: str) -> bool:
        return messagebox.askokcancel(
            "Confirm action", summary, parent=self.root,
            icon=messagebox.WARNING,
        )

    def _show_cli_result(
        self, rc: int, stdout: str, stderr: str, success_msg: str
    ) -> bool:
        """Pop a dialog summarising the CLI exit. Returns True on success."""
        if rc == 0:
            # Display first line of stdout in the success dialog for context
            # (the CLI prints `T-X-Y: from → to` style summaries).
            first_line = (stdout.splitlines() or [""])[0].strip()
            detail = f"\n\n{first_line}" if first_line else ""
            messagebox.showinfo(
                "Success", f"{success_msg}{detail}", parent=self.root,
            )
            self._last_action_msg = success_msg
            return True

        # Failure: show stderr if present, else stdout, else generic.
        err = (stderr or stdout or "(no output)").strip()
        # Keep error dialog scannable — clip to 2500 chars; the full message
        # is also printed to stderr (visible if the viewer was launched from
        # a terminal).
        clipped = err[:2500] + (" […truncated]" if len(err) > 2500 else "")
        print(f"[ticket_viewer] CLI rc={rc}:\n{err}", file=sys.stderr)
        messagebox.showerror(
            "CLI command failed",
            f"ticket_db.py returned exit code {rc}.\n\n{clipped}",
            parent=self.root,
        )
        return False

    def _action_transition(self, tid: str, target: str) -> None:
        ticket = self._ticket_by_id(tid)
        if ticket is None:
            return
        current = (ticket.get("status") or "").strip()
        dlg = TransitionDialog(
            self.root, tid, current, target,
            default_agent=ticket.get("assignee"),
            action_label="Transition",
        )
        if dlg.result is None:
            return
        summary = (
            f"Transition {tid}\n"
            f"  {current} → {target}\n"
            f"  agent: {dlg.result['agent']}\n\n"
            f"This calls `ticket_db.py transition` and writes to the DB. "
            f"The lifecycle + conflict + blocked-by rules are enforced server-side; "
            f"invalid transitions will be rejected."
        )
        if not self._confirm(summary):
            return
        args = [
            "transition", tid, target,
            f"--agent={dlg.result['agent']}",
        ]
        if dlg.result.get("reason"):
            args.append(f"--reason={dlg.result['reason']}")
        rc, out, err = run_ticket_cli(args)
        if self._show_cli_result(
            rc, out, err,
            f"{tid}: {current} → {target}",
        ):
            self._on_action_committed()

    def _action_claim(self, tid: str, agent: str) -> None:
        ticket = self._ticket_by_id(tid)
        if ticket is None:
            return
        current = (ticket.get("status") or "").strip()
        # Claiming is just `transition <tid> claimed --agent=<x>`. The CLI's
        # `claimed → claimed` self-transition is rejected, but for `open` and
        # other states this is the canonical claim flow per v3.8 broadcast.
        target = "claimed"
        # Lock the agent field in the confirm dialog — the user already chose
        # an agent by picking that submenu item; don't make them re-pick.
        dlg = TransitionDialog(
            self.root, tid, current, target,
            fixed_agent=agent,
            action_label="Claim",
        )
        if dlg.result is None:
            return
        summary = (
            f"Claim {tid} as {agent}\n"
            f"  {current} → {target}\n\n"
            f"Calls `ticket_db.py transition {tid} claimed --agent={agent}`. "
            f"If the ticket was unassigned, assignee will be set to {agent} "
            f"automatically by the CLI."
        )
        if not self._confirm(summary):
            return
        args = [
            "transition", tid, target,
            f"--agent={agent}",
        ]
        if dlg.result.get("reason"):
            args.append(f"--reason={dlg.result['reason']}")
        rc, out, err = run_ticket_cli(args)
        if self._show_cli_result(rc, out, err, f"{tid}: claimed by {agent}"):
            self._on_action_committed()

    def _action_comment(self, tid: str) -> None:
        ticket = self._ticket_by_id(tid)
        if ticket is None:
            return
        dlg = CommentDialog(self.root, tid, default_author=None)
        if dlg.result is None:
            return
        summary = (
            f"Add comment to {tid}\n"
            f"  type:   {dlg.result['type']}\n"
            f"  author: {dlg.result['author']}\n"
            f"  body:   {len(dlg.result['body'])} chars\n\n"
            f"Calls `ticket_db.py note` and appends to the comment timeline. "
            f"Comments are append-only — there's no edit/delete from the UI."
        )
        if not self._confirm(summary):
            return
        # Comment body goes through a temp file because the CLI's `--body=`
        # flag accepts a path. Inline string would still work via shell
        # quoting but a file keeps multi-line bodies + odd chars (backticks,
        # quotes) safe from shell-quoting accidents — even though subprocess
        # doesn't shell-evaluate, ticket_db.py's argparse passes the path to
        # `Path.read_text` directly.
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".md", delete=False, encoding="utf-8",
        ) as fh:
            fh.write(dlg.result["body"])
            tmp_path = fh.name
        try:
            args = [
                "note", tid,
                f"--type={dlg.result['type']}",
                f"--author={dlg.result['author']}",
                f"--body={tmp_path}",
            ]
            rc, out, err = run_ticket_cli(args)
            success = self._show_cli_result(
                rc, out, err,
                f"{tid}: {dlg.result['type']} comment added",
            )
            if success:
                self._on_action_committed()
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


# ---------------------------------------------------------------------------
# Detail popup
# ---------------------------------------------------------------------------


class DetailWindow(tk.Toplevel):
    """Full ticket viewer popup. Re-queries the DB on open and on Ctrl+R."""

    def __init__(
        self,
        parent: tk.Misc,
        db_path: Path,
        tid: str,
        initial_ticket: Optional[Dict[str, Any]] = None,
        writes_enabled: Optional[tk.BooleanVar] = None,
        on_change: Optional[Any] = None,
        run_action: Optional[Any] = None,
    ):
        super().__init__(parent)
        self.db_path = db_path
        self.tid = tid
        # T-FEAT-013: optional write hooks. When None we degrade gracefully
        # (popup remains read-only — matches legacy behaviour).
        self.writes_enabled = writes_enabled
        self._on_change = on_change
        self._run_action = run_action

        self.title(f"{tid}")
        self.geometry("1100x800")
        self.configure(bg=DARK["bg"])

        # IMPORTANT layout order: pack the bottom button bar FIRST so that
        # when `outer` (below) is packed with expand=True it carves out the
        # leftover space ABOVE the bottom bar. If outer was packed first it
        # consumed the entire cavity and the bottom bar got squeezed.
        btnbar = tk.Frame(self, bg=DARK["bg"])
        btnbar.pack(side=tk.BOTTOM, fill=tk.X, padx=8, pady=(0, 8))
        ttk.Button(btnbar, text="Close (Esc)", command=self.destroy).pack(side=tk.RIGHT)
        ttk.Button(btnbar, text="Refresh (Ctrl+R)", command=self.reload).pack(
            side=tk.RIGHT, padx=(0, 6)
        )
        # T-FEAT-013: action buttons. The first three are gated visually by
        # the writes_enabled var — they remain mounted but disabled when
        # writes are off so the user discovers the feature and learns about
        # the toggle. Each opens the same dialog flow as the right-click
        # menu and calls back into the parent viewer's action runner.
        self._action_buttons: List[ttk.Button] = []
        if self.writes_enabled is not None and self._run_action is not None:
            for label, cmd in (
                ("Transition...", self._open_transition_picker),
                ("Claim...",      self._open_claim_picker),
                ("Add comment...", self._open_comment),
            ):
                btn = ttk.Button(btnbar, text=label, command=cmd)
                btn.pack(side=tk.LEFT, padx=(0, 6))
                self._action_buttons.append(btn)
            self._sync_action_button_state()
            # React to the topbar toggle in real time.
            try:
                self.writes_enabled.trace_add("write", self._on_writes_var_change)
            except AttributeError:
                # Python 3.7 fallback (we target 3.8+ but be safe).
                self.writes_enabled.trace("w", lambda *_a: self._sync_action_button_state())

        # Scrollable canvas so the entire ticket fits regardless of length.
        self.outer = tk.Frame(self, bg=DARK["bg"])
        self.outer.pack(side=tk.TOP, fill=tk.BOTH, expand=True)

        self.canvas = tk.Canvas(self.outer, bg=DARK["bg"], highlightthickness=0,
                                bd=0)
        self.vsb = ttk.Scrollbar(self.outer, orient="vertical",
                                 command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.vsb.set)
        self.vsb.pack(side=tk.RIGHT, fill=tk.Y)
        self.canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        # `self.body` is the scrollable inner frame. We give the canvas window
        # an explicit initial width so children render at full width on the
        # FIRST paint - before `_on_canvas_configure` has had a chance to fire
        # with the realized canvas width. Without this, the initial Configure
        # event would sometimes arrive with width=1 (canvas not yet realized)
        # and clip every child widget to a single pixel column - manifesting
        # to the user as a completely empty detail popup.
        self.body = tk.Frame(self.canvas, bg=DARK["bg"])
        self.body_window = self.canvas.create_window(
            (0, 0), window=self.body, anchor="nw", width=1080
        )
        self.body.bind("<Configure>", self._on_body_configure)
        self.canvas.bind("<Configure>", self._on_canvas_configure)
        # Wheel scrolling on the canvas itself.
        self.canvas.bind_all("<MouseWheel>", self._on_mousewheel)
        self.canvas.bind_all("<Button-4>", self._on_mousewheel)
        self.canvas.bind_all("<Button-5>", self._on_mousewheel)

        # Keybindings
        self.bind("<Escape>", lambda e: self.destroy())
        self.bind("<Control-r>", lambda e: self.reload())
        self.bind("<Control-R>", lambda e: self.reload())

        # Initial render
        self._render_with_ticket(initial_ticket)

        # Clean up the global wheel binding when window closes.
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    # ----- scrolling helpers
    def _on_body_configure(self, _evt) -> None:
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def _on_canvas_configure(self, evt) -> None:
        # Make the inner frame match canvas width so widgets wrap.
        # Guard against the spurious "width=1" Configure event that fires
        # before the canvas has been mapped to its real size - if we set the
        # body_window width to 1 every child clips to a single pixel column
        # and the popup looks empty to the user.
        if evt.width > 16:
            self.canvas.itemconfig(self.body_window, width=evt.width)

    def _on_mousewheel(self, evt) -> None:
        # Only scroll if pointer is over this window.
        try:
            w = self.winfo_containing(evt.x_root, evt.y_root)
        except tk.TclError:
            return
        if w is None or self._is_ancestor(w, self) is False:
            return
        if evt.num == 4:
            self.canvas.yview_scroll(-3, "units")
        elif evt.num == 5:
            self.canvas.yview_scroll(3, "units")
        else:
            delta = -1 * int(evt.delta / 120) if evt.delta else 0
            if delta:
                self.canvas.yview_scroll(delta * 3, "units")

    @staticmethod
    def _is_ancestor(widget: tk.Misc, ancestor: tk.Misc) -> bool:
        w: Optional[tk.Misc] = widget
        while w is not None:
            if w is ancestor:
                return True
            w = getattr(w, "master", None)
        return False

    def _on_close(self) -> None:
        try:
            self.canvas.unbind_all("<MouseWheel>")
            self.canvas.unbind_all("<Button-4>")
            self.canvas.unbind_all("<Button-5>")
        except tk.TclError:
            pass
        self.destroy()

    # ---- T-FEAT-013 write actions (gated on writes_enabled) ----
    def _sync_action_button_state(self) -> None:
        if not self._action_buttons or self.writes_enabled is None:
            return
        state = tk.NORMAL if self.writes_enabled.get() else tk.DISABLED
        for btn in self._action_buttons:
            btn.configure(state=state)

    def _on_writes_var_change(self, *_args: Any) -> None:
        self._sync_action_button_state()

    def _current_ticket(self) -> Optional[Dict[str, Any]]:
        try:
            conn = open_db_ro(self.db_path)
            t = fetch_ticket(conn, self.tid)
            conn.close()
            return t
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("DB error", f"Could not re-read ticket: {exc}",
                                 parent=self)
            return None

    def _writes_check(self) -> bool:
        if self.writes_enabled is None or not self.writes_enabled.get():
            messagebox.showinfo(
                "Writes disabled",
                "Toggle 'Enable writes' in the main window to use this action.",
                parent=self,
            )
            return False
        if self._run_action is None:
            messagebox.showerror(
                "No action runner",
                "DetailWindow was opened without a CLI runner; writes unavailable.",
                parent=self,
            )
            return False
        return True

    def _ask_target_status(self, current_status: str) -> Optional[str]:
        """Cheap pick-list using a custom Toplevel with one option per status.

        Could be inlined as a Combobox in the TransitionDialog itself, but
        keeping the picker separate mirrors the right-click submenu shape
        and lets the user back out cheaply before the bigger reason dialog.
        """
        picker = _DialogBase(self, f"Pick target status — {self.tid}",
                             width=360, height=380)
        body = tk.Frame(picker, bg=DARK["bg"], padx=14, pady=12)
        body.pack(fill=tk.BOTH, expand=True)
        tk.Label(body, text=f"Current: {current_status}", bg=DARK["bg"],
                 fg=DARK["fg_dim"], anchor=tk.W,
                 font=("TkFixedFont", 10)).pack(fill=tk.X, pady=(0, 8))
        tk.Label(body, text="Transition to:", bg=DARK["bg"], fg=DARK["fg"],
                 anchor=tk.W, font=("TkDefaultFont", 10, "bold")).pack(
            fill=tk.X, pady=(0, 4))
        for status in ALL_STATUSES_ORDERED:
            if status == current_status:
                continue
            ttk.Button(
                body, text=f"→ {status}",
                command=lambda s=status: (
                    picker.__setattr__("result", s),
                    picker.destroy(),
                ),
            ).pack(fill=tk.X, pady=2)
        ttk.Button(body, text="Cancel (Esc)", command=picker._cancel).pack(
            fill=tk.X, pady=(10, 0))
        picker.wait_window(picker)
        return picker.result if isinstance(picker.result, str) else None

    def _open_transition_picker(self) -> None:
        if not self._writes_check():
            return
        ticket = self._current_ticket()
        if ticket is None:
            return
        current = (ticket.get("status") or "").strip()
        target = self._ask_target_status(current)
        if target is None:
            return
        dlg = TransitionDialog(
            self, self.tid, current, target,
            default_agent=ticket.get("assignee"),
            action_label="Transition",
        )
        if dlg.result is None:
            return
        confirm = messagebox.askokcancel(
            "Confirm transition",
            f"{self.tid}: {current} → {target}\n"
            f"agent: {dlg.result['agent']}\n\n"
            f"Apply this transition? Conflict + blocked-by + lifecycle "
            f"rules are enforced server-side; invalid moves will be rejected.",
            icon=messagebox.WARNING, parent=self,
        )
        if not confirm:
            return
        args = ["transition", self.tid, target, f"--agent={dlg.result['agent']}"]
        if dlg.result.get("reason"):
            args.append(f"--reason={dlg.result['reason']}")
        self._invoke_and_report(args, f"{self.tid}: {current} → {target}")

    def _open_claim_picker(self) -> None:
        if not self._writes_check():
            return
        ticket = self._current_ticket()
        if ticket is None:
            return
        current = (ticket.get("status") or "").strip()
        # Quick agent picker — small dialog with one button per agent.
        picker = _DialogBase(self, f"Claim {self.tid} as...",
                             width=360, height=320)
        body = tk.Frame(picker, bg=DARK["bg"], padx=14, pady=12)
        body.pack(fill=tk.BOTH, expand=True)
        tk.Label(body, text=f"Current assignee: {ticket.get('assignee') or '(unassigned)'}",
                 bg=DARK["bg"], fg=DARK["fg_dim"], anchor=tk.W,
                 font=("TkFixedFont", 10)).pack(fill=tk.X, pady=(0, 8))
        for agent in CLAIMABLE_AGENTS:
            ttk.Button(
                body, text=f"Claim as {agent}",
                command=lambda a=agent: (
                    picker.__setattr__("result", a),
                    picker.destroy(),
                ),
            ).pack(fill=tk.X, pady=2)
        ttk.Button(body, text="Cancel (Esc)", command=picker._cancel).pack(
            fill=tk.X, pady=(10, 0))
        picker.wait_window(picker)
        agent = picker.result if isinstance(picker.result, str) else None
        if not agent:
            return
        dlg = TransitionDialog(
            self, self.tid, current, "claimed",
            fixed_agent=agent, action_label="Claim",
        )
        if dlg.result is None:
            return
        confirm = messagebox.askokcancel(
            "Confirm claim",
            f"Claim {self.tid} as {agent}\n"
            f"  {current} → claimed\n\n"
            f"If unassigned, CLI auto-sets assignee={agent}.",
            icon=messagebox.WARNING, parent=self,
        )
        if not confirm:
            return
        args = ["transition", self.tid, "claimed", f"--agent={agent}"]
        if dlg.result.get("reason"):
            args.append(f"--reason={dlg.result['reason']}")
        self._invoke_and_report(args, f"{self.tid}: claimed by {agent}")

    def _open_comment(self) -> None:
        if not self._writes_check():
            return
        dlg = CommentDialog(self, self.tid, default_author=None)
        if dlg.result is None:
            return
        confirm = messagebox.askokcancel(
            "Confirm comment",
            f"Append {dlg.result['type']} comment to {self.tid}\n"
            f"  author: {dlg.result['author']}\n"
            f"  body:   {len(dlg.result['body'])} chars\n\n"
            f"Comments are append-only.",
            icon=messagebox.WARNING, parent=self,
        )
        if not confirm:
            return
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".md", delete=False, encoding="utf-8",
        ) as fh:
            fh.write(dlg.result["body"])
            tmp_path = fh.name
        try:
            args = [
                "note", self.tid,
                f"--type={dlg.result['type']}",
                f"--author={dlg.result['author']}",
                f"--body={tmp_path}",
            ]
            self._invoke_and_report(
                args, f"{self.tid}: {dlg.result['type']} comment added",
            )
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

    def _invoke_and_report(self, args: List[str], success_msg: str) -> None:
        rc, out, err = self._run_action(args)
        if rc == 0:
            first_line = (out.splitlines() or [""])[0].strip()
            detail = f"\n\n{first_line}" if first_line else ""
            messagebox.showinfo("Success", f"{success_msg}{detail}", parent=self)
            if callable(self._on_change):
                self._on_change()
            self.reload()
        else:
            err_text = (err or out or "(no output)").strip()
            clipped = err_text[:2500] + (
                " […truncated]" if len(err_text) > 2500 else ""
            )
            print(f"[ticket_viewer/detail] CLI rc={rc}:\n{err_text}",
                  file=sys.stderr)
            messagebox.showerror(
                "CLI command failed",
                f"ticket_db.py returned exit code {rc}.\n\n{clipped}",
                parent=self,
            )

    # ----- data
    def reload(self) -> None:
        self._render_with_ticket(None)

    def _render_with_ticket(self, ticket: Optional[Dict[str, Any]]) -> None:
        # Clear body
        for child in self.body.winfo_children():
            child.destroy()

        transitions: List[Dict[str, Any]] = []
        comments: List[Dict[str, Any]] = []
        dep_status: Dict[str, str] = {}
        try:
            conn = open_db_ro(self.db_path)
            if ticket is None:
                ticket = fetch_ticket(conn, self.tid)
            if ticket is not None:
                transitions = fetch_transitions(conn, self.tid)
                comments = fetch_comments(conn, self.tid)
                dep_ids = list(set(
                    (ticket.get("blocked_by") or []) + (ticket.get("blocks") or [])
                ))
                dep_status = fetch_status_map(conn, dep_ids)
            conn.close()
        except Exception as exc:  # noqa: BLE001
            self._render_error(f"DB read error: {exc}")
            return

        if ticket is None:
            self._render_error(f"Ticket {self.tid} not found in DB.")
            return

        self.title(f"{ticket['id']} - {ticket.get('title', '')}")

        # Each section is wrapped so a single render failure doesn't kill the
        # rest of the popup. If a section crashes we surface the traceback as
        # a tiny inline error label and continue.
        # T-FEAT-010: compute conflicts inline. The detail popup re-queries
        # the DB on every reload, so the conflict info shown here always
        # reflects current in-progress state, not a stale snapshot from the
        # main-view refresh.
        all_tickets: List[Dict[str, Any]] = []
        try:
            conn2 = open_db_ro(self.db_path)
            all_tickets = fetch_all_tickets(conn2)
            conn2.close()
        except Exception:  # noqa: BLE001
            all_tickets = []
        conflicts_map = compute_code_surface_conflicts(all_tickets) if all_tickets else {}
        my_conflicts = conflicts_map.get(self.tid, [])

        sections = [
            ("header",            lambda: self._render_header(ticket)),
            # Human-test callout runs RIGHT after the header (before metadata)
            # so any ticket flagged for manual validation screams its intent
            # at the user the moment they open the popup.
            ("human_test_callout", lambda: self._render_human_test_callout(ticket)),
            # Blocker callout runs right after the header so a `blocked`
            # ticket immediately answers "WHY is this blocked?" without the
            # user having to scroll past metadata + acceptance + body.
            ("blocker_callout",   lambda: self._render_blocker_callout(ticket, dep_status)),
            # T-FEAT-010 conflict callout: same prominent placement as the
            # blocker callout because hitting an in-progress conflict is the
            # other major reason a transition gets rejected by the CLI.
            ("conflict_callout",  lambda: self._render_conflict_callout(my_conflicts)),
            ("metadata",          lambda: self._render_metadata(ticket)),
            ("acceptance",        lambda: self._render_acceptance(ticket)),
            ("body",              lambda: self._render_body(ticket)),
            ("dependencies",      lambda: self._render_dependencies(ticket, dep_status)),
            ("code_surface",      lambda: self._render_code_surface(ticket)),
            ("labels",            lambda: self._render_labels(ticket)),
            ("commits",           lambda: self._render_commits(ticket)),
            ("transitions",       lambda: self._render_transitions(transitions)),
            ("comments",          lambda: self._render_comments(comments)),
            ("referenced_paths",  lambda: self._render_referenced_paths(ticket)),
        ]
        for name, fn in sections:
            try:
                fn()
            except Exception as exc:  # noqa: BLE001
                tb = traceback.format_exc()
                print(f"[ticket_viewer] section '{name}' failed: {exc}\n{tb}",
                      file=sys.stderr)
                tk.Label(
                    self.body,
                    text=f"[section '{name}' failed to render: {exc}]",
                    bg=DARK["bg"], fg="#ff6666", anchor=tk.W,
                    font=("TkDefaultFont", 9, "italic"),
                    padx=12, pady=2,
                ).pack(fill=tk.X)

        # Force a geometry pass so requested sizes propagate up to the canvas
        # window, then explicitly recompute scrollregion. Otherwise the canvas
        # may keep a stale (empty) scrollregion until the first user input.
        try:
            self.body.update_idletasks()
            self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        except tk.TclError:
            pass

        # Scroll to top.
        self.canvas.yview_moveto(0.0)

    # ----- copy-friendly read-only helpers
    @staticmethod
    def _make_text_readonly_copyable(widget: tk.Text) -> None:
        """Make a tk.Text widget read-only while preserving selection + copy.

        Standard `state=DISABLED` blocks BOTH editing AND selection — users
        can't copy from the popup. Instead we keep `state=NORMAL` and bind
        `<KeyPress>` to swallow any key that would mutate the buffer, while
        letting copy/select-all (Ctrl+C / Ctrl+A / Ctrl+Insert) and pure
        navigation keys (arrows, home/end, page up/down) through. We also
        reset the modified flag on every spurious `<<Modified>>` event so the
        buffer can never drift.
        """
        # Ctrl mask bit on X11 / win32 is 0x4; on Aqua tk reports Cmd as
        # state 0x8 but also synthesises Control as 0x4 for Ctrl chords.
        _NAV_KEYS = {
            "Left", "Right", "Up", "Down",
            "Home", "End", "Prior", "Next",
            "Shift_L", "Shift_R", "Control_L", "Control_R",
            "Meta_L", "Meta_R", "Alt_L", "Alt_R",
        }

        def block(evt: tk.Event) -> Optional[str]:
            # Allow Ctrl+C (copy), Ctrl+A (select-all), Ctrl+Insert (copy).
            if (evt.state & 0x4) and evt.keysym.lower() in ("c", "a", "insert"):
                return None
            # Allow pure navigation / modifier keys.
            if evt.keysym in _NAV_KEYS:
                return None
            return "break"

        widget.bind("<KeyPress>", block)
        # Prevent paste via middle-click on X11 (which would also mutate).
        widget.bind("<Button-2>", lambda e: "break")
        # If something else still slips through, snap the modified flag
        # back to clean so we don't accumulate dirty state.
        widget.bind(
            "<<Modified>>",
            lambda e: widget.edit_modified(False),
        )

    def _render_error(self, msg: str) -> None:
        for child in self.body.winfo_children():
            child.destroy()
        tk.Label(self.body, text=msg, bg=DARK["bg"], fg="#ff6666",
                 font=("TkDefaultFont", 11, "bold"),
                 padx=12, pady=12).pack(anchor=tk.W)

    # ----- section builders
    def _section_title(self, text: str) -> None:
        sep = tk.Frame(self.body, bg=DARK["border"], height=1)
        sep.pack(fill=tk.X, padx=12, pady=(12, 0))
        # NOTE: tk.Label's widget-level `pady` option requires a single screen
        # distance (int / str). Passing a 2-tuple here triggers
        # `TclError: bad screen distance "6 2"` because Tk stringifies the
        # tuple with a space. Use single ints on the widget and put any
        # (top, bottom) split on `.pack()` instead.
        lbl = tk.Label(self.body, text=text, bg=DARK["bg"],
                       fg=DARK["fg_heading"],
                       font=("TkDefaultFont", 11, "bold"),
                       anchor=tk.W, padx=12, pady=2)
        lbl.pack(fill=tk.X, pady=(6, 0))

    def _render_header(self, t: Dict[str, Any]) -> None:
        status = (t.get("status") or "").strip()
        bg, fg = STATUS_COLORS.get(status, (DARK["panel_alt"], DARK["fg"]))

        header = tk.Frame(self.body, bg=DARK["panel_alt"], padx=12, pady=10)
        header.pack(fill=tk.X)

        row1 = tk.Frame(header, bg=DARK["panel_alt"])
        row1.pack(fill=tk.X)

        # Ticket ID (monospace, bold)
        tk.Label(row1, text=t["id"], bg=DARK["panel_alt"], fg=DARK["fg"],
                 font=("TkFixedFont", 13, "bold")).pack(side=tk.LEFT)

        # Priority pill
        prio = t.get("priority") or "?"
        tk.Label(row1, text=f" {prio} ", bg="#3c3c3c", fg=DARK["fg"],
                 padx=6, pady=1,
                 font=("TkDefaultFont", 9, "bold")).pack(side=tk.LEFT, padx=(8, 0))

        # Status badge
        tk.Label(row1, text=f" {status.upper()} ", bg=bg, fg=fg,
                 padx=8, pady=2,
                 font=("TkDefaultFont", 10, "bold")).pack(side=tk.LEFT, padx=(8, 0))

        # Type pill
        ttype = t.get("type") or "?"
        tk.Label(row1, text=f" {ttype} ", bg="#3c3c3c", fg=DARK["fg_dim"],
                 padx=6, pady=1,
                 font=("TkDefaultFont", 9)).pack(side=tk.LEFT, padx=(8, 0))

        # Title (wraps)
        tk.Label(header, text=t.get("title", ""), bg=DARK["panel_alt"],
                 fg=DARK["fg"], font=("TkDefaultFont", 12, "bold"),
                 wraplength=1000, justify=tk.LEFT, anchor=tk.W).pack(
            fill=tk.X, pady=(8, 0))

    def _render_metadata(self, t: Dict[str, Any]) -> None:
        self._section_title("Metadata")
        grid = tk.Frame(self.body, bg=DARK["bg"])
        grid.pack(fill=tk.X, padx=12, pady=(0, 4))

        fields = [
            ("Type", t.get("type")),
            ("Priority", t.get("priority")),
            ("Status", t.get("status")),
            ("Queue", t.get("queue")),
            ("Assignee", t.get("assignee")),
            ("Created by", t.get("created_by")),
            ("Created at", t.get("created_at")),
            ("Updated at", t.get("updated_at")),
            ("Parent", t.get("parent_id")),
            ("Closeout ref", t.get("closeout_ref")),
        ]

        # 2-column grid: each row is (key, value, key, value).
        # Values rendered as readonly tk.Entry so they are selectable +
        # copyable (Labels in Tk are not selectable). The Entry is styled to
        # blend into the dark theme (flat border, panel bg).
        for i, (k, v) in enumerate(fields):
            row = i // 2
            col = (i % 2) * 2
            tk.Label(grid, text=f"{k}:", bg=DARK["bg"], fg=DARK["fg_dim"],
                     anchor=tk.E, width=14,
                     font=("TkDefaultFont", 9)).grid(
                row=row, column=col, sticky="e", padx=(0, 4), pady=1)
            value_str = str(v) if v else "-"
            value_var = tk.StringVar(value=value_str)
            entry = tk.Entry(
                grid, textvariable=value_var,
                bg=DARK["bg"], fg=DARK["fg"],
                disabledbackground=DARK["bg"],
                disabledforeground=DARK["fg"],
                readonlybackground=DARK["bg"],
                highlightthickness=0, bd=0,
                relief="flat",
                font=("TkFixedFont", 9),
                width=max(12, len(value_str) + 2),
            )
            entry.configure(state="readonly")
            entry.grid(
                row=row, column=col + 1, sticky="w", padx=(0, 24), pady=1)
            # Keep the StringVar alive on the widget so it isn't GC'd.
            entry._value_var = value_var  # type: ignore[attr-defined]

    def _render_acceptance(self, t: Dict[str, Any]) -> None:
        accept = (t.get("acceptance_md") or "").strip()
        if not accept:
            return
        self._section_title("Acceptance criteria")
        box = tk.Frame(self.body, bg=DARK["panel"],
                       highlightbackground=DARK["border"],
                       highlightthickness=1)
        box.pack(fill=tk.X, padx=12, pady=(0, 4))
        # Render as a copyable Text widget rather than a Label so users can
        # select + copy acceptance criteria (e.g. to paste into a closeout).
        line_count = accept.count("\n") + 1
        height = max(3, min(20, line_count + 1))
        txt = tk.Text(box, wrap=tk.WORD, height=height,
                      bg=DARK["panel"], fg=DARK["fg"],
                      insertbackground=DARK["fg"],
                      selectbackground=DARK["select_bg"],
                      selectforeground=DARK["select_fg"],
                      highlightthickness=0, bd=0,
                      font=("TkDefaultFont", 10), padx=10, pady=8)
        txt.pack(fill=tk.X)
        txt.insert("1.0", accept)
        self._make_text_readonly_copyable(txt)

    def _render_body(self, t: Dict[str, Any]) -> None:
        body = (t.get("body_md") or "").strip()
        if not body:
            return
        self._section_title("Body")
        line_count = body.count("\n") + 1
        # Dynamic height: between 8 and 30 lines.
        height = max(8, min(30, line_count + 1))
        frame = tk.Frame(self.body, bg=DARK["bg"])
        frame.pack(fill=tk.X, padx=12, pady=(0, 4))
        text = tk.Text(frame, wrap=tk.WORD, height=height,
                       bg=DARK["panel"], fg=DARK["fg"],
                       insertbackground=DARK["fg"],
                       selectbackground=DARK["select_bg"],
                       selectforeground=DARK["select_fg"],
                       highlightbackground=DARK["border"],
                       highlightthickness=1, bd=0,
                       font=("TkDefaultFont", 10), padx=8, pady=6)
        vsb = ttk.Scrollbar(frame, orient="vertical", command=text.yview)
        text.configure(yscrollcommand=vsb.set)
        vsb.pack(side=tk.RIGHT, fill=tk.Y)
        text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        text.insert("1.0", body)
        # Read-only BUT selectable + copyable. `state=DISABLED` kills both
        # editing and selection on most Tk builds, which prevents users from
        # copying any body text out of the popup. The helper binds key events
        # to swallow mutations while keeping Ctrl+C / Ctrl+A working.
        self._make_text_readonly_copyable(text)

    def _render_human_test_callout(self, t: Dict[str, Any]) -> None:
        """Callout for manual validation tickets and validation-doc entries."""
        labels = t.get("labels") or []
        has_human_test = HUMAN_TEST_LABEL in labels
        entry = fetch_human_validation_index().get(t["id"])
        has_validation_entry = should_show_validation_badge(t, entry)
        if not has_human_test and not has_validation_entry:
            return

        BORDER = HUMAN_TEST_REVIEW_BG  # bright pink/magenta
        INNER_BG = "#3a1430"            # deep magenta background
        FG = "#ffd6f0"                  # light pink text

        outer = tk.Frame(self.body, bg=BORDER)
        outer.pack(fill=tk.X, padx=12, pady=(8, 4))
        inner = tk.Frame(outer, bg=INNER_BG)
        inner.pack(fill=tk.X, padx=2, pady=2)

        header = tk.Frame(inner, bg=INNER_BG)
        header.pack(fill=tk.X, padx=10, pady=(8, 2))

        header_text = "\U0001F4CB IN VALIDATION QUEUE"
        if has_human_test and not has_validation_entry:
            header_text = "\U0001F9EA NEEDS HUMAN TESTING"
        elif has_human_test:
            header_text = "\U0001F4CB IN VALIDATION QUEUE  \U0001F9EA NEEDS HUMAN TESTING"
        tk.Label(
            header,
            text=header_text,
            bg=INNER_BG, fg=BORDER,
            font=("TkDefaultFont", 12, "bold"),
            anchor=tk.W,
        ).pack(side=tk.LEFT)

        if has_validation_entry and entry is not None:
            ttk.Button(
                header,
                text="Open HUMAN_VALIDATION.md",
                command=lambda e=entry: self._open_validation_doc(e),
            ).pack(side=tk.RIGHT)

        lines = []
        if has_validation_entry and entry is not None:
            lines.append(
                f"HUMAN_VALIDATION.md line {entry.get('line', '?')}: "
                f"{entry.get('heading', t['id'])}"
            )
        if has_human_test:
            lines.append(
                "Run `./run.sh` and validate the user-visible behavior against "
                "the acceptance criteria below."
            )
        elif has_validation_entry:
            lines.append("This ticket has an active validation handoff entry.")

        tk.Label(
            inner,
            text="\n".join(lines),
            bg=INNER_BG, fg=FG,
            font=("TkDefaultFont", 10),
            anchor=tk.W, justify=tk.LEFT,
            wraplength=1000,
            padx=10, pady=(0, 8),
        ).pack(fill=tk.X)

    def _open_validation_doc(self, entry: Dict[str, Any]) -> None:
        path = Path(entry.get("path") or HUMAN_VALIDATION_PATH)
        line_no = int(entry.get("line") or 1)
        if not path.exists():
            messagebox.showerror(
                "Missing validation doc",
                f"Could not find {path}",
                parent=self,
            )
            return

        commands: List[List[str]] = []
        editor = os.environ.get("VISUAL") or os.environ.get("EDITOR")
        if editor:
            try:
                parts = shlex.split(editor)
            except ValueError:
                parts = [editor]
            if parts:
                commands.append([*parts, f"+{line_no}", str(path)])
        commands.append(["code", "-g", f"{path}:{line_no}"])
        if sys.platform == "darwin":
            commands.append(["open", str(path)])
        elif os.name == "nt":
            commands.append(["cmd", "/c", "start", "", str(path)])
        else:
            commands.append(["xdg-open", str(path)])

        errors = []
        for cmd in commands:
            try:
                subprocess.Popen(cmd)
                return
            except (FileNotFoundError, OSError) as exc:
                errors.append(f"{cmd[0]}: {exc}")

        messagebox.showerror(
            "Could not open validation doc",
            f"Could not open {path} at line {line_no}.\n\n" + "\n".join(errors[-3:]),
            parent=self,
        )

    def _render_blocker_callout(
        self, t: Dict[str, Any], dep_status: Dict[str, str]
    ) -> None:
        """High-visibility callout right after the header for blocked tickets.

        Renders nothing unless `status == 'blocked'` AND the ticket has at
        least one `blocked_by` dependency. When it does render, each blocker
        gets its current status badge so the reader can see at a glance
        whether the chain is just waiting on review (yellow) versus stuck on
        an unclaimed `open` ticket (gray) versus actively progressing.
        """
        status = (t.get("status") or "").strip()
        blocked_by = t.get("blocked_by") or []
        if status != "blocked" or not blocked_by:
            return

        # Bright orange/red callout box so it's impossible to miss against
        # the dark theme.
        CALLOUT_BG = "#5a2020"
        CALLOUT_BORDER = "#e07b2c"
        CALLOUT_FG = "#ffd9a8"

        outer = tk.Frame(self.body, bg=CALLOUT_BORDER)
        outer.pack(fill=tk.X, padx=12, pady=(8, 4))
        inner = tk.Frame(outer, bg=CALLOUT_BG)
        inner.pack(fill=tk.X, padx=2, pady=2)

        header_row = tk.Frame(inner, bg=CALLOUT_BG)
        header_row.pack(fill=tk.X, padx=10, pady=(8, 4))
        # ASCII warning marker - the CLAUDE.md guidance bans emoji unless
        # explicitly requested, so use plain text.
        tk.Label(header_row, text="!! BLOCKED on:",
                 bg=CALLOUT_BG, fg=CALLOUT_FG,
                 font=("TkDefaultFont", 11, "bold")).pack(side=tk.LEFT)

        chips_row = tk.Frame(inner, bg=CALLOUT_BG)
        chips_row.pack(fill=tk.X, padx=10, pady=(0, 8))
        for dep_id in blocked_by:
            st = dep_status.get(dep_id, "")
            bg, fg = STATUS_COLORS.get(st, (DARK["panel_alt"], DARK["fg"]))
            chip = tk.Frame(chips_row, bg=CALLOUT_BG)
            chip.pack(side=tk.LEFT, padx=(0, 8), pady=2)
            tk.Label(chip, text=f" {dep_id} ", bg=DARK["panel_alt"],
                     fg=DARK["fg"], font=("TkFixedFont", 10, "bold"),
                     padx=6, pady=2).pack(side=tk.LEFT)
            tk.Label(chip, text=f" {st or '?'} ", bg=bg, fg=fg,
                     font=("TkDefaultFont", 9, "bold"),
                     padx=6, pady=2).pack(side=tk.LEFT)

        # Hint line: explain what the status colors imply.
        hint = (
            "(badge color = current status of blocker: yellow=review awaiting "
            "confirmation, gray=open/unclaimed, blue=in-progress, green=done)"
        )
        tk.Label(inner, text=hint, bg=CALLOUT_BG, fg=CALLOUT_FG,
                 anchor=tk.W, justify=tk.LEFT,
                 font=("TkDefaultFont", 8, "italic"),
                 wraplength=1000,
                 padx=10, pady=0).pack(fill=tk.X, pady=(0, 8))

    def _render_conflict_callout(
        self, conflicts: List[Tuple[str, List[str]]]
    ) -> None:
        """High-vis callout listing every in-progress ticket whose code surface
        overlaps this one.

        T-FEAT-010: equivalent of `python3 ticket_db.py conflicts` for this
        ticket, surfaced in the popup. Each conflicting ticket renders as a
        chip with the overlapping surface paths spelled out so the user can
        see exactly which file(s) are contested.
        """
        if not conflicts:
            return

        # Same warm/orange palette family as the blocker callout but more
        # saturated red to signal "this would be REJECTED if you tried to
        # claim this ticket right now".
        CALLOUT_BG = "#5a2424"
        CALLOUT_BORDER = "#d44a4a"
        CALLOUT_FG = "#ffd0d0"

        outer = tk.Frame(self.body, bg=CALLOUT_BORDER)
        outer.pack(fill=tk.X, padx=12, pady=(8, 4))
        inner = tk.Frame(outer, bg=CALLOUT_BG)
        inner.pack(fill=tk.X, padx=2, pady=2)

        header_row = tk.Frame(inner, bg=CALLOUT_BG)
        header_row.pack(fill=tk.X, padx=10, pady=(8, 4))
        tk.Label(header_row, text="!! CODE-SURFACE CONFLICT",
                 bg=CALLOUT_BG, fg=CALLOUT_FG,
                 font=("TkDefaultFont", 11, "bold")).pack(side=tk.LEFT)
        tk.Label(
            header_row,
            text=f"  ({len(conflicts)} in-progress overlap"
                 f"{'s' if len(conflicts) != 1 else ''})",
            bg=CALLOUT_BG, fg=CALLOUT_FG,
            font=("TkDefaultFont", 9, "italic"),
        ).pack(side=tk.LEFT)

        # One row per conflicting in-progress ticket. Chip-style id badge +
        # bullet-list of shared paths underneath. Keeping the layout flat
        # rather than nested avoids the tk.Frame-nesting depth growing too
        # deep when there are many conflicts.
        for other_id, surfaces in conflicts:
            chip_row = tk.Frame(inner, bg=CALLOUT_BG)
            chip_row.pack(fill=tk.X, padx=10, pady=(2, 0))
            tk.Label(chip_row, text=f" {other_id} ", bg=DARK["panel_alt"],
                     fg=DARK["fg"], font=("TkFixedFont", 10, "bold"),
                     padx=6, pady=2).pack(side=tk.LEFT)
            tk.Label(chip_row, text=" in-progress ",
                     bg=STATUS_COLORS["in-progress"][0],
                     fg=STATUS_COLORS["in-progress"][1],
                     font=("TkDefaultFont", 9, "bold"),
                     padx=6, pady=2).pack(side=tk.LEFT, padx=(4, 0))

            for path in surfaces:
                tk.Label(
                    inner, text=f"        · {path}",
                    bg=CALLOUT_BG, fg=CALLOUT_FG,
                    anchor=tk.W, font=("TkFixedFont", 9),
                    padx=10, pady=0,
                ).pack(fill=tk.X)

        hint = (
            "(claiming this ticket via `transition <id> in-progress` would be "
            "rejected server-side until each conflicting ticket above leaves "
            "in-progress)"
        )
        tk.Label(inner, text=hint, bg=CALLOUT_BG, fg=CALLOUT_FG,
                 anchor=tk.W, justify=tk.LEFT,
                 font=("TkDefaultFont", 8, "italic"),
                 wraplength=1000,
                 padx=10, pady=0).pack(fill=tk.X, pady=(6, 8))

    def _render_dependencies(
        self, t: Dict[str, Any], dep_status: Dict[str, str]
    ) -> None:
        blocked_by = t.get("blocked_by") or []
        blocks = t.get("blocks") or []
        if not blocked_by and not blocks:
            return
        self._section_title("Dependencies")
        wrap = tk.Frame(self.body, bg=DARK["bg"])
        wrap.pack(fill=tk.X, padx=12, pady=(0, 4))

        def render_dep_list(parent: tk.Misc, label: str, ids: List[str]) -> None:
            tk.Label(parent, text=label, bg=DARK["bg"], fg=DARK["fg_dim"],
                     anchor=tk.W, font=("TkDefaultFont", 9, "bold")).pack(
                fill=tk.X, pady=(4, 2))
            if not ids:
                tk.Label(parent, text="  (none)", bg=DARK["bg"],
                         fg=DARK["fg_dim"], anchor=tk.W,
                         font=("TkDefaultFont", 9, "italic")).pack(
                    fill=tk.X, padx=(8, 0))
                return
            row = tk.Frame(parent, bg=DARK["bg"])
            row.pack(fill=tk.X, padx=(8, 0))
            for dep_id in ids:
                st = dep_status.get(dep_id, "")
                bg, fg = STATUS_COLORS.get(st, (DARK["panel_alt"], DARK["fg"]))
                chip = tk.Frame(row, bg=DARK["panel_alt"])
                chip.pack(side=tk.LEFT, padx=(0, 6), pady=2)
                tk.Label(chip, text=f" {dep_id} ", bg=DARK["panel_alt"],
                         fg=DARK["fg"],
                         font=("TkFixedFont", 9, "bold"),
                         padx=4, pady=1).pack(side=tk.LEFT)
                tk.Label(chip, text=f" {st or '?'} ", bg=bg, fg=fg,
                         font=("TkDefaultFont", 9, "bold"),
                         padx=6, pady=1).pack(side=tk.LEFT)

        render_dep_list(wrap, "Blocked by (this waits on):", blocked_by)
        render_dep_list(wrap, "Blocks (these wait on this):", blocks)

    def _render_code_surface(self, t: Dict[str, Any]) -> None:
        paths = t.get("code_surface") or []
        if not paths:
            return
        self._section_title("Code surfaces")
        wrap = tk.Frame(self.body, bg=DARK["bg"])
        wrap.pack(fill=tk.X, padx=12, pady=(0, 4))
        for p in paths:
            tk.Label(wrap, text=f"  - {p}", bg=DARK["bg"], fg=DARK["fg"],
                     anchor=tk.W, font=("TkFixedFont", 9)).pack(fill=tk.X)

    def _render_labels(self, t: Dict[str, Any]) -> None:
        labels = t.get("labels") or []
        if not labels:
            return
        self._section_title("Labels")
        wrap = tk.Frame(self.body, bg=DARK["bg"])
        wrap.pack(fill=tk.X, padx=12, pady=(0, 4))
        row = tk.Frame(wrap, bg=DARK["bg"])
        row.pack(fill=tk.X, padx=(8, 0))
        for label in labels:
            tk.Label(row, text=f" {label} ", bg=DARK["panel_alt"],
                     fg=DARK["fg"], padx=6, pady=1,
                     font=("TkDefaultFont", 9)).pack(side=tk.LEFT, padx=(0, 4))

    def _render_commits(self, t: Dict[str, Any]) -> None:
        commits = t.get("commits") or []
        if not commits:
            return
        self._section_title("Commits")
        wrap = tk.Frame(self.body, bg=DARK["bg"])
        wrap.pack(fill=tk.X, padx=12, pady=(0, 4))
        for sha in commits:
            short = (sha or "")[:7]
            full = sha or ""
            chip = tk.Label(
                wrap, text=f"  {short}  ({full})", bg=DARK["bg"],
                fg=DARK["fg"], anchor=tk.W, font=("TkFixedFont", 9),
                cursor="hand2",
            )
            chip.pack(fill=tk.X)
            # Click or right-click to copy full SHA to clipboard.
            def copy_sha(_evt, s=full) -> None:
                try:
                    self.clipboard_clear()
                    self.clipboard_append(s)
                except tk.TclError:
                    pass
            chip.bind("<Button-1>", copy_sha)
            chip.bind("<Button-3>", copy_sha)

    def _render_transitions(self, transitions: List[Dict[str, Any]]) -> None:
        if not transitions:
            return
        self._section_title(f"Transitions ({len(transitions)})")
        frame = tk.Frame(self.body, bg=DARK["panel"],
                         highlightbackground=DARK["border"],
                         highlightthickness=1)
        frame.pack(fill=tk.X, padx=12, pady=(0, 4))
        for tr in transitions:
            ts = tr.get("timestamp") or "?"
            fr = tr.get("from_status") or "(init)"
            to = tr.get("to_status") or "?"
            agent = tr.get("agent") or "?"
            reason = (tr.get("reason") or "").strip()
            line = f"{ts}  {fr} -> {to}   agent={agent}"
            if reason:
                line += f'   reason="{reason}"'
            tk.Label(frame, text=line, bg=DARK["panel"], fg=DARK["fg"],
                     anchor=tk.W, justify=tk.LEFT,
                     font=("TkFixedFont", 9), padx=8, pady=2,
                     wraplength=1020).pack(fill=tk.X)

    def _render_comments(self, comments: List[Dict[str, Any]]) -> None:
        if not comments:
            return
        self._section_title(f"Comments ({len(comments)})")
        for c in comments:
            ts = c.get("timestamp") or "?"
            ctype = c.get("type") or "?"
            author = c.get("author") or "?"
            body = (c.get("body_md") or "").strip()

            wrap = tk.Frame(self.body, bg=DARK["panel"],
                            highlightbackground=DARK["border"],
                            highlightthickness=1)
            wrap.pack(fill=tk.X, padx=12, pady=(0, 6))

            head = tk.Frame(wrap, bg=DARK["panel"])
            head.pack(fill=tk.X, padx=8, pady=(6, 2))
            tk.Label(head, text=ts, bg=DARK["panel"], fg=DARK["fg_dim"],
                     font=("TkFixedFont", 9)).pack(side=tk.LEFT)
            tk.Label(head, text=f"  [{ctype}]", bg=DARK["panel"],
                     fg=DARK["link"],
                     font=("TkDefaultFont", 9, "bold")).pack(side=tk.LEFT)
            tk.Label(head, text=f"  @{author}", bg=DARK["panel"],
                     fg=DARK["fg_heading"],
                     font=("TkDefaultFont", 9, "bold")).pack(side=tk.LEFT)

            if body:
                # Same tuple-pady caveat as `_section_title`: widget `pady`
                # must be a single screen distance, so put the asymmetric
                # spacing on `.pack(pady=...)`.
                tk.Label(wrap, text=body, bg=DARK["panel"], fg=DARK["fg"],
                         anchor=tk.W, justify=tk.LEFT,
                         font=("TkDefaultFont", 10), wraplength=1020,
                         padx=8, pady=0).pack(fill=tk.X, pady=(0, 6))

    def _render_referenced_paths(self, t: Dict[str, Any]) -> None:
        # Scan body, acceptance, closeout for repo-style paths.
        haystack = " ".join(
            str(t.get(k) or "")
            for k in ("body_md", "acceptance_md", "closeout_ref", "title")
        )
        found = sorted(set(_PATH_RE.findall(haystack)))
        if not found:
            return
        self._section_title("Referenced files (hint - not clickable)")
        wrap = tk.Frame(self.body, bg=DARK["bg"])
        wrap.pack(fill=tk.X, padx=12, pady=(0, 12))
        for p in found:
            tk.Label(wrap, text=f"  - {p}", bg=DARK["bg"], fg=DARK["fg_dim"],
                     anchor=tk.W, font=("TkFixedFont", 9)).pack(fill=tk.X)


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--db",
        default=str(DEFAULT_DB_PATH),
        help=f"path to ticket SQLite DB (default: {DEFAULT_DB_PATH})",
    )
    args = parser.parse_args(argv)

    db_path = Path(args.db).resolve()

    try:
        root = tk.Tk()
    except tk.TclError as exc:
        print(f"Failed to initialize Tk: {exc}", file=sys.stderr)
        print(
            "On Linux you may need to install tkinter: "
            "`sudo apt install python3-tk`",
            file=sys.stderr,
        )
        return 2

    try:
        TicketViewer(root, db_path)
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        return 1

    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
