from __future__ import annotations

import pytest
from fastapi import HTTPException

from comms_v4_daemon import db
from comms_v4_daemon.app import (
    messages,
    post_agent_status,
    post_message,
    post_task,
    post_task_assign,
    post_task_dependency,
    post_task_state,
    ready_tasks,
    task,
)
from comms_v4_daemon.models import (
    AgentStatusUpdate,
    MessageCreate,
    TaskAssign,
    TaskCreate,
    TaskDependencyCreate,
    TaskStateUpdate,
)


@pytest.fixture(autouse=True)
def temp_db(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("QTC_DB_PATH", str(tmp_path / "state.db"))
    monkeypatch.setenv("QTC_EXPORT_ROOT", str(tmp_path / "exported"))
    db.initialize_database()


def test_task_lifecycle_with_dep_violation_rejection() -> None:
    post_task(TaskCreate(id="phase2-prereq", title="Prereq task", territory="puglia"))
    post_task(
        TaskCreate(
            id="phase2-dependent",
            title="Dependent task",
            deps=["phase2-prereq"],
            territory="puglia",
        )
    )
    post_task_assign("phase2-dependent", TaskAssign(agent_id="foxtrot"))
    post_task_state("phase2-dependent", TaskStateUpdate(state="in_progress"))

    with pytest.raises(HTTPException) as error:
        post_task_state("phase2-dependent", TaskStateUpdate(state="done"))

    assert error.value.status_code == 400
    assert "unfinished dependencies" in str(error.value.detail)

    post_task_state("phase2-prereq", TaskStateUpdate(state="done"))
    completed = post_task_state(
        "phase2-dependent",
        TaskStateUpdate(state="done", evidence={"commits": ["abc1234"]}),
    )

    assert completed.state == "done"
    assert completed.evidence == {"commits": ["abc1234"]}


def test_add_dependency_and_ready_tasks() -> None:
    post_task(TaskCreate(id="ready-base", title="Ready base", territory="puglia"))
    post_task(TaskCreate(id="ready-dependent", title="Ready dependent", territory="puglia"))
    updated = post_task_dependency(
        "ready-dependent",
        TaskDependencyCreate(depends_on="ready-base"),
    )

    assert updated.dependencies == ["ready-base"]
    assert "ready-base" in {item.id for item in ready_tasks()}
    assert "ready-dependent" not in {item.id for item in ready_tasks()}


def test_agent_status_update_logs_status_event() -> None:
    updated = post_agent_status(
        "foxtrot",
        AgentStatusUpdate(
            state="active",
            current_task="comms-v4-phase-1",
            note="testing status endpoint",
        ),
    )

    assert updated.current_task == "comms-v4-phase-1"
    with db.connect() as connection:
        row = connection.execute(
            "SELECT * FROM status_events WHERE agent_id = ? ORDER BY created_at DESC LIMIT 1",
            ("foxtrot",),
        ).fetchone()

    assert row["note"] == "testing status endpoint"


def test_message_create() -> None:
    message = post_message(
        MessageCreate(
            from_agent="foxtrot",
            to_agent="architect",
            task_id="comms-v4-phase-1",
            subject="phase2 test message",
            body="body",
        )
    )

    assert message.status == "open"
    assert message.from_agent == "foxtrot"
    assert message.to_agent == "architect"
    assert messages(to="architect")[-1].id == message.id


def test_task_lookup_still_reads_dependencies() -> None:
    result = task("comms-v4-phase-1")
    assert result.dependencies == ["comms-v4-phase-0"]
