"""Face pickup handlers with a fake db and bus (no server, no pytest-asyncio)."""
import asyncio
import uuid

import pytest

from app import bridge
from app.bridge import Job, State, on_ack, on_face

DOORS = ("c1_out", "c1_in", "c2_out", "c2_in")
AID = str(uuid.uuid4())
OK = {"attempt_id": AID, "attempt": 1, "compared": 1, "best_user_id": 7, "score": 0.8, "match": True,
      "liveness": {"result": "pass", "score": 0.9, "latency_ms": 600}, "final": True}


@pytest.fixture
def rig(monkeypatch):
    r = type("Rig", (), {})()
    r.pub, r.sql, r.row, r.val = [], [], None, None
    r.by = {}   # SQL fragment -> the row fetchrow returns for it (else r.row)
    monkeypatch.setattr(bridge, "S", State(tel={"weight_g": {}, "doors": {d: True for d in DOORS}},
                                           locks={d: "locked" for d in DOORS}))

    async def publish(topic, payload, **_):
        r.pub.append((topic, payload))

    async def execute(sql, *a):
        r.sql.append((sql, a))

    async def fetchrow(sql, *a):
        r.sql.append((sql, a))
        return next((v for k, v in r.by.items() if k in sql), r.row)

    async def fetchval(sql, *a):
        r.sql.append((sql, a))
        return r.val
    monkeypatch.setattr(bridge.bus, "publish", publish)
    monkeypatch.setattr(bridge.db, "fetchval", fetchval)
    monkeypatch.setattr(bridge.db, "execute", execute)
    monkeypatch.setattr(bridge.db, "fetchrow", fetchrow)

    r.topics = lambda t: [p for tp, p in r.pub if tp == t]
    return r


def test_match_unlocks_oldest_stored_inside_door(rig):
    rig.row = {"id": 42, "user_id": 7, "compartment": 1}

    async def go():   # the ack watchdog task is created on the running loop, so keep it in the same run
        await on_face("locker/gateway/face", OK)
    asyncio.run(go())
    cmd = rig.topics("locker/node/cmd")[0]
    assert cmd["door"] == "c1_in" and cmd["request_id"] == AID
    assert bridge.S.jobs[1].method == "face"
    sel = [s for s in rig.sql if "FROM orders" in s[0]][0]
    assert "ORDER BY stored_at" in sel[0] and "status = 'stored'" in sel[0] and sel[1] == (7,)


def test_match_without_stored_parcel_is_denied(rig):
    asyncio.run(on_face("locker/gateway/face", OK))
    assert not rig.topics("locker/node/cmd")
    assert rig.topics("locker/gateway/feedback") == [{"attempt_id": AID, "result": "denied", "compartment": None}]
    assert not rig.topics("locker/event/flow")


def test_match_while_user_busy_is_denied(rig):
    rig.row = {"id": 42, "user_id": 7, "compartment": 1}
    bridge.S.jobs[2] = Job("pickup", 9, 2, "c2_in", "r", user_id=7)
    asyncio.run(on_face("locker/gateway/face", OK))
    assert not rig.topics("locker/node/cmd")
    assert [f["result"] for f in rig.topics("locker/gateway/feedback")] == ["denied"]
    assert not rig.topics("locker/event/flow")


def test_interlock_refusal_sends_no_node_command_and_denies(rig):
    rig.row = {"id": 42, "user_id": 7, "compartment": 1}
    bridge.S.locks["c1_out"] = "unlocked"
    asyncio.run(on_face("locker/gateway/face", OK))
    assert not rig.topics("locker/node/cmd") and not bridge.S.jobs
    assert rig.topics("locker/alert/interlock_fault")
    assert [f["result"] for f in rig.topics("locker/gateway/feedback")] == ["denied"]
    assert not rig.topics("locker/event/flow")


def test_no_match_or_bad_payload_only_logs(rig):
    asyncio.run(on_face("locker/gateway/face", {"attempt_id": AID, "match": False, "best_user_id": None}))
    assert [s for s, _ in rig.sql if s.startswith("INSERT INTO face_attempts")] and len(rig.sql) == 1
    assert rig.pub == []


def test_fps_and_whole_attempt_latency_are_stored(rig):
    def row(m):
        asyncio.run(on_face("locker/gateway/face", {**m, "attempt_id": str(uuid.uuid4()), "match": False}))
        return [a for s, a in rig.sql if s.startswith("INSERT INTO face_attempts")][-1]
    lv = {"result": "pass", "latency_ms": 600}
    assert row({"liveness": lv, "latency_ms": 910, "fps": 4.8})[7:] == (910, 4.8)   # top-level wins
    assert row({"liveness": lv})[7:] == (600, None)   # older Pi: liveness latency, no fps


def test_ack_of_face_job_sends_unlocked_feedback(rig):
    job = Job("pickup", 42, 1, "c1_in", AID, user_id=7, method="face", attempt_id=AID)
    bridge.S.jobs[1] = job
    asyncio.run(on_ack("locker/node/ack", {"request_id": AID, "door": "c1_in", "state": "unlocked", "ok": True}))
    assert rig.topics("locker/gateway/feedback") == [{"attempt_id": AID, "result": "unlocked", "compartment": 1}]
    upd = [a for s, a in rig.sql if s.startswith("UPDATE face_attempts")]
    assert upd == [(uuid.UUID(AID), 42)]


def test_node_refusal_of_face_job_is_denied_without_flow(rig):
    bridge.S.jobs[1] = Job("pickup", 42, 1, "c1_in", AID, user_id=7, method="face", attempt_id=AID)
    asyncio.run(on_ack("locker/node/ack", {"request_id": AID, "door": "c1_in", "state": "locked", "ok": False}))
    assert rig.topics("locker/gateway/feedback") == [{"attempt_id": AID, "result": "denied", "compartment": 1}]
    assert not rig.topics("locker/event/flow")


def test_ack_watchdog_of_face_job_is_denied_without_flow(rig, monkeypatch):
    monkeypatch.setattr(bridge, "ACK_TIMEOUT_S", 0)
    rig.row = {"id": 42, "user_id": 7, "compartment": 1}

    async def go():
        await on_face("locker/gateway/face", OK)
        await asyncio.sleep(0.05)
    asyncio.run(go())
    assert [f["result"] for f in rig.topics("locker/gateway/feedback")] == ["denied"]
    assert not rig.topics("locker/event/flow") and not bridge.S.jobs


def test_duplicate_face_attempt_is_ignored(rig):
    rig.row = {"id": 42, "user_id": 7, "compartment": 1}

    async def go():
        await on_face("locker/gateway/face", OK)
        rig.pub.clear(), rig.sql.clear()
        await on_face("locker/gateway/face", OK)   # QoS 1 redelivery
    asyncio.run(go())
    assert rig.sql == [] and rig.pub == []


def test_link_pickup_refused_by_interlock_sends_flow_error(rig):
    rig.row = {"id": 42, "user_id": 7, "compartment": 1}
    bridge.S.tel = None
    asyncio.run(bridge.on_request("t", {"type": "pickup.unlock", "order_id": 42, "request_id": "r1"}))
    assert not rig.topics("locker/node/cmd") and not bridge.S.jobs
    flow = rig.topics("locker/event/flow")
    assert len(flow) == 1 and flow[0]["result"] == "error" and flow[0]["reason"] == "interlock"


def test_admin_unlock_any_door_leaves_compartment_state(rig):
    rig.by["FROM compartments"] = {"state": "free", "order_id": None, "empty_weight_g": 0.0}

    async def go():
        await bridge.on_request("t", {"type": "admin.unlock", "door": "c2_out", "request_id": "m1", "admin_id": 2})
        await on_ack("t", {"request_id": "m1", "door": "c2_out", "state": "unlocked", "ok": True})
        await bridge.on_door("t", {"door": "c2_out", "closed": False})
        await bridge.on_door("t", {"door": "c2_out", "closed": True})
        await on_ack("t", {"request_id": None, "door": "c2_out", "state": "locked", "ok": True})
        await bridge._check_done(bridge.S.jobs[2], 0)
    asyncio.run(go())
    assert rig.topics("locker/node/cmd")[0]["door"] == "c2_out"
    assert [(f["flow"], f["result"], f["door"]) for f in rig.topics("locker/event/flow")] == \
        [("maint", "unlocked", "c2_out"), ("maint", "done", "c2_out")]
    assert not rig.topics("locker/event/compartment") and not bridge.S.jobs


def test_admin_unlock_refused_while_busy_or_by_interlock(rig):
    bridge.S.jobs[1] = Job("pickup", 9, 1, "c1_in", "r", user_id=7)
    asyncio.run(bridge.on_request("t", {"type": "admin.unlock", "door": "c1_out", "request_id": "m1"}))
    bridge.S.locks["c2_in"] = "unlocked"
    asyncio.run(bridge.on_request("t", {"type": "admin.unlock", "door": "c2_out", "request_id": "m2"}))
    assert not rig.topics("locker/node/cmd")
    assert [f["reason"] for f in rig.topics("locker/event/flow")] == ["busy", "interlock"]


@pytest.fixture
def told(monkeypatch):
    out = []

    async def notify(*a):
        out.append(a)
    monkeypatch.setattr(bridge, "notify", notify)

    async def fetch(sql, *a):
        return []
    monkeypatch.setattr(bridge.db, "fetch", fetch)
    return out


def test_admin_free_removes_a_stored_parcel(rig, told):
    rig.by = {"FROM compartments": {"state": "stored", "order_id": 42}, "UPDATE orders": {"user_id": 7}}
    asyncio.run(bridge.on_request("t", {"type": "admin.free", "compartment": 1, "request_id": "m1", "admin_id": 2}))
    upd = [a for s, a in rig.sql if s.startswith("UPDATE orders SET status = 'removed_by_admin'")]
    assert upd == [(42, 2, 1)] and told and told[0][:2] == (7, "takeout")
    assert rig.topics("locker/event/compartment") == [{"compartment": 1, "state": "free", "order_id": None}]
    assert rig.topics("locker/event/order")[0]["status"] == "removed_by_admin"
    assert [(f["result"], f["order"]) for f in rig.topics("locker/event/flow")] == [("freed", "removed")]


def test_admin_free_of_an_empty_fault_keeps_the_order_and_tells_the_owner(rig, told):
    rig.by = {"FROM compartments": {"state": "fault", "order_id": 42},
              "FROM orders WHERE id": {"user_id": 7, "status": "created"}}
    asyncio.run(bridge.on_request("t", {"type": "admin.free", "compartment": 1, "request_id": "m1", "admin_id": 2}))
    assert not [s for s, _ in rig.sql if s.startswith("UPDATE orders")]
    assert told and told[0][:3] == (7, "alert", "Your parcel was not delivered")
    assert [(f["result"], f["order"]) for f in rig.topics("locker/event/flow")] == [("freed", "not_delivered")]


def _closed_and_locked(c: int, door: str, kind: str, grams: float, **kw) -> Job:
    """A job whose door was opened, closed 20 s ago and relocked, with the scale steady at `grams`."""
    job = Job(kind, kw.pop("order_id", 0), c, door, "r1", unlocked=True, opened=True, closed_at=-20, **kw)
    bridge.S.jobs[c], bridge.S.locks[door] = job, "locked"
    bridge.S.samples[c].extend((t, grams) for t in range(4))
    return job


def test_drop_closed_with_nothing_inside_frees_the_compartment(rig):
    rig.by["FROM compartments"] = {"state": "unlocked_outside", "order_id": 5, "empty_weight_g": 0.0}
    rig.val = 0.0
    job = _closed_and_locked(1, "c1_out", "drop", 0.0, order_id=5, session_id="s1")
    asyncio.run(bridge._check_done(job, 3))
    assert rig.topics("locker/event/compartment") == [{"compartment": 1, "state": "free", "order_id": None}]
    assert not rig.topics("locker/alert/no_weight") and not bridge.S.jobs
    assert [f["reason"] for f in rig.topics("locker/event/flow")] == ["no_parcel"]


def test_maint_on_a_fault_with_the_parcel_inside_stores_it(rig, told):
    rig.by = {"FROM compartments": {"state": "fault", "order_id": 5, "empty_weight_g": 0.0},
              "UPDATE orders": {"user_id": 7}}
    job = _closed_and_locked(1, "c1_in", "maint", 850.0, session_id="2")
    asyncio.run(bridge._check_done(job, 3))
    assert [p["status"] for p in rig.topics("locker/event/order")] == ["stored"]
    assert told and told[0][:2] == (7, "parcel_stored")
    assert [f["order"] for f in rig.topics("locker/event/flow") if f["flow"] == "maint"] == ["stored"]


def test_maint_taking_a_stored_parcel_out_removes_it(rig, told):
    rig.by = {"FROM compartments": {"state": "stored", "order_id": 5, "empty_weight_g": 0.0},
              "UPDATE orders": {"user_id": 7}}
    job = _closed_and_locked(2, "c2_in", "maint", 0.0, session_id="2")
    asyncio.run(bridge._check_done(job, 3))
    assert [p["status"] for p in rig.topics("locker/event/order")] == ["removed_by_admin"]
    assert told[0][:2] == (7, "takeout")
    assert [(f["result"], f["order"]) for f in rig.topics("locker/event/flow")] == [("done", "removed")]


def test_drop_start_refused_by_interlock_aborts_session(rig, monkeypatch):
    rig.row = {"id": 5, "user_id": 7}

    async def fetch(sql, *a):
        return [{"id": 1, "state": "free", "empty_weight_g": 0.0}]
    monkeypatch.setattr(bridge.db, "fetch", fetch)
    bridge.S.tel["weight_g"] = {"1": 0.0}
    bridge.S.locks["c1_in"] = "unlocked"   # doors closed, but the other latch is open
    asyncio.run(bridge.on_request("t", {"type": "drop.start", "order_id": 5, "request_id": "r2", "session_id": "s1"}))
    assert not rig.topics("locker/node/cmd") and not bridge.S.jobs
    assert [a for s, a in rig.sql if s.startswith("UPDATE drop_sessions SET status = 'aborted'")] == [("s1",)]
    flow = rig.topics("locker/event/flow")
    assert len(flow) == 1 and flow[0]["flow"] == "drop" and flow[0]["reason"] == "interlock"


def test_latch_changes_are_recorded_once(rig):
    async def go():
        await on_ack("t", {"door": "c1_out", "state": "unlocked", "ok": True})   # no job: still recorded
        await on_ack("t", {"door": "c1_out", "state": "unlocked", "ok": True})   # unchanged: not again
    asyncio.run(go())
    rows = [a for s, a in rig.sql if s.startswith("INSERT INTO telemetry_doors")]
    assert rows == [("c1_out", True, False)] and bridge.S.locks["c1_out"] == "unlocked"


def test_admin_free_of_an_empty_fault_whose_code_expired_says_to_order_again(rig, told):
    rig.by = {"FROM compartments": {"state": "fault", "order_id": 42},
              "FROM orders WHERE id": {"user_id": 7, "status": "expired"}}
    asyncio.run(bridge.on_request("t", {"type": "admin.free", "compartment": 1, "request_id": "m1", "admin_id": 2}))
    assert told and "create a new order" in told[0][3]
    assert [(f["result"], f["order"]) for f in rig.topics("locker/event/flow")] == [("freed", "not_delivered")]


def test_admin_free_with_the_parcel_of_an_expired_order_removes_it(rig, told):
    rig.by = {"FROM compartments": {"state": "fault", "order_id": 42}, "UPDATE orders": {"user_id": 7}}
    asyncio.run(bridge.on_request("t", {"type": "admin.free", "compartment": 1, "request_id": "m1", "admin_id": 2,
                                        "parcel": True}))
    upd = [s for s, _ in rig.sql if s.startswith("UPDATE orders SET status = 'removed_by_admin'")]
    assert upd and "'expired'" in upd[0] and told[0][:2] == (7, "takeout")
