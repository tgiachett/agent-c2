from __future__ import annotations

import pytest
from fastapi import HTTPException

from comms_v4_daemon import db
from comms_v4_daemon.app import archetypes, agents, critical_path, doc_preview, health, map_snapshot, task, tasks, territories


@pytest.fixture(autouse=True)
def temp_db(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("QTC_DB_PATH", str(tmp_path / "state.db"))
    monkeypatch.setenv("QTC_EXPORT_ROOT", str(tmp_path / "exported"))
    db.initialize_database()


def test_health() -> None:
    response = health()
    assert response.status == "ok"


def test_seeded_agents() -> None:
    result = agents()
    assert len(result) >= 6
    assert {agent.id for agent in result} >= {"architect", "alpha", "bravo", "charlie", "delta", "echo"}


def test_archetypes_are_enumerated_and_roles_are_extensible() -> None:
    result = archetypes()
    assert {item.id for item in result} >= {"orchestrator", "architect", "implementation", "qa"}
    with db.connect() as connection:
        connection.execute(
            """
            INSERT INTO agents (id, display_name, role, status, current_task, last_seen, created_at)
            VALUES ('sec', 'Security', 'security', 'idle', NULL, NULL, 1)
            """
        )
    assert db.get_agent("sec").role == "security"


def test_task_filter_by_territory() -> None:
    result = tasks(territory="puglia")
    assert {item.id for item in result} >= {"comms-v4-phase-0", "comms-v4-phase-1"}


def test_critical_path() -> None:
    result = critical_path(target="comms-v4-phase-1")
    assert [item.id for item in result] == ["comms-v4-phase-0", "comms-v4-phase-1"]


def test_task_detail_includes_dependencies() -> None:
    result = task("comms-v4-phase-1")
    assert result.dependencies == ["comms-v4-phase-0"]


def test_territories_seed_twenty_regions() -> None:
    assert len(territories()) == 20


def test_map_snapshot() -> None:
    snapshot = map_snapshot()
    assert len(snapshot.agents) >= 6
    assert len(snapshot.territories) == 20
    assert snapshot.tasks


def test_doc_preview_reads_repo_markdown() -> None:
    preview = doc_preview("comms-v4/README.md")
    assert preview.exists is True
    assert preview.title
    assert preview.headings
    assert preview.excerpt


def test_doc_preview_rejects_escaped_paths() -> None:
    with pytest.raises(HTTPException):
        doc_preview("../../etc/passwd")
