from __future__ import annotations

import io
from importlib.machinery import SourceFileLoader
from pathlib import Path
from types import ModuleType


def load_qtc() -> ModuleType:
    qtc_path = Path(__file__).resolve().parents[1] / "qtc"
    loader = SourceFileLoader("qtc_test_module", str(qtc_path))
    module = ModuleType(loader.name)
    loader.exec_module(module)
    return module


def test_qtc_agents_formats_seeded_agents(monkeypatch, capsys) -> None:
    qtc = load_qtc()
    monkeypatch.setattr(
        qtc,
        "get_json",
        lambda _: [
            {
                "id": "architect",
                "status": "active",
                "role": "orchestrator",
                "current_task": None,
            },
            {
                "id": "foxtrot",
                "status": "active",
                "role": "builder",
                "current_task": "comms-v4-phase-1",
            },
        ],
    )

    assert qtc.main(["agents"]) == 0
    output = capsys.readouterr().out
    assert "architect\tactive\torchestrator\t-" in output
    assert "foxtrot\tactive\tbuilder\tcomms-v4-phase-1" in output


def test_qtc_archetypes_formats_registry(monkeypatch, capsys) -> None:
    qtc = load_qtc()
    monkeypatch.setattr(
        qtc,
        "get_json",
        lambda _: [
            {
                "id": "implementation",
                "label": "Implementation",
                "summary": "Ships code",
                "default_queues": ["implementation"],
                "aliases": ["implementer"],
            }
        ],
    )

    assert qtc.main(["archetypes"]) == 0
    output = capsys.readouterr().out
    assert "implementation\tImplementation\timplementation\timplementer\tShips code" in output


def test_qtc_send_posts_stdin_body(monkeypatch, capsys) -> None:
    qtc = load_qtc()
    monkeypatch.setenv("QUADTREE_AGENT_ID", "foxtrot")
    monkeypatch.setattr(qtc.sys, "stdin", io.StringIO("hello\n"))
    captured = {}

    def fake_post(path, payload):
        captured["path"] = path
        captured["payload"] = payload
        return {"id": "msg-1"}

    monkeypatch.setattr(qtc, "post_json", fake_post)

    assert qtc.main(["send", "architect", "Subject", "--task", "task-1"]) == 0
    assert captured["path"] == "/messages"
    assert captured["payload"]["from_agent"] == "foxtrot"
    assert captured["payload"]["to_agent"] == "architect"
    assert captured["payload"]["body"] == "hello\n"
    assert "msg-1" in capsys.readouterr().out


def test_qtc_status_set_posts_current_agent(monkeypatch, capsys) -> None:
    qtc = load_qtc()
    monkeypatch.setenv("QUADTREE_AGENT_ID", "foxtrot")

    def fake_post(path, payload):
        assert path == "/agents/foxtrot/status"
        assert payload["state"] == "active"
        assert payload["current_task"] == "task-1"
        return {"id": "foxtrot", "status": "active", "current_task": "task-1"}

    monkeypatch.setattr(qtc, "post_json", fake_post)

    assert qtc.main(["status", "set", "active", "--task", "task-1"]) == 0
    assert "foxtrot\tactive\ttask-1" in capsys.readouterr().out


def test_qtc_inbox_and_tasks(monkeypatch, capsys) -> None:
    qtc = load_qtc()
    monkeypatch.setenv("QUADTREE_AGENT_ID", "foxtrot")

    def fake_get(path):
        if path.startswith("/messages?"):
            return [
                {
                    "id": "msg-1",
                    "created_at": 1,
                    "from_agent": "architect",
                    "to_agent": "foxtrot",
                    "priority": "normal",
                    "subject": "hello",
                }
            ]
        if path == "/tasks/ready":
            return [
                {
                    "id": "task-1",
                    "state": "todo",
                    "priority": "normal",
                    "assigned_to": None,
                    "title": "Ready task",
                }
            ]
        if path == "/tasks/task-1":
            return {
                "id": "task-1",
                "state": "todo",
                "priority": "normal",
                "assigned_to": None,
                "title": "Ready task",
                "dependencies": ["base"],
            }
        raise AssertionError(path)

    monkeypatch.setattr(qtc, "get_json", fake_get)

    assert qtc.main(["inbox"]) == 0
    assert qtc.main(["tasks", "ready"]) == 0
    assert qtc.main(["tasks", "show", "task-1"]) == 0
    output = capsys.readouterr().out
    assert "architect->foxtrot" in output
    assert "task-1\ttodo\tnormal\t-\tReady task" in output
    assert "deps\tbase" in output


def test_qtc_map(monkeypatch, capsys) -> None:
    qtc = load_qtc()
    monkeypatch.setattr(
        qtc,
        "get_json",
        lambda _: {
            "territories": [{"id": "puglia", "state": "partial", "domain": "Comms protocol"}],
            "agents": [{"id": "foxtrot", "status": "active", "current_task": "task-1"}],
        },
    )

    assert qtc.main(["map"]) == 0
    output = capsys.readouterr().out
    assert "puglia\tpartial\tComms protocol" in output
    assert "foxtrot\tactive\ttask-1" in output


def test_qtc_tickets_list_show_and_gantt(monkeypatch, capsys) -> None:
    qtc = load_qtc()

    def fake_get(path):
        if path == "/tickets?queue=charlie-rust":
            return [
                {
                    "id": "T-SPEC-001",
                    "status": "in-progress",
                    "priority": "P0",
                    "queue": "charlie-rust",
                    "assignee": "charlie",
                    "title": "Runtime hardening",
                }
            ]
        if path == "/tickets/T-SPEC-001":
            return {
                "id": "T-SPEC-001",
                "status": "in-progress",
                "priority": "P0",
                "queue": "charlie-rust",
                "assignee": "charlie",
                "title": "Runtime hardening",
                "type": "spec",
                "blocked_by": [],
                "blocks": ["T-SPEC-002"],
                "code_surface": ["src/lib.rs"],
                "labels": ["topic-35"],
                "commits": ["61f2377"],
                "acceptance": "- pass",
                "body_md": "# Brief\nDetails",
            }
        if path == "/tickets/gantt?queue=charlie-rust":
            return {"lines": ["ticket\tstatus", "T-SPEC-001\tin-progress"]}
        raise AssertionError(path)

    monkeypatch.setattr(qtc, "get_json", fake_get)

    assert qtc.main(["tickets", "list", "--queue", "charlie-rust"]) == 0
    assert qtc.main(["tickets", "show", "T-SPEC-001"]) == 0
    assert qtc.main(["tickets", "gantt", "--queue", "charlie-rust"]) == 0
    output = capsys.readouterr().out
    assert "T-SPEC-001\tin-progress\tP0\tcharlie-rust\tcharlie\tRuntime hardening" in output
    assert "blocks\tT-SPEC-002" in output
    assert "ticket\tstatus" in output


def test_qtc_tickets_create_generates_next_id(monkeypatch, tmp_path, capsys) -> None:
    qtc = load_qtc()
    body = tmp_path / "body.md"
    body.write_text("# Bug\nBody", encoding="utf-8")
    captured = {}

    def fake_get(path):
        assert path == "/tickets?type=bug"
        return [{"id": "T-BUG-001"}, {"id": "T-BUG-009"}]

    def fake_post(path, payload):
        captured["path"] = path
        captured["payload"] = payload
        return {
            "id": payload["id"],
            "status": "open",
            "priority": payload["priority"],
            "queue": payload["queue"],
            "assignee": payload["assignee"],
            "title": payload["title"],
        }

    monkeypatch.setattr(qtc, "get_json", fake_get)
    monkeypatch.setattr(qtc, "post_json", fake_post)

    assert qtc.main(
        [
            "tickets",
            "create",
            "--type",
            "bug",
            "--priority",
            "P1",
            "--queue",
            "delta-spec",
            "--assignee",
            "delta",
            "--title",
            "Map issue",
            "--body",
            str(body),
        ]
    ) == 0
    assert captured["path"] == "/tickets"
    assert captured["payload"]["id"] == "T-BUG-010"
    assert captured["payload"]["body_md"] == "# Bug\nBody"
    assert "T-BUG-010\topen\tP1\tdelta-spec\tdelta\tMap issue" in capsys.readouterr().out


def test_qtc_tickets_transition_appends_commit(monkeypatch, capsys) -> None:
    qtc = load_qtc()
    monkeypatch.setenv("QUADTREE_AGENT_ID", "foxtrot")
    captured = {}

    def fake_get(path):
        assert path == "/tickets/T-BUG-010"
        return {"commits": ["abc1234"]}

    def fake_patch(path, payload):
        captured["path"] = path
        captured["payload"] = payload
        return {
            "id": "T-BUG-010",
            "status": payload["status"],
            "priority": "P1",
            "queue": "delta-spec",
            "assignee": "delta",
            "title": "Map issue",
        }

    monkeypatch.setattr(qtc, "get_json", fake_get)
    monkeypatch.setattr(qtc, "patch_json", fake_patch)

    assert qtc.main(
        [
            "tickets",
            "transition",
            "T-BUG-010",
            "review",
            "--reason",
            "ready",
            "--commit",
            "def5678",
        ]
    ) == 0
    assert captured["path"] == "/tickets/T-BUG-010"
    assert captured["payload"]["agent"] == "foxtrot"
    assert captured["payload"]["commits"] == ["abc1234", "def5678"]
    assert "T-BUG-010\treview\tP1\tdelta-spec\tdelta\tMap issue" in capsys.readouterr().out
