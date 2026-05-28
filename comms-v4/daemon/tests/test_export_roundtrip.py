from __future__ import annotations

import json
import sqlite3
import subprocess
import sys

import pytest

from comms_v4_daemon import db
from comms_v4_daemon.app import post_message, post_task, post_task_state
from comms_v4_daemon.models import MessageCreate, TaskCreate, TaskStateUpdate


@pytest.fixture(autouse=True)
def temp_db_and_export(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("QTC_DB_PATH", str(tmp_path / "state.db"))
    monkeypatch.setenv("QTC_EXPORT_ROOT", str(tmp_path / "exported"))
    db.initialize_database()


def test_export_files_and_rebuild_roundtrip(tmp_path, monkeypatch) -> None:
    export_root = tmp_path / "exported"
    original_db = tmp_path / "state.db"
    rebuilt_db = tmp_path / "rebuilt.db"
    script = db.COMMS_V4_ROOT / "scripts" / "rebuild-from-export.py"

    post_task(TaskCreate(id="roundtrip-task", title="Roundtrip task", territory="puglia"))
    post_task_state(
        "roundtrip-task",
        TaskStateUpdate(state="done", evidence={"commits": ["roundtrip"]}),
    )
    post_message(
        MessageCreate(
            from_agent="foxtrot",
            to_agent="architect",
            task_id="roundtrip-task",
            subject="roundtrip",
            body="ok",
        )
    )

    assert (export_root / "agents" / "foxtrot.md").is_file()
    assert (export_root / "tasks" / "roundtrip-task.md").is_file()
    assert list((export_root / "channels").glob("*/log.md"))

    result = subprocess.run(
        [
            sys.executable,
            str(script),
            "--export-root",
            str(export_root),
            "--db",
            str(rebuilt_db),
        ],
        check=True,
        capture_output=True,
        text=True,
    )

    counts = json.loads(result.stdout)
    assert counts == _counts(original_db)
    assert _task_state(rebuilt_db, "roundtrip-task") == "done"


def _counts(path) -> dict[str, int]:
    connection = sqlite3.connect(path)
    try:
        return {
            table: connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("agents", "territories", "tasks", "task_dependencies", "messages")
        }
    finally:
        connection.close()


def _task_state(path, task_id: str) -> str:
    connection = sqlite3.connect(path)
    try:
        return connection.execute("SELECT state FROM tasks WHERE id = ?", (task_id,)).fetchone()[0]
    finally:
        connection.close()
