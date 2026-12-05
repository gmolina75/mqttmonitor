import asyncio
import socket
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from paho.mqtt.client import convert_connack_rc_to_reason_code
from paho.mqtt.packettypes import PacketTypes
from paho.mqtt.reasoncodes import ReasonCode

from app.mqtt_manager import MqttManager
from app.models import ConnectionConfig


class FakeWebSockets:
    def __init__(self):
        self.events = []

    async def broadcast(self, event_type, data):
        self.events.append((event_type, data))


class FakeDatabase:
    def __init__(self):
        self.messages = []

    def save_message(self, message):
        self.messages.append(message)


class FakeMqttClient:
    def __init__(self):
        self.disconnected = False
        self.loop_stopped = False

    def disconnect(self):
        self.disconnected = True

    def loop_stop(self):
        self.loop_stopped = True


class MqttManagerTests(unittest.IsolatedAsyncioTestCase):
    async def test_unreachable_broker_reports_failure_and_retries(self):
        websockets = FakeWebSockets()
        manager = MqttManager(websockets, FakeDatabase())
        with socket.socket() as reserved_port:
            reserved_port.bind(("127.0.0.1", 0))
            port = reserved_port.getsockname()[1]
            try:
                await manager.connect(ConnectionConfig(host="127.0.0.1", port=port, client_id="test"))
                for _ in range(50):
                    if manager.state == "reconnecting":
                        break
                    await asyncio.sleep(0.1)
                self.assertEqual(manager.state, "reconnecting")
                self.assertIn("No se pudo conectar", manager.status()["last_error"])
                self.assertTrue(any(event == "error" and data["code"] == "connect_failed"
                                    for event, data in websockets.events))
            finally:
                await manager.disconnect()
            self.assertIsNone(manager.status()["last_error"])

    async def test_old_connection_failure_does_not_change_current_status(self):
        manager = MqttManager(FakeWebSockets(), FakeDatabase())
        manager._generation = 2
        manager.state = "connected"
        await manager._handle_connect_fail(1)
        self.assertEqual(manager.state, "connected")
        self.assertIsNone(manager.last_error)

    async def test_paho_v2_callback_maps_auth_error_to_mqtt_311_connack(self):
        websockets = FakeWebSockets()
        manager = MqttManager(websockets, FakeDatabase())
        manager.loop = asyncio.get_running_loop()
        manager._generation = 1
        client = FakeMqttClient()

        manager._on_connect(1, client, convert_connack_rc_to_reason_code(5))
        await asyncio.sleep(0.1)

        self.assertEqual(manager.state, "error")
        self.assertEqual(next(data for event, data in websockets.events if event == "error")["code"], 5)
        self.assertTrue(client.loop_stopped)

    async def test_mqtt5_auth_error_keeps_native_reason_code(self):
        websockets = FakeWebSockets()
        manager = MqttManager(websockets, FakeDatabase())
        manager.loop = asyncio.get_running_loop()
        manager.config = ConnectionConfig(host="localhost", client_id="test", protocol_version="5.0")
        manager._generation = 1
        client = FakeMqttClient()
        manager._on_connect(1, client, ReasonCode(PacketTypes.CONNACK, "Not authorized"))
        await asyncio.sleep(0.1)
        error = next(data for event, data in websockets.events if event == "error")
        self.assertEqual(error["code"], 135)
        self.assertTrue(error["terminal"])
        self.assertTrue(client.loop_stopped)

    async def test_sys_metrics_are_visible_when_explicitly_subscribed(self):
        websockets = FakeWebSockets()
        database = FakeDatabase()
        manager = MqttManager(websockets, database)
        manager._generation = 1
        message = SimpleNamespace(topic="$SYS/broker/version", payload=b"OtherBroker 1.0", qos=0, retain=True)
        await manager._handle_message(1, message)
        self.assertEqual(manager.metrics["version"], "OtherBroker 1.0")
        self.assertEqual(database.messages, [])
        manager.subscriptions["$SYS/#"] = 0
        await manager._handle_message(1, message)
        self.assertEqual(database.messages[0]["topic"], message.topic)
        self.assertTrue(any(event == "mqtt_message" for event, _ in websockets.events))

    async def test_sys_subscription_can_be_disabled(self):
        websockets = FakeWebSockets()
        manager = MqttManager(websockets, FakeDatabase())
        manager.config = ConnectionConfig(host="localhost", client_id="test", subscribe_sys=False)
        manager._generation = 1
        client = Mock()
        await manager._handle_connect(1, client, 0, "Success")
        self.assertEqual(manager.state, "connected")
        client.subscribe.assert_not_called()
        self.assertFalse(manager.sys_restricted)

    async def test_rejected_subscription_is_removed_and_reported(self):
        websockets = FakeWebSockets()
        manager = MqttManager(websockets, FakeDatabase())
        manager.loop = asyncio.get_running_loop()
        manager._generation = 1
        manager.subscriptions["sensor/#"] = 0
        manager._subscription_mids[12] = "sensor/#"
        manager._on_subscribe(1, 12, [ReasonCode(PacketTypes.SUBACK, "Unspecified error")])
        await asyncio.sleep(0.05)

        self.assertNotIn("sensor/#", manager.subscriptions)
        self.assertEqual(next(data for event, data in websockets.events if event == "error")["code"], "subscription_rejected")

    async def test_auth_failure_reports_connack_and_stops_reconnect(self):
        websockets = FakeWebSockets()
        manager = MqttManager(websockets, FakeDatabase())
        manager.loop = asyncio.get_running_loop()
        manager._generation = 1
        manager.state = "connecting"
        client = FakeMqttClient()

        await manager._handle_connect(1, client, 5, "Not authorized")
        await manager._handle_disconnect(1, 0)

        error = next(data for event, data in websockets.events if event == "error")
        self.assertEqual(error["code"], 5)
        self.assertTrue(error["terminal"])
        self.assertTrue(client.disconnected)
        self.assertTrue(client.loop_stopped)
        self.assertEqual(manager.state, "error")

    async def test_invalid_utf8_payload_is_replaced_and_broadcast(self):
        websockets = FakeWebSockets()
        database = FakeDatabase()
        manager = MqttManager(websockets, database)
        manager._generation = 1
        message = SimpleNamespace(
            topic="sensors/raw", payload=b"\xff", qos=1, retain=False
        )

        await manager._handle_message(1, message)

        self.assertEqual(database.messages[0]["payload"], "\ufffd")
        self.assertFalse(database.messages[0]["is_json"])
        event, data = websockets.events[0]
        self.assertEqual(event, "mqtt_message")
        self.assertEqual(data["payload"], "\ufffd")


if __name__ == "__main__":
    unittest.main()
