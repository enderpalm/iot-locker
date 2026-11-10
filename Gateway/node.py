"""Sensor node relay. The ESP32 (latches, door switches, load cells, IMU) never talks MQTT: it talks I2C to the
Pi, and this module publishes the node's topics for it (docs/mqtt-topics.md section 3, names unchanged):
  publishes  locker/node/ack, door, telemetry (QoS 0), status (retained), locker/alert/<type>
  subscribes locker/node/cmd (QoS 0, see gateway.run)

The I2C seam (the ESP32 teammate's part) is a link object with:
  fw: str
  read() -> {"weight_g": {"1": g, "2": g}, "doors": {door: closed}, "locks": {door: "locked"|"unlocked"},
             "tilt_deg": float, "shake": bool}                      raises OSError when the bus fails
  unlock(door, ttl_s) -> {"ok": bool, "state": "locked"|"unlocked", "reason": None|"interlock"|"door_open"|"fault"}
  lock(door) -> same shape
The ESP32 keeps its own interlock and relocks by itself when the door closes or ttl_s runs out."""
import asyncio
import copy
import logging
import math
import os
import time
from datetime import UTC, datetime

import aiomqtt

e = os.environ.get
NODE_I2C_ADDR = e("NODE_I2C_ADDR", "")   # empty = no node, fake = in-memory node for plumbing tests
NODE_POLL_S = 0.2                 # fast enough that a door open+close is never missed between reads
TELEMETRY_EVERY_S = 1.0
NODE_FAIL_READS = 3               # this many failed reads in a row = node offline
STATUS_EVERY_S = 30               # re-announce node/status, so a late bridge "offline" (gateway will) heals
DOORS = ("c1_out", "c1_in", "c2_out", "c2_in")
CMD_MAX_AGE_S = 5                 # the bridge gives up after ACK_TIMEOUT_S = 5 s anyway
DOOR_OPEN_ALERT_S = 120           # mqtt-topics.md section 5
TILT_ALERT_DEG = float(e("TILT_ALERT_DEG", "20"))   # tune on the mounted locker

log = logging.getLogger("node")


# ---- pure rules (tested in tests/test_node.py) -------------------------------
def cmd_fresh(m: dict, now: datetime) -> bool:
    """A command counts only within CMD_MAX_AGE_S of its ts, so nothing replayed after a reconnect unlocks."""
    try:
        return abs((now - datetime.fromisoformat(m["ts"])).total_seconds()) <= CMD_MAX_AGE_S
    except (KeyError, TypeError, ValueError):
        return False


def changes(prev: dict | None, cur: dict) -> list[tuple[str, dict]]:
    """Door changes, then latches that relocked by themselves (doors first: the bridge needs the close first)."""
    if prev is None:
        return []
    out = [("door", {"door": d, "closed": cur["doors"][d]}) for d in DOORS if cur["doors"][d] != prev["doors"][d]]
    out += [("ack", {"request_id": None, "door": d, "state": "locked", "ok": True, "reason": None})
            for d in DOORS if prev["locks"][d] == "unlocked" and cur["locks"][d] == "locked"]
    return out


def _tampered(s: dict) -> bool:
    return s["tilt_deg"] >= TILT_ALERT_DEG or bool(s["shake"])


def alerts(prev: dict | None, cur: dict, open_since: dict[str, float], now: float) -> list[dict]:
    """forced_door, door_left_open and tamper from raw ESP32 state. Updates open_since (door -> time opened)."""
    out = []
    for d in DOORS:
        if cur["doors"][d]:
            open_since.pop(d, None)
            continue
        if prev and prev["doors"][d] and prev["locks"][d] == "locked" and cur["locks"][d] == "locked":
            out.append({"type": "forced_door", "door": d, "detail": "door opened while its latch was locked"})
        if now - open_since.setdefault(d, now) >= DOOR_OPEN_ALERT_S:
            out.append({"type": "door_left_open", "door": d, "detail": f"open for {DOOR_OPEN_ALERT_S} s"})
            open_since[d] = math.inf          # once per opening
    if _tampered(cur) and not (prev and _tampered(prev)):
        out.append({"type": "tamper", "door": None,
                    "detail": f"tilt {cur['tilt_deg']} deg" + (", shake" if cur["shake"] else "")})
    return out


# ---- links -------------------------------------------------------------------
class FakeNode:
    """In-memory ESP32 for plumbing tests (NODE_I2C_ADDR=fake). Checks the interlock like the real one.
    ponytail: no ttl relock and no door playback; tests and tools flip doors/locks by hand."""
    fw = "fake"

    def __init__(self):
        self.doors = {d: True for d in DOORS}
        self.locks = {d: "locked" for d in DOORS}
        self.weight_g = {"1": 0.0, "2": 0.0}
        self.tilt_deg, self.shake = 0.0, False

    def read(self) -> dict:
        return copy.deepcopy({"weight_g": self.weight_g, "doors": self.doors, "locks": self.locks,
                              "tilt_deg": self.tilt_deg, "shake": self.shake})

    def unlock(self, door: str, ttl_s: int) -> dict:
        c = door[:2]
        other = f"{c}_in" if door.endswith("_out") else f"{c}_out"
        if not (self.doors[f"{c}_out"] and self.doors[f"{c}_in"] and self.locks[other] == "locked"):
            return {"ok": False, "state": self.locks[door], "reason": "interlock"}
        self.locks[door] = "unlocked"
        return {"ok": True, "state": "unlocked", "reason": None}

    def lock(self, door: str) -> dict:
        self.locks[door] = "locked"
        return {"ok": True, "state": "locked", "reason": None}


def open_node():
    if not NODE_I2C_ADDR:
        return log.info("NODE_I2C_ADDR empty: no sensor node, locker/node/* not sent")
    if NODE_I2C_ADDR == "fake":
        return FakeNode()
    # ponytail: the I2C link is the ESP32 teammate's part; it must meet the seam in the module docstring
    raise NotImplementedError("I2C link to the ESP32 not written yet")


# ---- relay -------------------------------------------------------------------
class Node:
    def __init__(self, link):
        self.link, self.lock = link, asyncio.Lock()   # one I2C transaction at a time
        self.prev: dict | None = None
        self.online: bool | None = None               # unknown until the first read
        self.fails, self.next_tel, self.next_status = 0, 0.0, 0.0
        self.open_since: dict[str, float] = {}

    async def _send(self, gw, topic: str, payload: dict, qos=1, retain=False):
        # ponytail: node messages are dropped while MQTT is down; the next telemetry carries the current
        # doors and locks. Add an outbox if a missed door event ever matters.
        if gw.client is None:
            return
        try:
            await gw.pub(topic, payload, retain=retain, qos=qos)
        except aiomqtt.MqttError:
            pass

    async def announce(self, gw):
        """Current node status, retained. Called on every (re)connect and on every change."""
        if self.online is not None:
            await self._send(gw, "locker/node/status",
                             {"online": True, "fw": self.link.fw} if self.online else {"online": False}, retain=True)

    async def _status(self, gw, online: bool, now: float):
        if online != self.online or now >= self.next_status:
            self.online, self.next_status = online, now + STATUS_EVERY_S
            await self.announce(gw)

    async def on_cmd(self, gw, m: dict):
        now = datetime.now(UTC)
        if not cmd_fresh(m, now):
            try:
                age = f"{(now - datetime.fromisoformat(m['ts'])).total_seconds():.0f}"
            except (KeyError, TypeError, ValueError):
                age = "unknown"
            return log.warning("dropped stale node/cmd (age %s s): %s", age, m.get("request_id"))
        door, cmd = m.get("door"), m.get("cmd")
        if door not in DOORS or cmd not in ("unlock", "lock"):
            return log.warning("bad node/cmd %s", m)
        try:
            async with self.lock:
                if cmd == "unlock":
                    r = await asyncio.to_thread(self.link.unlock, door, int(m.get("ttl_s", 60)))
                else:
                    r = await asyncio.to_thread(self.link.lock, door)
        except OSError:
            r = {"ok": False, "state": "locked", "reason": "fault"}
        if self.prev:
            self.prev["locks"][door] = r["state"]   # acked here, so the next diff doesn't report it again
        await self._send(gw, "locker/node/ack", {"request_id": m.get("request_id"), "door": door,
                                                 "state": r["state"], "ok": r["ok"], "reason": r["reason"]})
        if r["reason"] == "interlock":
            await self._send(gw, "locker/alert/interlock_fault",
                             {"type": "interlock_fault", "door": door, "detail": "node refused unlock"})

    async def tick(self, gw, now: float):
        try:
            async with self.lock:
                cur = await asyncio.to_thread(self.link.read)
        except OSError:
            self.fails += 1
            if self.fails >= NODE_FAIL_READS:
                await self._status(gw, False, now)
            return
        self.fails = 0
        await self._status(gw, True, now)
        for kind, p in changes(self.prev, cur):
            await self._send(gw, f"locker/node/{kind}", p)
        for a in alerts(self.prev, cur, self.open_since, now):
            await self._send(gw, f"locker/alert/{a['type']}", a)
        if now >= self.next_tel:
            self.next_tel = now + TELEMETRY_EVERY_S
            await self._send(gw, "locker/node/telemetry", dict(cur), qos=0)
        self.prev = cur

    async def loop(self, gw):
        while True:
            try:
                await self.tick(gw, time.monotonic())
            except Exception:
                log.exception("node tick failed")
                await asyncio.sleep(1)
            await asyncio.sleep(NODE_POLL_S)
