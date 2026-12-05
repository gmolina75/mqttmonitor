import unittest
from unittest.mock import AsyncMock

from app.ws_manager import WebSocketManager


class WebSocketSessionTests(unittest.IsolatedAsyncioTestCase):
    async def test_expired_session_is_closed_before_broadcast(self):
        manager = WebSocketManager(lambda token: token == "valid")
        expired = AsyncMock()
        valid = AsyncMock()
        manager.connections = {expired: ("expired", 1), valid: ("valid", 2)}

        await manager.broadcast("mqtt_message", {"payload": "private"})

        expired.close.assert_awaited_once()
        expired.send_json.assert_not_awaited()
        valid.send_json.assert_awaited_once()
        self.assertNotIn(expired, manager.connections)

    async def test_revocation_targets_only_matching_session_or_user(self):
        manager = WebSocketManager(lambda _: True)
        first, second, other = AsyncMock(), AsyncMock(), AsyncMock()
        manager.connections = {first: ("one", 1), second: ("two", 1), other: ("three", 2)}

        await manager.close_matching(token_hash="one")
        first.close.assert_awaited_once()
        second.close.assert_not_awaited()
        await manager.close_matching(user_id=1)
        second.close.assert_awaited_once()
        other.close.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
