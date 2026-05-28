from __future__ import annotations

import importlib.util
import json
import sqlite3
import sys
from pathlib import Path


SCRIPT_PATH = Path(__file__).resolve().parents[2] / "scripts" / "import-v3.py"


def _load_importer():
    spec = importlib.util.spec_from_file_location("import_v3_script", SCRIPT_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_import_v3_populates_agents_messages_and_briefs(tmp_path) -> None:
    importer = _load_importer()
    v3_root = tmp_path / "quadtree-terrain" / "comms"
    _write(
        v3_root / "agents" / "architect" / "status.md",
        """# architect status

current_task: Orchestrator
status: active
since: 2026-05-09T20:00:00Z
notes: routing

## Log (append-only)
""",
    )
    _write(
        v3_root / "agents" / "foxtrot" / "status.md",
        """# foxtrot status

current_task: Phase 8 migration
status: active
since: 2026-05-09T21:00:00Z
notes: importing

## Log (append-only)
""",
    )
    _write(
        v3_root / "channels" / "architect-and-foxtrot" / "from-architect.md",
        """# architect -> foxtrot

---

## 2026-05-09T21:01:00Z - Dispatch phase 8

priority: high
status: open
re: (none)
v: terse

Please import v3.
""",
    )
    _write(
        v3_root / "broadcasts" / "from-architect.md",
        """# architect broadcasts

---

## 2026-05-09T21:02:00Z - Protocol note

priority: normal
status: open
re: (none)

Bridge mode is coming.
""",
    )
    _write(
        tmp_path / "quadtree-terrain" / "docs" / "agent-briefs" / "foxtrot-comms-v4-charter.md",
        "# Foxtrot comms v4 charter\n\nBuild comms v4.\n",
    )

    db_path = tmp_path / "state.db"
    counts = importer.import_v3(
        v3_root,
        db_path,
        export_root=tmp_path / "exported",
    )

    assert counts["agents"] == 2
    assert counts["territories"] == 20
    assert counts["tasks"] == 3
    assert counts["messages"] == 2

    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    try:
        foxtrot = connection.execute("SELECT * FROM agents WHERE id = 'foxtrot'").fetchone()
        message = connection.execute(
            "SELECT * FROM messages WHERE subject = 'Dispatch phase 8'"
        ).fetchone()
        brief = connection.execute(
            "SELECT * FROM tasks WHERE id = 'foxtrot-comms-v4-charter'"
        ).fetchone()
        current = connection.execute(
            "SELECT * FROM tasks WHERE id = 'v3-current-foxtrot'"
        ).fetchone()
    finally:
        connection.close()

    assert foxtrot["current_task"] == "v3-current-foxtrot"
    assert message["from_agent"] == "architect"
    assert message["to_agent"] == "foxtrot"
    assert brief["brief_path"].endswith("quadtree-terrain/docs/agent-briefs/foxtrot-comms-v4-charter.md")
    assert brief["territory_id"] == "puglia"
    brief_evidence = json.loads(brief["evidence"])
    assert brief_evidence["concern"] == "Comms protocol"
    assert brief_evidence["docs"][0]["path"].endswith("quadtree-terrain/docs/agent-briefs/foxtrot-comms-v4-charter.md")
    assert brief_evidence["summary"] == "Build comms v4."
    current_docs = json.loads(current["evidence"])["docs"]
    assert any(doc["path"].endswith("quadtree-terrain/comms/agents/foxtrot/status.md") for doc in current_docs)
    assert any(doc["kind"] == "channel" for doc in current_docs)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
