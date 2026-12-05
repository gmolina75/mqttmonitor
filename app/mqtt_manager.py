import asyncio
import json
import logging
import ssl
from typing import Any

import paho.mqtt.client as mqtt

from app.database import Database
from app.models import ConnectionConfig
from app.ws_manager import WebSocketManager, utc_timestamp

logger = logging.getLogger(__name__)


class MqttManager:
    def __init__(self, websockets: WebSocketManager, database: Database):
        self.websockets = websockets
        self.database = database
        self.client: mqtt.Client | None = None
        self.config: ConnectionConfig | None = None
        self.loop: asyncio.AbstractEventLoop | None = None
        self.state = "disconnected"
        self.metrics: dict[str, str] = {}
        self.sys_restricted = False
        self.last_error: str | None = None
        self.subscriptions: dict[str, int] = {}
        self._generation = 0
        self._sys_mid: int | None = None
        self._subscription_mids: dict[int, str] = {}
        self._auth_failure_generation: int | None = None

    def status(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "host": self.config.host if self.config else None,
            "port": self.config.port if self.config else None,
            "metrics": dict(self.metrics),
            "sys_restricted": self.sys_restricted,
            "last_error": self.last_error,
            "subscriptions": [
                {"topic": topic, "qos": qos} for topic, qos in self.subscriptions.items()
            ],
        }

    async def connect(self, config: ConnectionConfig) -> None:
        saved_subscriptions = dict(self.subscriptions)
        await self.disconnect()
        self.subscriptions = saved_subscriptions
        self._generation += 1
        generation = self._generation
        self._auth_failure_generation = None
        self._subscription_mids.clear()
        self.loop = asyncio.get_running_loop()
        self.config = config
        self.metrics.clear()
        self.sys_restricted = False
        self.last_error = None
        self.state = "connecting"

        client = mqtt.Client(
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
            client_id=config.client_id,
            protocol=mqtt.MQTTv5 if config.protocol_version == "5.0" else mqtt.MQTTv311,
        )
        if config.username:
            client.username_pw_set(config.username, config.password)
        if config.use_tls:
            client.tls_set(
                cert_reqs=ssl.CERT_NONE if config.tls_insecure else ssl.CERT_REQUIRED
            )
            if config.tls_insecure:
                client.tls_insecure_set(True)
        client.reconnect_delay_set(min_delay=1, max_delay=30)
        client.on_connect = lambda c, u, f, r, p: self._on_connect(
            generation, c, r
        )
        client.on_connect_fail = lambda c, u: self._on_connect_fail(generation)
        client.on_disconnect = lambda c, u, f, r, p: self._on_disconnect(
            generation, r
        )
        client.on_message = lambda c, u, message: self._on_message(
            generation, message
        )
        client.on_subscribe = lambda c, u, mid, reasons, p: self._on_subscribe(
            generation, mid, reasons
        )
        self.client = client
        client.connect_async(config.host, config.port, keepalive=60)
        result = client.loop_start()
        if result != mqtt.MQTT_ERR_SUCCESS:
            self.client = None
            self.state = "error"
            raise RuntimeError(f"No se pudo iniciar el cliente MQTT (código {result}).")
        await self._broadcast_status()

    async def disconnect(self) -> None:
        self._generation += 1
        client, self.client = self.client, None
        if client is not None:
            client.disconnect()
            await asyncio.to_thread(client.loop_stop)
        self.state = "disconnected"
        self.config = None
        self.metrics.clear()
        self.sys_restricted = False
        self.last_error = None
        self.subscriptions.clear()
        await self._broadcast_status()

    async def subscribe(self, topic: str, qos: int) -> None:
        client = self._require_connected()
        result, mid = client.subscribe(topic, qos=qos)
        if result != mqtt.MQTT_ERR_SUCCESS:
            raise RuntimeError(f"No se pudo suscribir al tópico (código {result}).")
        self.subscriptions[topic] = qos
        self._subscription_mids = {
            pending_mid: pending for pending_mid, pending in self._subscription_mids.items()
            if pending != topic
        }
        self._subscription_mids[mid] = topic

    async def unsubscribe(self, topic: str) -> None:
        client = self._require_connected()
        result, _ = client.unsubscribe(topic)
        if result != mqtt.MQTT_ERR_SUCCESS:
            raise RuntimeError(f"No se pudo cancelar la suscripción (código {result}).")
        self.subscriptions.pop(topic, None)
        self._subscription_mids = {
            mid: pending for mid, pending in self._subscription_mids.items()
            if pending != topic
        }

    async def publish(self, topic: str, payload: str, qos: int, retain: bool) -> None:
        client = self._require_connected()
        result = client.publish(topic, payload=payload, qos=qos, retain=retain)
        if result.rc != mqtt.MQTT_ERR_SUCCESS:
            raise RuntimeError(f"No se pudo publicar el mensaje (código {result.rc}).")

    def _require_connected(self) -> mqtt.Client:
        if self.client is None or self.state != "connected":
            raise RuntimeError("No hay una conexión MQTT activa.")
        return self.client

    def _schedule(self, coroutine) -> None:
        loop = self.loop
        if loop is not None and not loop.is_closed():
            loop.call_soon_threadsafe(lambda: asyncio.create_task(coroutine))

    def _on_connect(self, generation: int, client: mqtt.Client, reason_code) -> None:
        code = reason_code.value
        if self.config is None or self.config.protocol_version == "3.1.1":
            code = {132: 1, 133: 2, 134: 4, 135: 5, 136: 3}.get(code, code)
        self._schedule(self._handle_connect(generation, client, code, str(reason_code)))

    def _on_connect_fail(self, generation: int) -> None:
        self._schedule(self._handle_connect_fail(generation))

    async def _handle_connect_fail(self, generation: int) -> None:
        if generation != self._generation:
            return
        message = (
            "No se pudo conectar al broker. Comprueba el host, el puerto, "
            "la red y la configuración TLS. Se reintentará automáticamente."
        )
        first_failure = self.last_error != message
        self.last_error = message
        self.state = "reconnecting"
        if first_failure:
            await self.websockets.broadcast("error", {"message": message, "code": "connect_failed"})
        await self._broadcast_status()

    async def _handle_connect(
        self, generation: int, client: mqtt.Client, code: int, reason: str
    ) -> None:
        if generation != self._generation:
            return
        if code != 0:
            self.state = "error"
            if code in (4, 5, 134, 135):
                self._auth_failure_generation = generation
                message = "El broker rechazó las credenciales." if code in (4, 134) else "El broker denegó el acceso."
                self.last_error = message
                await self.websockets.broadcast(
                    "error", {"message": message, "code": code, "terminal": True}
                )
                client.disconnect()
                await asyncio.to_thread(client.loop_stop)
            else:
                self.last_error = f"Conexión MQTT rechazada: {reason}"
                await self.websockets.broadcast(
                    "error", {"message": self.last_error, "code": code}
                )
            await self._broadcast_status()
            return

        self.state = "connected"
        self.last_error = None
        self._sys_mid = None
        self._subscription_mids.clear()
        if self.config is not None and self.config.subscribe_sys:
            result, mid = client.subscribe("$SYS/broker/#", qos=0)
            if result == mqtt.MQTT_ERR_SUCCESS:
                self._sys_mid = mid
            else:
                self.sys_restricted = True
        for topic, qos in tuple(self.subscriptions.items()):
            result, mid = client.subscribe(topic, qos=qos)
            if result == mqtt.MQTT_ERR_SUCCESS:
                self._subscription_mids[mid] = topic
            else:
                self.subscriptions.pop(topic, None)
                await self.websockets.broadcast(
                    "error", {"message": f"No se pudo restaurar la suscripción: {topic}", "code": result}
                )
        await self._broadcast_status()

    def _on_disconnect(self, generation: int, reason_code) -> None:
        self._schedule(self._handle_disconnect(generation, reason_code.value))

    async def _handle_disconnect(self, generation: int, code: int) -> None:
        if generation != self._generation:
            return
        if generation == self._auth_failure_generation:
            await self._broadcast_status()
            return
        if self.client is None:
            self.state = "disconnected"
        elif code:
            self.state = "reconnecting"
        else:
            self.state = "disconnected"
        await self._broadcast_status()

    def _on_subscribe(self, generation: int, mid: int, reason_codes) -> None:
        failed = any(reason_code.value >= 128 for reason_code in reason_codes)
        self._schedule(self._handle_subscribe(generation, mid, failed))

    async def _handle_subscribe(self, generation: int, mid: int, failed: bool) -> None:
        if generation != self._generation:
            return
        if mid != self._sys_mid:
            topic = self._subscription_mids.pop(mid, None)
            if topic is not None and failed:
                self.subscriptions.pop(topic, None)
                await self.websockets.broadcast(
                    "error", {"message": f"El broker rechazó la suscripción: {topic}", "code": "subscription_rejected"}
                )
                await self._broadcast_status()
            return
        self.sys_restricted = failed
        if failed:
            await self.websockets.broadcast(
                "error",
                {"message": "Métricas $SYS no disponibles o acceso denegado.", "code": "sys_acl"},
            )
        await self._broadcast_status()

    def _on_message(self, generation: int, message) -> None:
        if generation != self._generation:
            return
        self._schedule(self._handle_message(generation, message))

    async def _handle_message(self, generation: int, message) -> None:
        if generation != self._generation:
            return
        payload = message.payload.decode("utf-8", errors="replace")
        is_json = False
        try:
            json.loads(payload)
            is_json = True
        except json.JSONDecodeError:
            pass
        timestamp = utc_timestamp()
        data = {
            "topic": message.topic,
            "payload": payload,
            "is_json": is_json,
            "qos": message.qos,
            "retain": message.retain,
        }
        if message.topic.startswith("$SYS/broker/"):
            metric_name = message.topic.removeprefix("$SYS/broker/")
            self.metrics[metric_name] = payload
            await self.websockets.broadcast(
                "sys_metric", {"topic": message.topic, "value": payload}
            )
            await self._broadcast_status()
            if not any(
                mqtt.topic_matches_sub(topic, message.topic) for topic in self.subscriptions
            ):
                return
        stored = {"timestamp": timestamp, **data}
        self.database.save_message(stored)
        await self.websockets.broadcast("mqtt_message", stored)

    async def _broadcast_status(self) -> None:
        await self.websockets.broadcast("connection_status", self.status())
