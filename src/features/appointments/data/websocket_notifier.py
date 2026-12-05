"""WebSocket Connection Manager and QUEUE_UPDATED event broadcaster."""

from __future__ import annotations

import asyncio
import threading
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any, Dict, List, Tuple

from fastapi import WebSocket

from src.features.appointments.domain.ports import IQueueNotifier


class WebSocketQueueNotifier(IQueueNotifier):
    """Thread-safe WebSocket manager implementing IQueueNotifier."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._connections: Dict[
            str, List[Tuple[WebSocket, asyncio.AbstractEventLoop]]
        ] = defaultdict(list)
        self.published_events: List[Dict[str, Any]] = []

    async def connect(self, service_id: str, websocket: WebSocket) -> None:
        """Accept a WebSocket connection and register its active event loop."""
        await websocket.accept()
        loop = asyncio.get_running_loop()
        with self._lock:
            self._connections[service_id].append((websocket, loop))

    def disconnect(self, service_id: str, websocket: WebSocket) -> None:
        """Remove a WebSocket connection from the service's subscriber list."""
        with self._lock:
            subs = self._connections.get(service_id)
            if not subs:
                return
            self._connections[service_id] = [
                (ws, loop) for ws, loop in subs if ws is not websocket
            ]
            if not self._connections[service_id]:
                del self._connections[service_id]

    def notify_queue_updated(
        self,
        service_id: str,
        current_serving_number: int,
        total_tokens_issued: int,
    ) -> None:
        """Broadcast QUEUE_UPDATED event to all WebSocket subscribers of service_id."""
        payload = {
            "event": "QUEUE_UPDATED",
            "service_id": service_id,
            "current_serving_number": current_serving_number,
            "total_tokens_issued": total_tokens_issued,
            "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }

        with self._lock:
            self.published_events.append(payload)
            subscribers = list(self._connections.get(service_id, []))

        stale: List[WebSocket] = []
        for websocket, loop in subscribers:
            try:
                future = asyncio.run_coroutine_threadsafe(
                    websocket.send_json(payload),
                    loop,
                )
                future.result(timeout=2.0)
            except Exception:
                stale.append(websocket)

        for ws in stale:
            self.disconnect(service_id, ws)
