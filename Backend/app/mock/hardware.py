"""Fake sensor node and gateway. They speak the payloads in docs/mqtt-topics.md, so the real bridge runs unchanged."""
import asyncio
import random
import uuid

import httpx

from app import bus, db, settings
from app.auth import ApiError
from app.bridge import _spawn   # keeps a reference, so the loop cannot drop a running playback

SCENARIO = "drop_ok"
DOORS = ("c1_out", "c1_in", "c2_out", "c2_in")
weight = {1: 0.0, 2: 0.0}
closed = {d: True for d in DOORS}
locks = {d: "locked" for d in DOORS}
tilt = 0.8

FLOWS = {"drop_ok", "drop_door_not_opened", "drop_no_weight", "locker_full", "interlock_refused",
         "pickup_ok", "pickup_parcel_left"}
ALERTS = {"forced_door": ("forced_door", "c1_out"), "door_left_open": ("door_left_open", "c1_in"),
          "tilt": ("tamper", None), "after_hours_motion": ("after_hours_motion", None)}
DEVICES = ("node", "gateway", "camera", "liveness_service", "bridge")


def delay():
    return random.uniform(0.5, 2.0)


async def _ack(door, state, request_id=None, ok=True, reason=None):
    locks[door] = state if ok else locks[door]
    await bus.publish("locker/node/ack", {"request_id": request_id, "door": door, "state": locks[door],
                                          "ok": ok, "reason": reason})


async def _door(door, is_closed):
    closed[door] = is_closed
    await bus.publish("locker/node/door", {"door": door, "closed": is_closed})


async def _play(door, request_id):
    c, outside = int(door[1]), door.endswith("_out")
    other = f"c{c}_{'in' if outside else 'out'}"
    await asyncio.sleep(delay())
    if SCENARIO == "interlock_refused" or not closed[other] or locks[other] != "locked":
        await _ack(door, "locked", request_id, ok=False, reason="interlock")
        await bus.publish("locker/alert/interlock_fault", {"type": "interlock_fault", "door": door,
                                                           "detail": "interlock refused unlock"})
        return
    await _ack(door, "unlocked", request_id)
    if SCENARIO == "drop_door_not_opened":
        await asyncio.sleep(min(settings.TTL_S, 5))   # shortened ttl so the timeout is visible
        return await _ack(door, "locked")
    await asyncio.sleep(delay())
    await _door(door, False)
    await asyncio.sleep(delay())
    if outside and SCENARIO != "drop_no_weight":
        weight[c] = round(random.uniform(300, 1500), 1)
    if not outside and SCENARIO != "pickup_parcel_left":
        weight[c] = 0.0
    await asyncio.sleep(delay())
    await _door(door, True)
    await _ack(door, "locked")


async def on_cmd(_topic, m):
    if m.get("cmd") == "unlock":
        _spawn(_play(m["door"], m["request_id"]))
    elif m.get("cmd") == "lock":
        await _ack(m["door"], "locked", m["request_id"])


async def _enroll_fetch(m):
    """Fake gateway: pull the photos from the API like the real one, pretend each one embeds."""
    await asyncio.sleep(delay())
    try:
        async with httpx.AsyncClient(timeout=10) as h:
            photos = (await h.get(m["url"])).raise_for_status().json()["photos"]
    except httpx.HTTPError:
        return await _progress(m, "failed", reason="fetch_failed")
    if SCENARIO == "enroll_phone_failed":
        return await _progress(m, "failed", stored=0, reason="no_face_found")
    await _progress(m, "done", stored=len(photos))


async def _progress(m, state, stored=None, reason=None):
    await bus.publish("locker/gateway/enroll/progress", {"request_id": m["request_id"], "user_id": m["user_id"],
                                                        "state": state, "stored": stored, "reason": reason})


async def on_enroll_cmd(_topic, m):
    if m.get("cmd") == "fetch":
        _spawn(_enroll_fetch(m))   # don't block the bus while the HTTP call runs
    elif m.get("cmd") == "capture":
        _spawn(_enroll_capture(m))


async def _enroll_capture(m):
    """Fake Pi camera: 5 shots with hints, then done (or failed under enroll_pi_failed)."""
    for step, hint in enumerate(("Look straight", "Turn left a little", "Turn right a little", "Chin up",
                                 "Chin down"), 1):
        await asyncio.sleep(delay() / 5)
        await bus.publish("locker/gateway/enroll/progress", {"request_id": m["request_id"], "user_id": m["user_id"],
                                                            "state": "capturing", "step": step, "of": 5, "hint": hint})
    if SCENARIO == "enroll_pi_failed":
        return await _progress(m, "failed", stored=0, reason="no_face_found")
    await _progress(m, "done", stored=5)


async def _send_telemetry():
    jitter = {c: (w + random.uniform(-0.5, 0.5) if w else random.uniform(0, 0.4)) for c, w in weight.items()}
    await bus.publish("locker/node/telemetry", {
        "weight_g": {str(c): round(w, 1) for c, w in jitter.items()}, "doors": dict(closed),
        "locks": dict(locks), "tilt_deg": tilt, "shake": False})


async def telemetry():
    while True:
        await _send_telemetry()
        await asyncio.sleep(1)


def scenario_names() -> list[str]:
    return sorted((FLOWS | set(ALERTS) | {"pickup_face_fail_x3", "enroll_phone_failed", "enroll_pi_failed",
                                          "enroll_pi_ok", "devices_up", "pickup_face_ok", "pickup_liveness_fail"} | {f"device_down:{d}" for d in DEVICES}))


async def on_compartment(_topic, m):
    if m.get("state") == "free":   # emptied (collected, or wiped by the superadmin): nothing left on the scale
        weight[m["compartment"]] = 0.0


async def set_scenario(name: str):
    global SCENARIO, tilt
    if name in FLOWS:
        SCENARIO = name
        if name == "locker_full":
            weight.update({1: 900.0, 2: 900.0})   # both read occupied, so the bridge finds no free compartment
        else:
            await _restore_weights()
        await _send_telemetry()   # the bridge sees the new weights before the next request
        return {"scenario": name}
    if name in ALERTS:
        t, door = ALERTS[name]
        if name == "tilt":
            tilt = 35.0
        await bus.publish(f"locker/alert/{t}", {"type": t, "door": door, "detail": f"mock {name}"})
        return {"alert": t}
    if name == "pickup_face_fail_x3":
        for n in (1, 2, 3):
            await bus.publish("locker/gateway/face", {"attempt_id": str(uuid.uuid4()), "attempt": n, "compared": 1,
                                                      "best_user_id": None, "score": 0.31, "match": False,
                                                      "liveness": {"result": "skipped"}, "final": n == 3,
                                                      "fps": 4.8, "latency_ms": 260})
        await bus.publish("locker/alert/face_failures", {"type": "face_failures", "door": None,
                                                         "detail": "3 failed attempts, use the link"})
        return {"face_attempts": 3}
    if name in ("pickup_face_ok", "pickup_liveness_fail"):
        o = await db.fetchrow("SELECT user_id FROM orders WHERE status = 'stored' ORDER BY stored_at LIMIT 1")
        if not o:
            raise ApiError(409, "nothing_waiting", "Store a parcel first, then try face pickup.")
        ok = name == "pickup_face_ok"
        SCENARIO = "drop_ok"   # a leftover pickup_parcel_left / interlock_refused would hijack the door playback
        await bus.publish("locker/gateway/face", {
            "attempt_id": str(uuid.uuid4()), "attempt": 1, "compared": 1, "best_user_id": o["user_id"],
            "score": 0.82, "match": True, "final": True, "fps": 4.8, "latency_ms": 910,
            "liveness": {"result": "pass" if ok else "fail", "score": 0.91 if ok else 0.2, "latency_ms": 640}})
        return {"face_attempt": "pass" if ok else "fail"}
    if name in ("enroll_phone_failed", "enroll_pi_failed", "enroll_pi_ok"):
        SCENARIO = name
        return {"scenario": name}
    if name.startswith("device_down:") and name.split(":")[1] in DEVICES:
        dev = name.split(":")[1]
        if dev in ("node", "gateway"):
            await bus.publish(f"locker/{dev}/status", {"online": False}, retain=True)
        else:
            await db.execute("UPDATE device_status SET online = false, last_seen = now() - interval '5 minutes' "
                             "WHERE device = $1", dev)
        return {"down": dev}
    if name == "devices_up":
        await _status()
        return {"up": True}
    raise ApiError(404, "unknown_scenario", f"Unknown scenario '{name}'.")


async def _restore_weights():
    rows = await db.fetch("SELECT id FROM compartments WHERE state IN ('stored', 'fault')")
    held = {r["id"] for r in rows}
    for c in weight:
        weight[c] = 850.0 if c in held else 0.0


async def _status():
    await bus.publish("locker/node/status", {"online": True, "fw": "mock"}, retain=True)
    await bus.publish("locker/gateway/status", {"online": True, "fw": "mock", "camera": "ok",
                                                "liveness_service": "ok"}, retain=True)


async def start() -> list[asyncio.Task]:
    await bus.subscribe("locker/node/cmd", on_cmd)
    await bus.subscribe("locker/gateway/enroll/cmd", on_enroll_cmd)
    await bus.subscribe("locker/event/compartment", on_compartment)
    await _restore_weights()
    await _status()
    return [asyncio.create_task(telemetry())]
