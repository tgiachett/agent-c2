from __future__ import annotations

from comms_v4_daemon.app import _publish
from comms_v4_daemon.events import event_hub


def test_publish_records_recent_event() -> None:
    before = len(event_hub.recent)
    _publish("message", {"id": "event-test"})

    assert len(event_hub.recent) == before + 1
    assert event_hub.recent[-1]["type"] == "message"
    assert event_hub.recent[-1]["payload"] == {"id": "event-test"}
