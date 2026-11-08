"""MQTT in one place. `publish` and `subscribe` are the only entry points.
Mock mode swaps `backend` for an in-process one; nothing else changes."""
import asyncio
import json
import logging
from datetime import UTC, datetime

from app import settings

log = logging.getLogger("bus")


def now_iso():
    return datetime.now(UTC).isoformat()


def matches(pattern: str, topic: str) -> bool:
    p, t = pattern.split("/"), topic.split("/")
    for i, part in enumerate(p):
        if part == "#":
            return True
        if i >= len(t) or (part != "+" and part != t[i]):
            return False
    return len(p) == len(t)


class BrokerDown(Exception):
    pass


_handlers: list[tuple[str, object]] = []


async def dispatch(topic: str, payload: dict):
    for pattern, fn in list(_handlers):
        if matches(pattern, topic):
            try:
                await fn(topic, payload)
            except Exception:
                log.exception("handler for %s failed", topic)


class MqttBackend:
    def __init__(self, client_id: str):
        self.client_id = client_id
        self.client = None
        self.up = asyncio.Event()
        self.topics: set[str] = set()

    async def run(self, will: tuple[str, dict] | None = None):
        import aiomqtt

        w = aiomqtt.Will(will[0], json.dumps(will[1]), qos=1, retain=True) if will else None
        while True:
            try:
                async with aiomqtt.Client(settings.MQTT_HOST, settings.MQTT_PORT, identifier=self.client_id,
                                          username=settings.MQTT_USER or None,
                                          password=settings.MQTT_PASSWORD or None, will=w) as c:
                    self.client = c
                    self.up.set()
                    for t in self.topics:
                        await c.subscribe(t, qos=1)
                    async for m in c.messages:
                        try:
                            payload = json.loads(m.payload)
                        except ValueError:
                            log.warning("bad json on %s", m.topic)
                            continue
                        await dispatch(str(m.topic), payload)
            except aiomqtt.MqttError as err:
                self.client = None
                self.up.clear()
                log.warning("mqtt down (%s), retrying in 3 s", err)
                await asyncio.sleep(3)

    async def publish(self, topic, payload, retain=False):
        try:   # short grace period covers startup and quick reconnects
            await asyncio.wait_for(self.up.wait(), 3)
        except TimeoutError:
            raise BrokerDown()
        await self.client.publish(topic, json.dumps(payload), qos=1, retain=retain)

    async def subscribe(self, pattern):
        self.topics.add(pattern)
        if self.client:
            await self.client.subscribe(pattern, qos=1)


backend = None  # set by start() or by app.mock


async def publish(topic: str, payload: dict, retain: bool = False):
    payload.setdefault("ts", now_iso())
    await backend.publish(topic, payload, retain)


async def subscribe(pattern: str, fn):
    _handlers.append((pattern, fn))
    await backend.subscribe(pattern)


def start(client_id: str, will=None) -> asyncio.Task:
    global backend
    if backend is None:
        backend = MqttBackend(client_id)
    return asyncio.create_task(backend.run(will)) if isinstance(backend, MqttBackend) else None
