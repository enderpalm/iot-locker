from datetime import UTC, datetime, timedelta

import node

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
