from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import HTTPException

from comms_v4_daemon import db
from comms_v4_daemon.app import patch_ticket as api_patch_ticket
from comms_v4_daemon.models import TicketCreate, TicketPatch


@pytest.fixture(autouse=True)
def temp_db(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("QTC_DB_PATH", str(tmp_path / "state.db"))
    monkeypatch.setenv("QTC_EXPORT_ROOT", str(tmp_path / "exported"))
    db.initialize_database()


def write_ticket_fixture(tmp_path: Path) -> str:
    tickets = {
        "T-SPEC-001.md": """---
id: T-SPEC-001
type: spec
priority: P0
status: in-progress
assignee: charlie
queue: charlie-rust
parent: null
blocks: [T-SPEC-002]
blocked_by: []
code_surface:
  - quadtree-terrain/crates/quadtree-terrain-godot/src/streaming.rs
created_by: architect
created_at: 2026-01-01T00:00:00Z
labels: [runtime]
---
# Runtime hardening
""",
        "T-SPEC-002.md": """---
id: T-SPEC-002
type: spec
priority: P0
status: blocked
assignee: charlie
queue: charlie-rust
parent: null
blocks: []
blocked_by: [T-SPEC-001]
code_surface:
  - quadtree-terrain/crates/quadtree-terrain-godot/src/render.rs
created_by: architect
created_at: 2026-01-01T00:01:00Z
labels: [runtime]
---
# Dependent runtime work
""",
        "T-FEAT-001.md": """---
id: T-FEAT-001
type: feat
priority: P1
status: open
assignee: foxtrot
queue: tooling
parent: null
blocks: []
blocked_by: []
code_surface:
  - comms-v4/daemon/comms_v4_daemon/db.py
created_by: architect
created_at: 2026-01-01T00:02:00Z
labels: [api]
---
# ticket schema + write API + CLI
""",
    }
    ticket_dir = tmp_path / "tickets"
    ticket_dir.mkdir()
    for name, text in tickets.items():
        (ticket_dir / name).write_text(text, encoding="utf-8")
    return str(ticket_dir / "T-*.md")


def test_import_ticket_markdown_and_queue_query(tmp_path) -> None:
    result = db.import_tickets_from_glob(write_ticket_fixture(tmp_path))

    assert result.imported == 3
    charlie = db.list_tickets(queue="charlie-rust")
    charlie_ids = {ticket.id for ticket in charlie}
    assert {"T-SPEC-001", "T-SPEC-002"}.issubset(charlie_ids)

    spec_1 = db.get_ticket("T-SPEC-001")
    spec_2 = db.get_ticket("T-SPEC-002")
    assert spec_1 is not None
    assert spec_2 is not None
    assert spec_1.blocks == ["T-SPEC-002"]
    assert spec_2.blocked_by == ["T-SPEC-001"]


def test_blocked_transition_rejected_with_http_409(tmp_path) -> None:
    db.import_tickets_from_glob(write_ticket_fixture(tmp_path))

    with pytest.raises(HTTPException) as error:
        api_patch_ticket("T-SPEC-002", TicketPatch(status="in-progress", agent="foxtrot"))

    assert error.value.status_code == 409
    assert error.value.detail == "blocked_by T-SPEC-001 not done"


def test_conflicting_in_progress_surface_rejected(tmp_path) -> None:
    db.import_tickets_from_glob(write_ticket_fixture(tmp_path))
    db.create_ticket(
        TicketCreate(
            id="T-BUG-900",
            type="bug",
            priority="P1",
            title="Conflicting streaming edit",
            code_surface=["quadtree-terrain/crates/quadtree-terrain-godot/src/streaming.rs"],
            created_by="foxtrot",
        )
    )

    with pytest.raises(ValueError, match="conflict with T-SPEC-001"):
        db.patch_ticket("T-BUG-900", TicketPatch(status="in-progress", agent="foxtrot"))


def test_export_tickets_to_markdown(tmp_path) -> None:
    db.import_tickets_from_glob(write_ticket_fixture(tmp_path))
    result = db.export_tickets_to_markdown(tmp_path / "tickets-out")

    exported = Path(result.directory) / "T-FEAT-001.md"
    assert result.exported == 3
    assert exported.exists()
    text = exported.read_text(encoding="utf-8")
    assert "id: T-FEAT-001" in text
    assert "ticket schema + write API + CLI" in text


def test_ticket_gantt_contains_active_dependency_chain(tmp_path) -> None:
    db.import_tickets_from_glob(write_ticket_fixture(tmp_path))
    gantt = db.ticket_gantt(queue="charlie-rust")
    rendered = "\n".join(gantt.lines)

    assert "T-SPEC-001\tin-progress\tcharlie-rust" in rendered
    assert "T-SPEC-002\tblocked\tcharlie-rust" in rendered
