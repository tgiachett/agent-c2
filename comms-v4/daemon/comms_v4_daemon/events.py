"""WebSocket event fanout for comms v4."""

from __future__ import annotations

from collections import deque
from typing import Any

from fastapi import WebSocket


class EventHub:
    def __init__(self, replay_limit: int = 50) -> None:
        self.replay_limit = replay_limit
        self.recent: deque[dict[str, Any]] = deque(maxlen=replay_limit)
        self.connections: set[WebSocket] = set()

    async def connect(self, websocket: WebSocket) -> None:
        await websocket.accept()
        self.connections.add(websocket)
        for event in self.recent:
            await websocket.send_json(event)

    def disconnect(self, websocket: WebSocket) -> None:
        self.connections.discard(websocket)

    def record(self, event: dict[str, Any]) -> None:
        self.recent.append(event)

    async def broadcast(self, event: dict[str, Any]) -> None:
        dead: list[WebSocket] = []
        for websocket in list(self.connections):
            try:
                await websocket.send_json(event)
            except RuntimeError:
                dead.append(websocket)
        for websocket in dead:
            self.disconnect(websocket)


event_hub = EventHub()
