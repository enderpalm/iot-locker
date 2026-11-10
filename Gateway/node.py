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
import math
import os
from datetime import datetime

e = os.environ.get
DOORS = ("c1_out", "c1_in", "c2_out", "c2_in")
CMD_MAX_AGE_S = 5                 # the bridge gives up after ACK_TIMEOUT_S = 5 s anyway
DOOR_OPEN_ALERT_S = 120           # mqtt-topics.md section 5
TILT_ALERT_DEG = float(e("TILT_ALERT_DEG", "20"))   # tune on the mounted locker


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
