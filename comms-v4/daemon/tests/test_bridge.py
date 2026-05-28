from __future__ import annotations

from pathlib import Path

import pytest

from comms_v4_daemon import db
from comms_v4_daemon.app import post_agent_status, post_message
from comms_v4_daemon.models import AgentStatusUpdate, MessageCreate


@pytest.fixture(autouse=True)
def temp_db(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("QTC_DB_PATH", str(tmp_path / "state.db"))
    monkeypatch.setenv("QTC_EXPORT_ROOT", str(tmp_path / "exported"))
    db.initialize_database()


def test_bridge_mode_writes_v3_message_and_status(tmp_path, monkeypatch) -> None:
    bridge_root = tmp_path / "v3-comms"
    monkeypatch.setenv("QTC_BRIDGE_V3_ROOT", str(bridge_root))

    message = post_message(
        MessageCreate(
            from_agent="foxtrot",
            to_agent="architect",
            subject="phase8 bridge smoke",
            body="bridge body",
        )
    )
    channel_path = bridge_root / "channels" / "architect-and-foxtrot" / "from-foxtrot.md"

    assert message.subject in channel_path.read_text(encoding="utf-8")
    assert "bridge body" in channel_path.read_text(encoding="utf-8")

    post_agent_status(
        "foxtrot",
        AgentStatusUpdate(
            state="active",
            current_task="comms-v4-phase-1",
            note="bridge status smoke",
        ),
    )
    status_path = bridge_root / "agents" / "foxtrot" / "status.md"
    status_text = status_path.read_text(encoding="utf-8")

    assert "current_task: comms-v4-phase-1" in status_text
    assert "status: active" in status_text
    assert "bridge status smoke" in status_text


def test_bridge_mode_is_disabled_without_root(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("QTC_BRIDGE_V3_ROOT", raising=False)
    post_message(
        MessageCreate(
            from_agent="foxtrot",
            to_agent="architect",
            subject="no bridge",
            body="body",
        )
    )

    assert not Path(tmp_path / "channels").exists()
