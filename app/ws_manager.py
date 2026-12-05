import asyncio
import logging
from datetime import datetime, timezone
from typing import Callable

from fastapi import WebSocket

logger = logging.getLogger(__name__)


def utc_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class WebSocketManager:
    def __init__(self, session_valid: Callable[[str], bool]):
        self.connections: dict[WebSocket, tuple[str, int]] = {}
        self.session_valid = session_valid

    async def connect(self, websocket: WebSocket, token_hash: str, user_id: int) -> None:
        await websocket.accept()
        self.connections[websocket] = (token_hash, user_id)

    def disconnect(self, websocket: WebSocket) -> None:
        self.connections.pop(websocket, None)

    async def close_matching(self, *, token_hash: str | None = None, user_id: int | None = None) -> None:
        targets = [
            socket for socket, (token, user) in self.connections.items()
            if (token_hash is not None and token == token_hash)
            or (user_id is not None and user == user_id)
        ]
        for socket in targets:
            await self.close_session(socket)

    async def close_session(self, websocket: WebSocket) -> None:
        if websocket not in self.connections:
            return
        self.disconnect(websocket)
        try:
            await websocket.close(code=4401, reason="Sesión inválida o vencida")
        except (RuntimeError, OSError):
            logger.debug("WebSocket already closed", exc_info=True)

    async def broadcast(self, event_type: str, data: dict) -> None:
        event = {"type": event_type, "timestamp": utc_timestamp(), "data": data}
        for socket, (token_hash, _) in tuple(self.connections.items()):
            if not self.session_valid(token_hash):
                await self.close_session(socket)
        connections = tuple(self.connections)
        if not connections:
            return
        results = await asyncio.gather(
            *(connection.send_json(event) for connection in connections),
            return_exceptions=True,
        )
        for connection, result in zip(connections, results):
            if isinstance(result, Exception):
                logger.debug("Removing WebSocket after send failure: %s", result)
                self.disconnect(connection)

    async def close_all(self) -> None:
        connections = tuple(self.connections)
        self.connections.clear()
        results = await asyncio.gather(
            *(connection.close(code=1001, reason="Servidor detenido") for connection in connections),
            return_exceptions=True,
        )
        for result in results:
            if isinstance(result, Exception):
                logger.debug("WebSocket close failed during shutdown: %s", result)
