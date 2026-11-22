from datetime import UTC, datetime, timedelta

import dev, gateway, node

D = node.DOORS


def snap(closed=True, lock="locked", tilt=0.5, shake=False, **over):
    s = {"weight_g": {"1": 0.0, "2": 0.0}, "doors": {d: closed for d in D},
         "locks": {d: lock for d in D}, "tilt_deg": tilt, "shake": shake}
    for k, v in over.items():
        s[k] = {**s[k], **v}
    return s


def test_cmd_fresh_accepts_recent_and_rejects_stale_future_and_missing():
    now = datetime.now(UTC)
    iso = lambda dt: dt.isoformat()
    assert node.cmd_fresh({"ts": iso(now - timedelta(seconds=2))}, now)
    assert not node.cmd_fresh({"ts": iso(now - timedelta(seconds=30))}, now)   # replayed after reconnect
    assert not node.cmd_fresh({"ts": iso(now + timedelta(seconds=30))}, now)   # clock skew
    assert not node.cmd_fresh({}, now)
    assert not node.cmd_fresh({"ts": "garbage"}, now)


def test_changes_reports_doors_then_self_relock():
    prev = snap(doors={"c1_out": False}, locks={"c1_out": "unlocked"})
    out = node.changes(prev, snap())
    assert out == [("door", {"door": "c1_out", "closed": True}),
                   ("ack", {"request_id": None, "door": "c1_out", "state": "locked", "ok": True, "reason": None})]


def test_changes_ignores_first_snapshot_and_unlocks():
    assert node.changes(None, snap()) == []
    assert node.changes(snap(), snap(locks={"c2_in": "unlocked"})) == []


def test_forced_door_only_on_the_edge_with_latch_locked():
    seen = {}
    opened = snap(doors={"c1_in": False})
    assert [a["type"] for a in node.alerts(snap(), opened, seen, 0)] == ["forced_door"]
    assert node.alerts(opened, opened, seen, 1) == []
    unlocked = snap(locks={"c1_in": "unlocked"})
    assert node.alerts(unlocked, snap(doors={"c1_in": False}, locks={"c1_in": "unlocked"}), {}, 0) == []


def test_door_left_open_once_per_opening():
    seen = {}
    pu = snap(locks={"c2_out": "unlocked"})
    op = snap(doors={"c2_out": False}, locks={"c2_out": "unlocked"})
    node.alerts(pu, op, seen, 0)
    assert node.alerts(op, op, seen, node.DOOR_OPEN_ALERT_S - 1) == []
    assert [a["door"] for a in node.alerts(op, op, seen, node.DOOR_OPEN_ALERT_S)] == ["c2_out"]
    assert node.alerts(op, op, seen, node.DOOR_OPEN_ALERT_S + 60) == []
    node.alerts(op, pu, seen, 500)                       # closed
    node.alerts(pu, op, seen, 600)                       # opened again
    assert len(node.alerts(op, op, seen, 600 + node.DOOR_OPEN_ALERT_S)) == 1


def test_tamper_on_tilt_or_shake_edge():
    tilted = snap(tilt=node.TILT_ALERT_DEG + 1)
    assert [a["type"] for a in node.alerts(snap(), tilted, {}, 0)] == ["tamper"]
    assert node.alerts(tilted, tilted, {}, 1) == []
    assert [a["type"] for a in node.alerts(snap(), snap(shake=True), {}, 0)] == ["tamper"]


import asyncio


class FakeGw:
    def __init__(self):
        self.client, self.sent = object(), []

    async def pub(self, topic, payload, retain=False, qos=1):
        self.sent.append((topic, payload, retain, qos))

    def on(self, topic):
        return [p for t, p, *_ in self.sent if t == topic]


def cmd(door="c1_out", age_s=0, **kw):
    ts = (datetime.now(UTC) - timedelta(seconds=age_s)).isoformat()
    return {"request_id": "r1", "cmd": "unlock", "door": door, "ttl_s": 60, "ts": ts, **kw}


def test_unlock_cmd_acks_with_request_id():
    link, gw = dev.FakeNode(), FakeGw()
    asyncio.run(gateway.Node(link).on_cmd(gw, cmd()))
    assert gw.on("locker/node/ack") == [{"request_id": "r1", "door": "c1_out", "state": "unlocked",
                                         "ok": True, "reason": None}]
    assert link.locks["c1_out"] == "unlocked"


def test_stale_cmd_gets_no_ack_and_no_unlock():
    link, gw = dev.FakeNode(), FakeGw()
    asyncio.run(gateway.Node(link).on_cmd(gw, cmd(age_s=60)))
    assert gw.sent == [] and link.locks["c1_out"] == "locked"


def test_interlock_refusal_acks_not_ok_and_alerts():
    link, gw = dev.FakeNode(), FakeGw()
    link.doors["c1_in"] = False
    asyncio.run(gateway.Node(link).on_cmd(gw, cmd()))
    ack = gw.on("locker/node/ack")[0]
    assert ack["ok"] is False and ack["reason"] == "interlock" and ack["state"] == "locked"
    assert gw.on("locker/alert/interlock_fault")[0]["door"] == "c1_out"


def test_commanded_change_not_reported_again_but_self_relock_is():
    link, gw = dev.FakeNode(), FakeGw()
    n = gateway.Node(link)

    async def go():
        await n.tick(gw, 0)
        await n.on_cmd(gw, cmd())
        await n.tick(gw, 0.2)                    # sees "unlocked": already acked, nothing new
        assert len(gw.on("locker/node/ack")) == 1
        link.doors["c1_out"] = False
        await n.tick(gw, 0.4)
        link.doors["c1_out"], link.locks["c1_out"] = True, "locked"   # ESP32 relocked on close
        await n.tick(gw, 0.6)
    asyncio.run(go())
    assert [d["closed"] for d in gw.on("locker/node/door")] == [False, True]
    assert gw.on("locker/node/ack")[-1]["request_id"] is None


def test_read_failures_mark_node_offline_then_online():
    link, gw = dev.FakeNode(), FakeGw()
    n, real_read = gateway.Node(link), link.read

    def broken():
        raise OSError("i2c")

    async def go():
        link.read = broken
        for i in range(node.NODE_FAIL_READS):
            await n.tick(gw, i)
        link.read = real_read
        await n.tick(gw, 10)
    asyncio.run(go())
    st = [(p, r) for t, p, r, _ in gw.sent if t == "locker/node/status"]
    assert st == [({"online": False}, True), ({"online": True, "fw": "fake"}, True)]


def test_telemetry_at_1hz_matches_spec_shape():
    link, gw = dev.FakeNode(), FakeGw()
    n = gateway.Node(link)

    async def go():
        for i in range(10):                      # 2 s of 0.2 s ticks
            await n.tick(gw, i * node.NODE_POLL_S)
    asyncio.run(go())
    tel = [(p, q) for t, p, _, q in gw.sent if t == "locker/node/telemetry"]
    assert len(tel) == 2 and all(q == 0 for _, q in tel)
    assert set(tel[0][0]) >= {"weight_g", "doors", "locks", "tilt_deg", "shake"}


def test_open_node_is_off_when_unset(monkeypatch):
    monkeypatch.setattr(node, "NODE_SERIAL_PORT", "")
    assert node.open_node() is None
    monkeypatch.setattr(node, "NODE_SERIAL_PORT", "fake")
    assert isinstance(node.open_node(), dev.FakeNode)


def test_status_reannounced_so_a_late_bridge_offline_heals():
    link, gw = dev.FakeNode(), FakeGw()
    n = gateway.Node(link)

    async def go():
        for t in (0, 10, 20, node.STATUS_EVERY_S, node.STATUS_EVERY_S + 10):
            await n.tick(gw, t)
    asyncio.run(go())
    st = [p for t, p, *_ in gw.sent if t == "locker/node/status"]
    assert st == [{"online": True, "fw": "fake"}] * 2
