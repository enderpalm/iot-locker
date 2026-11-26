"""The bridge: owns compartment state and is the only publisher of hardware commands.
Run it as `python -m app.bridge`. Mock mode runs it in-process via `attach()`.

Flows covered: courier drop, pickup by link, pickup by face (match + liveness pass), admin takeout,
admin maintenance (unlock any door, mark a compartment free), face.delete passthrough, telemetry writer.
Phone enrollment: enroll.start with a url -> gateway/enroll/cmd fetch, gateway/enroll/progress -> event/enroll.
Pi-camera enrollment: enroll.start without a url -> gateway/enroll/cmd capture.
"""
import asyncio
import logging
import time
import uuid
from collections import deque
from dataclasses import dataclass, field

from app import bus, db, settings
from app.auth import new_token
from app.notify import (alert_buttons, alert_card, channel, device_card, freed_card, maint_card, mention, notify,
                        stored_card)

log = logging.getLogger("bridge")


# ---- pure decisions (tested in tests/test_bridge.py) -----------------------
def _doors_closed(tel, c):
    return tel["doors"].get(f"c{c}_out") and tel["doors"].get(f"c{c}_in")


def interlock_ok(tel: dict | None, locks: dict, door: str) -> bool:
    """Unlock only with both doors of the compartment closed and its other latch locked. Unknown = no."""
    if not tel:
        return False
    c = int(door[1])
    other = f"c{c}_in" if door.endswith("_out") else f"c{c}_out"
    return bool(_doors_closed(tel, c)) and locks.get(other) == "locked"


def face_unlock_ok(m: dict) -> bool:
    """A face unlocks only with a match, a passed liveness check and a known user."""
    return (m.get("match") is True and (m.get("liveness") or {}).get("result") == "pass"
            and isinstance(m.get("best_user_id"), int))


def pick_compartment(comps: dict[int, dict], tel: dict | None) -> int | None:
    """First compartment that is free, has both doors closed and reads empty. No telemetry = no pick."""
    if not tel:
        return None
    for c in sorted(comps):
        w = tel["weight_g"].get(str(c))
        if (comps[c]["state"] == "free" and _doors_closed(tel, c) and w is not None
                and abs(w - comps[c]["empty_weight_g"]) < settings.PRESENT_G):
            return c
    return None


def settled_weight(samples, now: float, stable_s=settings.STABLE_S, tol=settings.STABLE_TOL_G) -> float | None:
    """Mean of the last `stable_s` seconds if they span the whole window and stay within `tol` grams."""
    window = [g for t, g in samples if t >= now - stable_s]
    if not window or not any(t <= now - stable_s for t, _ in samples):
        return None
    if max(window) - min(window) > tol:
        return None
    return sum(window) / len(window)


# ---- runtime state ---------------------------------------------------------
@dataclass
class Job:
    kind: str                 # drop | pickup | takeout | maint (admin maintenance unlock: state is left alone)
    order_id: int
    compartment: int
    door: str
    request_id: str
    user_id: int | None = None
    method: str = "link"             # face | link
    attempt_id: str | None = None    # face attempt that started this job
    session_id: str | None = None
    unlocked: bool = False
    opened: bool = False
    closed_at: float | None = None   # monotonic time the door closed after being opened


@dataclass
class State:
    tel: dict | None = None
    locks: dict = field(default_factory=dict)
    samples: dict = field(default_factory=lambda: {1: deque(maxlen=50), 2: deque(maxlen=50)})
    jobs: dict[int, Job] = field(default_factory=dict)


S = State()
_tasks: set[asyncio.Task] = set()   # the loop keeps only weak references: hold background tasks until done


def _spawn(coro) -> asyncio.Task:
    t = asyncio.create_task(coro)
    _tasks.add(t)
    t.add_done_callback(_tasks.discard)
    return t


NO_WEIGHT_AFTER_S = 10   # door closed this long without a settled parcel = no_weight alert
ACK_TIMEOUT_S = 5


# ---- helpers ---------------------------------------------------------------
async def _flow(job: Job, result: str, **extra):
    if job.method == "face" and result == "error":   # never touch the order's pickup page; the gateway gets the answer
        return await bus.publish("locker/gateway/feedback", {"attempt_id": job.attempt_id, "result": "denied",
                                                              "compartment": job.compartment or None})
    await bus.publish("locker/event/flow", {"flow": job.kind, "order_id": job.order_id,
                                             "session_id": job.session_id, "compartment": job.compartment,
                                             "door": job.door or None, "result": result, **extra})


async def _set_comp(c: int, state: str, order_id: int | None):
    await db.execute("UPDATE compartments SET state = $2, order_id = $3, updated_at = now() WHERE id = $1",
                     c, state, order_id)
    await bus.publish("locker/event/compartment", {"compartment": c, "state": state, "order_id": order_id})


async def _log(type, order_id=None, compartment=None, actor_id=None, **detail):
    await db.execute("INSERT INTO events (type, order_id, compartment, actor_id, detail) VALUES ($1,$2,$3,$4,$5)",
                     type, order_id, compartment, actor_id, detail)


async def _order_event(order_id, status, user_id, compartment, **extra):
    await bus.publish("locker/event/order", {"order_id": order_id, "status": status, "user_id": user_id,
                                              "compartment": compartment, **extra})


async def publish_waiting():
    rows = await db.fetch("SELECT id AS order_id, user_id, compartment FROM orders "
                          "WHERE status = 'stored' ORDER BY stored_at")
    await bus.publish("locker/gateway/waiting", {"waiting": rows}, retain=True)


async def _comps():
    rows = await db.fetch("SELECT id, state, empty_weight_g FROM compartments")
    return {r["id"]: r for r in rows if r["id"] not in S.jobs}


async def _unlock(job: Job) -> bool:
    if not interlock_ok(S.tel, S.locks, job.door):
        await bus.publish("locker/alert/interlock_fault", {
            "type": "interlock_fault", "door": job.door,
            "detail": "bridge refused unlock: doors not closed or other latch not locked"})
        if job.kind == "drop":
            await db.execute("UPDATE drop_sessions SET status = 'aborted' WHERE id = $1", job.session_id)
        await _flow(job, "error", reason="interlock")
        return False
    S.jobs[job.compartment] = job
    await bus.publish("locker/node/cmd", {"request_id": job.request_id, "cmd": "unlock",
                                           "door": job.door, "ttl_s": settings.TTL_S})

    async def ack_watchdog():
        await asyncio.sleep(ACK_TIMEOUT_S)
        if S.jobs.get(job.compartment) is job and not job.unlocked:
            S.jobs.pop(job.compartment)
            await _flow(job, "error", reason="node_unavailable")
    _spawn(ack_watchdog())
    return True


async def _inside_unlock(kind: str, o, request_id: str, *, method: str = "link",
                         attempt_id: str | None = None, admin_id=None) -> str | None:
    """Start an inside-door unlock for the stored order `o` (None = not stored). Returns the refusal reason, or None."""
    job = Job(kind, o["id"] if o else 0, o["compartment"] if o else 0, "", request_id,
              user_id=o["user_id"] if o else None, method=method, attempt_id=attempt_id)
    if not o:
        await _flow(job, "error", reason="order_not_stored")
        return "order_not_stored"
    # One inside door at a time per person, and never a compartment that is already busy.
    if o["compartment"] in S.jobs or any(j.user_id == o["user_id"] and j.kind != "drop"
                                         for j in S.jobs.values()):
        await _flow(job, "error", reason="busy")
        return "busy"
    job.door = f"c{o['compartment']}_in"
    job.session_id = str(admin_id) if kind == "takeout" else None
    return None if await _unlock(job) else "interlock"


# ---- web/request -----------------------------------------------------------
async def on_request(_topic, m):
    t = m.get("type")
    if t == "drop.start":
        o = await db.fetchrow("SELECT id, user_id FROM orders WHERE id = $1 AND status = 'created' "
                              "AND code_expires_at > now()", m["order_id"])
        job = Job("drop", m["order_id"], 0, "", m["request_id"], session_id=m.get("session_id"))
        if not o or any(j.order_id == o["id"] for j in S.jobs.values()):
            return await _flow(job, "error", reason="order_not_available")
        c = pick_compartment(await _comps(), S.tel)
        if c is None:
            await db.execute("UPDATE drop_sessions SET status = 'full' WHERE id = $1", job.session_id)
            return await _flow(job, "full")
        job.compartment, job.door, job.user_id = c, f"c{c}_out", o["user_id"]
        await _unlock(job)

    elif t in ("pickup.unlock", "admin.takeout"):
        cond = "o.overdue_at IS NOT NULL" if t == "admin.takeout" else "true"
        o = await db.fetchrow(f"SELECT id, user_id, compartment FROM orders o WHERE id = $1 "
                              f"AND status = 'stored' AND {cond}", m["order_id"])
        await _inside_unlock("takeout" if t == "admin.takeout" else "pickup", o, m["request_id"],
                             admin_id=m.get("admin_id"))

    elif t == "admin.unlock":   # maintenance: any door, still behind the interlock, compartment state untouched
        c = int(m["door"][1])
        job = Job("maint", 0, c, m["door"], m["request_id"], session_id=str(m.get("admin_id")))
        if c in S.jobs:
            return await _flow(job, "error", reason="busy")
        await _unlock(job)

    elif t == "admin.free":   # maintenance: the admin emptied the compartment by hand (clears a fault)
        c, admin = m["compartment"], m.get("admin_id")
        job = Job("maint", 0, c, "", m["request_id"], session_id=str(admin))
        if c in S.jobs:
            return await _flow(job, "error", reason="busy")
        comp = await db.fetchrow("SELECT state, order_id FROM compartments WHERE id = $1", c)
        oid, outcome = comp["order_id"], None
        # A stored parcel, or one an unconfirmed drop left inside (parcel=true), goes to the front desk.
        # An unconfirmed drop the admin found empty: the order stays open for the courier to try again.
        if oid and (comp["state"] == "stored" or m.get("parcel")):
            outcome = await _admin_removed(oid, c, admin)
        else:
            await _set_comp(c, "free", None)
            if oid and comp["state"] == "fault":
                outcome = await _not_delivered(oid)
        channel("log", maint_card(f"Compartment {c} marked free", await mention(admin), oid, outcome))
        await _flow(job, "freed", order=outcome)

    elif t == "admin.wipe":   # the API already emptied the tables; drop what only the bridge remembers
        S.jobs.clear()
        for c in (1, 2):
            await _set_comp(c, "free", None)
        await publish_waiting()
        await _log("admin.wipe", actor_id=m.get("admin_id"))
    elif t == "alert.bad_codes":
        await bus.publish("locker/alert/bad_codes", {"type": "bad_codes", "door": None,
                                                     "detail": m.get("detail", "3 wrong codes")})
    elif t == "face.delete":
        await bus.publish("locker/gateway/enroll/cmd", {"request_id": m["request_id"], "cmd": "delete",
                                                        "user_id": m["user_id"]})
    elif t == "enroll.start":
        await _log("enroll.start", detail_user=m.get("user_id"))
        if m.get("url"):   # phone photos: the gateway pulls them from the API
            await bus.publish("locker/gateway/enroll/cmd", {"request_id": m["request_id"], "cmd": "fetch",
                                                            "user_id": m["user_id"], "url": m["url"]})
        else:   # admin at the desk: the gateway takes 5 shots with the Pi camera
            # ponytail: doesn't refuse while the camera is busy with a pickup (mqtt-topics §4b), add with the camera loop
            await bus.publish("locker/gateway/enroll/cmd", {"request_id": m["request_id"], "cmd": "capture",
                                                            "user_id": m["user_id"], "frames": 5})
    else:
        log.warning("unknown request %s", t)


# ---- node ------------------------------------------------------------------
def _job_for(door: str) -> Job | None:
    j = S.jobs.get(int(door[1]))
    return j if j and j.door == door else None


async def _latch(door: str, state: str | None):
    """Track a latch, and record each change in telemetry_doors: the admin pages read the latest row per door."""
    if not state or S.locks.get(door) == state:
        return
    S.locks[door] = state
    closed = (S.tel or {}).get("doors", {}).get(door)
    if closed is not None:
        await db.execute("INSERT INTO telemetry_doors (ts, door, closed, locked) VALUES (now(), $1, $2, $3)",
                         door, closed, state == "locked")


async def on_ack(_topic, m):
    await _latch(m["door"], m.get("state"))
    job = _job_for(m["door"])
    if not job:
        return
    if not m.get("ok", True):
        S.jobs.pop(job.compartment)
        if job.kind == "drop":
            await db.execute("UPDATE drop_sessions SET status = 'aborted' WHERE id = $1", job.session_id)
        return await _flow(job, "error", reason=m.get("reason") or "refused")
    if m["state"] == "unlocked" and m.get("request_id") == job.request_id:
        job.unlocked = True
        if job.kind == "maint":
            channel("log", maint_card(f"Door {job.door} unlocked", await mention(job.session_id)))
            await _flow(job, "unlocked")
        elif job.kind == "drop":
            await _set_comp(job.compartment, "unlocked_outside", job.order_id)
            await db.execute("UPDATE drop_sessions SET status = 'assigned', compartment = $2 WHERE id = $1",
                             job.session_id, job.compartment)
            await _flow(job, "compartment_assigned")
        else:
            await _set_comp(job.compartment, "open_inside", job.order_id)
            await _flow(job, "unlocked")
            if job.method == "face":
                await bus.publish("locker/gateway/feedback", {"attempt_id": job.attempt_id, "result": "unlocked",
                                                              "compartment": job.compartment})
                await db.execute("UPDATE face_attempts SET order_id = $2 WHERE attempt_id = $1",
                                 uuid.UUID(job.attempt_id), job.order_id)
    elif m["state"] == "locked" and job.unlocked and not job.opened:
        # Node relocked by itself: the door was never opened within ttl_s.
        S.jobs.pop(job.compartment)
        if job.kind == "maint":
            await _flow(job, "timeout")
        elif job.kind == "drop":
            await _set_comp(job.compartment, "free", None)
            await db.execute("UPDATE drop_sessions SET status = 'timeout' WHERE id = $1", job.session_id)
            await _flow(job, "timeout")
        else:
            await _set_comp(job.compartment, "stored", job.order_id)
            await _flow(job, "error", reason="timeout")


async def on_door(_topic, m):
    await db.execute("INSERT INTO telemetry_doors (ts, door, closed, locked) VALUES (now(), $1, $2, $3)",
                     m["door"], m["closed"], S.locks.get(m["door"]) == "locked" if m["door"] in S.locks else None)
    if S.tel:
        S.tel["doors"][m["door"]] = m["closed"]
    job = _job_for(m["door"])
    if not job or not job.unlocked:
        return
    if not m["closed"]:
        job.opened, job.closed_at = True, None
    elif job.opened:
        job.closed_at = time.monotonic()
        if job.kind == "drop":
            await _flow(job, "door_closed")


async def on_telemetry(_topic, m):
    S.tel = m
    for door, state in m.get("locks", {}).items():
        await _latch(door, state)
    now = time.monotonic()
    for c, g in m.get("weight_g", {}).items():
        S.samples[int(c)].append((now, g))
        await db.execute("INSERT INTO telemetry_weight (ts, compartment, grams) VALUES (now(), $1, $2)", int(c), g)
    if "tilt_deg" in m or "shake" in m:
        await db.execute("INSERT INTO telemetry_env (ts, tilt_deg, shake) VALUES (now(), $1, $2)",
                         m.get("tilt_deg"), m.get("shake"))
    for job in list(S.jobs.values()):
        await _check_done(job, now)


async def _check_done(job: Job, now: float):
    if job.closed_at is None or S.locks.get(job.door) != "locked":
        return
    comp = await db.fetchrow("SELECT state, order_id, empty_weight_g FROM compartments WHERE id = $1", job.compartment)
    empty = comp["empty_weight_g"]
    w = settled_weight(S.samples[job.compartment], now)
    present = w is not None and w >= empty + settings.PRESENT_G
    gone = w is not None and abs(w - empty) < settings.PRESENT_G
    waited = now - job.closed_at > NO_WEIGHT_AFTER_S

    if job.kind == "maint":
        return await _maint_done(job, comp, w, present, gone, waited)
    if job.kind == "drop":
        if present:
            S.jobs.pop(job.compartment)
            await _stored(job, w)
        elif waited and gone:
            # The scale settled on empty: the courier closed the door without a parcel.
            # Free again, and the order keeps its code so the courier can try again.
            S.jobs.pop(job.compartment)
            await _set_comp(job.compartment, "free", None)
            await db.execute("UPDATE drop_sessions SET status = 'timeout' WHERE id = $1", job.session_id)
            await _log("drop.empty", job.order_id, job.compartment)
            await _flow(job, "error", reason="no_parcel")
        elif waited:
            # The scale never settled: held as unconfirmed, not given to another courier until an admin looks.
            S.jobs.pop(job.compartment)
            await _set_comp(job.compartment, "fault", job.order_id)
            await bus.publish("locker/alert/no_weight", {"type": "no_weight", "door": job.door,
                                                         "detail": f"order {job.order_id}"})
            await _flow(job, "error", reason="no_weight")
    else:
        if gone:
            S.jobs.pop(job.compartment)
            await _collected(job)
        elif present:
            S.jobs.pop(job.compartment)   # door closed with the parcel still inside: stays stored
            await _set_comp(job.compartment, "stored", job.order_id)
            await _flow(job, "error", reason="parcel_still_inside")


async def _stored(job: Job, grams: float):
    raw, h = new_token()
    o = await db.fetchrow("UPDATE orders SET status = 'stored', stored_at = now(), compartment = $2, "
                          # expired: the code ran out while the parcel sat in a fault compartment, found by maintenance
                          "pickup_token_hash = $3 WHERE id = $1 AND status IN ('created', 'expired') RETURNING user_id",
                          job.order_id, job.compartment, h)
    if not o:
        log.error("order %s vanished while storing", job.order_id)
        return await _set_comp(job.compartment, "fault", job.order_id)
    await _set_comp(job.compartment, "stored", job.order_id)
    await db.execute("UPDATE drop_sessions SET status = 'stored' WHERE id = $1", job.session_id)
    await _log("stored", job.order_id, job.compartment, weight_g=round(grams))
    await notify(o["user_id"], "parcel_stored", f"Your parcel is in compartment {job.compartment}",
                 "Open it with your face at the locker, or use this one-time link.",
                 f"{settings.FRONTEND_URL}/pickup/{raw}", job.order_id)
    await _order_event(job.order_id, "stored", o["user_id"], job.compartment, weight_g=round(grams))
    channel("log", stored_card(job.order_id, job.compartment))
    await _flow(job, "stored")
    await publish_waiting()


async def _collected(job: Job):
    status, method = ("removed_by_admin", "admin") if job.kind == "takeout" else ("collected", job.method)
    o = await db.fetchrow("UPDATE orders SET status = $2, collected_at = now(), collected_method = $3, "
                          "removed_by = $4 WHERE id = $1 AND status = 'stored' "
                          "RETURNING user_id, extract(epoch FROM collected_at - stored_at) AS secs",
                          job.order_id, status, method, int(job.session_id) if job.kind == "takeout" else None)
    await _set_comp(job.compartment, "free", None)
    await _log(status, job.order_id, job.compartment, method=method)
    if o:
        if job.kind == "takeout":
            await notify(o["user_id"], "takeout", "An admin took your parcel out of the locker",
                         "It was overdue. Ask the front desk for it.", None, job.order_id)
        else:
            await notify(o["user_id"], "collected", "Parcel collected", None, None, job.order_id)
        await _order_event(job.order_id, status, o["user_id"], job.compartment)
        channel("log", freed_card(job.order_id, job.compartment, float(o["secs"] or 0), job.kind == "takeout"))
    await _flow(job, "collected")
    await publish_waiting()


# ---- maintenance: what happened to the order in the compartment ---------------
async def _maint_done(job: Job, comp, w, present: bool, gone: bool, waited: bool):
    """Closed and relocked after a maintenance unlock. If the compartment holds an order, the scale tells what
    the admin did: took a stored parcel out, or found an unconfirmed drop's parcel inside, or found it empty.
    No settled reading within NO_WEIGHT_AFTER_S: the order is left as it was."""
    oid = comp["order_id"]
    if oid and w is None and not waited:
        return   # wait for the scale
    S.jobs.pop(job.compartment)
    outcome = None
    if oid and comp["state"] == "stored" and gone:
        outcome = await _admin_removed(oid, job.compartment, int(job.session_id))
    elif oid and comp["state"] == "fault" and present:
        await _stored(Job("drop", oid, job.compartment, job.door, job.request_id), w)
        outcome = "stored"
    elif oid and comp["state"] == "fault" and gone:
        await _set_comp(job.compartment, "free", None)
        outcome = await _not_delivered(oid)
    if outcome:
        channel("log", maint_card(f"Compartment {job.compartment}: order resolved", await mention(job.session_id),
                                  oid, outcome))
    await _flow(job, "done", order=outcome)


async def _admin_removed(oid: int, c: int, admin) -> str | None:
    """An admin took the parcel out by hand: it waits at the front desk, and its owner is told."""
    o = await db.fetchrow("UPDATE orders SET status = 'removed_by_admin', compartment = $3, collected_at = now(), "
                          "collected_method = 'admin', removed_by = $2 WHERE id = $1 "
                          "AND status IN ('stored', 'created', 'expired') RETURNING user_id", oid, admin, c)
    await _set_comp(c, "free", None)
    if not o:
        return None
    await _log("removed_by_admin", oid, c, admin, method="maintenance")
    await notify(o["user_id"], "takeout", "An admin took your parcel out of the locker",
                 "Ask the front desk for it.", None, oid)
    await _order_event(oid, "removed_by_admin", o["user_id"], c)
    await publish_waiting()
    return "removed"


async def _not_delivered(oid: int) -> str | None:
    """An unconfirmed drop turned out empty: the order stays open with its code, and its owner is told.
    Its code may have expired while the compartment waited in fault: then the owner needs a new order."""
    o = await db.fetchrow("SELECT user_id, status FROM orders WHERE id = $1 AND status IN ('created', 'expired')", oid)
    if not o:
        return None
    retry = ("The courier can try again with the same code." if o["status"] == "created"
             else "Its code has expired, so create a new order for the courier.")
    await notify(o["user_id"], "alert", "Your parcel was not delivered",
                 f"The compartment was empty after the courier's drop-off. {retry}", None, oid)
    return "not_delivered"


# ---- status, alerts, gateway readings --------------------------------------
async def on_status(topic, m):
    dev = topic.split("/")[1]   # node | gateway
    was = await db.fetchval("SELECT online FROM device_status WHERE device = $1", dev)
    if was is not None and was != bool(m.get("online")):   # None = first report: no card
        channel("alert", device_card(dev, bool(m.get("online"))))
    await db.execute("UPDATE device_status SET online = $2, last_seen = now(), detail = $3 WHERE device = $1",
                     dev, bool(m.get("online")), m)
    if dev == "gateway":
        for sub in ("camera", "liveness_service"):
            if sub in m:
                await db.execute("UPDATE device_status SET online = $2, last_seen = now() WHERE device = $1",
                                 sub, m[sub] == "ok" and bool(m.get("online")))
        if not m.get("online"):
            # The ESP32 node talks I2C to the Pi only, so the gateway's last will covers it too.
            # The Pi republishes the real node status when it comes back.
            await bus.publish("locker/node/status", {"online": False}, retain=True)


async def on_alert(topic, m):
    try:
        aid = await db.fetchval("INSERT INTO alerts (type, door, detail) VALUES ($1, $2, $3) RETURNING id",
                                topic.split("/")[2], m.get("door"), m.get("detail"))
        channel("alert", alert_card({**m, "type": topic.split("/")[2]}), alert_buttons(aid))
    except Exception:
        log.exception("bad alert %s", m)


async def on_env(topic, m):
    if topic.endswith("presence"):
        await db.execute("INSERT INTO telemetry_env (ts, present) VALUES (now(), $1)", m.get("present"))
    else:
        # ponytail: the Pi has no LED any more, so led_on is NULL from now on; drop the column if nothing reads it
        await db.execute("INSERT INTO telemetry_env (ts, lux, led_on) VALUES (now(), $1, $2)",
                         m.get("lux"), m.get("led_on"))


async def on_face(_topic, m):
    if any(j.attempt_id == m["attempt_id"] for j in S.jobs.values()):
        return   # QoS 1 duplicate of an attempt already being handled
    lv = m.get("liveness") or {}
    await db.execute("INSERT INTO face_attempts (ts, attempt_id, attempt_no, compared, score, match, "
                     "liveness_result, liveness_score, latency_ms) VALUES (now(),$1,$2,$3,$4,$5,$6,$7,$8)",
                     uuid.UUID(m["attempt_id"]), m.get("attempt", 1), m.get("compared", 0), m.get("score"),
                     bool(m.get("match")), lv.get("result", "skipped"), lv.get("score"), lv.get("latency_ms"))
    if not face_unlock_ok(m):
        return
    o = await db.fetchrow("SELECT id, user_id, compartment FROM orders WHERE user_id = $1 AND status = 'stored' "
                          "ORDER BY stored_at LIMIT 1", m["best_user_id"])
    await _inside_unlock("pickup", o, m["attempt_id"], method="face", attempt_id=m["attempt_id"])   # refusals answer via _flow


async def on_enroll_progress(_topic, m):
    await bus.publish("locker/event/enroll", {k: m.get(k) for k in
                                             ("request_id", "user_id", "state", "stored", "step", "of", "hint",
                                              "reason")})


async def heartbeat():
    while True:
        await db.execute("UPDATE device_status SET online = true, last_seen = now() WHERE device = 'bridge'")
        await asyncio.sleep(10)


async def attach():
    """Register handlers and recover from a restart. Jobs do not survive a restart, and the node
    relocks on its own ttl, so half-open compartments fall back to their resting state (fail-secure)."""
    await db.execute("UPDATE compartments SET state = 'free', order_id = NULL WHERE state = 'unlocked_outside'")
    await db.execute("UPDATE compartments SET state = 'stored' WHERE state = 'open_inside'")
    for pattern, fn in (("locker/web/request", on_request), ("locker/node/ack", on_ack),
                        ("locker/node/door", on_door), ("locker/node/telemetry", on_telemetry),
                        ("locker/node/status", on_status), ("locker/gateway/status", on_status),
                        ("locker/gateway/presence", on_env), ("locker/gateway/light", on_env),
                        ("locker/gateway/face", on_face), ("locker/gateway/enroll/progress", on_enroll_progress),
                        ("locker/alert/+", on_alert)):
        await bus.subscribe(pattern, fn)
    _spawn(heartbeat())
    await publish_waiting()


async def main():
    logging.basicConfig(level=logging.INFO)
    await db.connect()
    task = bus.start("bridge")
    await attach()
    await task


if __name__ == "__main__":
    asyncio.run(main())
