from app.bridge import interlock_ok, pick_compartment, settled_weight


def tel(w1=0.0, w2=0.0, closed=True):
    return {"weight_g": {"1": w1, "2": w2},
            "doors": {d: closed for d in ("c1_out", "c1_in", "c2_out", "c2_in")}}


FREE = {1: {"state": "free", "empty_weight_g": 0.0}, 2: {"state": "free", "empty_weight_g": 0.0}}


def test_pick_first_free():
    assert pick_compartment(FREE, tel()) == 1


def test_pick_skips_busy_heavy_and_open():
    busy = {1: {"state": "stored", "empty_weight_g": 0.0}, 2: FREE[2]}
    assert pick_compartment(busy, tel()) == 2
    assert pick_compartment(FREE, tel(w1=500)) == 2          # leftover parcel in 1
    assert pick_compartment(FREE, tel(closed=False)) is None  # doors open
    assert pick_compartment(FREE, None) is None              # no telemetry yet = fail-secure


def test_full():
    full = {1: {"state": "stored", "empty_weight_g": 0}, 2: {"state": "fault", "empty_weight_g": 0}}
    assert pick_compartment(full, tel()) is None


def test_settled_needs_full_window_and_low_spread():
    stable = [(t / 2, 850 + (t % 2)) for t in range(6)]   # 0..2.5 s, spread 1 g
    assert 849 < settled_weight(stable, now=2.5) < 852
    assert settled_weight(stable[:3], now=1.0) is None     # only 1 s of data
    noisy = [(0, 800), (1, 850), (2, 900), (2.5, 850)]
    assert settled_weight(noisy, now=2.5) is None


LOCKED = {d: "locked" for d in ("c1_out", "c1_in", "c2_out", "c2_in")}


def test_interlock_needs_both_doors_closed_and_other_latch_locked():
    assert interlock_ok(tel(), LOCKED, "c1_in")
    assert interlock_ok(tel(), LOCKED, "c2_out")
    assert not interlock_ok(tel(closed=False), LOCKED, "c1_in")             # a door is open
    assert not interlock_ok(tel(), {**LOCKED, "c1_out": "unlocked"}, "c1_in")  # other side unlatched
    assert interlock_ok(tel(), {**LOCKED, "c2_out": "unlocked"}, "c1_in")    # other compartment doesn't matter


def test_interlock_fail_secure_without_telemetry_or_lock_state():
    assert not interlock_ok(None, LOCKED, "c1_in")                           # bridge just restarted
    assert not interlock_ok(tel(), {}, "c1_in")                              # latch state unknown


def test_face_unlock_needs_match_liveness_pass_and_a_user():
    from app.bridge import face_unlock_ok
    ok = {"match": True, "liveness": {"result": "pass"}, "best_user_id": 7}
    assert face_unlock_ok(ok)
    assert not face_unlock_ok({**ok, "match": False})
    assert not face_unlock_ok({**ok, "liveness": {"result": "fail"}})
    assert not face_unlock_ok({**ok, "liveness": {"result": "unavailable"}})
    assert not face_unlock_ok({**ok, "best_user_id": None})
    assert not face_unlock_ok({"match": True, "best_user_id": 7})            # liveness missing


def test_gateway_offline_also_marks_node_offline(monkeypatch):
    import asyncio
    from app import bridge
    pub = []

    async def publish(topic, payload, retain=False):
        pub.append((topic, payload, retain))

    async def fetchval(*_):
        return True

    async def execute(*_):
        pass
    monkeypatch.setattr(bridge.bus, "publish", publish)
    monkeypatch.setattr(bridge.db, "fetchval", fetchval)
    monkeypatch.setattr(bridge.db, "execute", execute)
    monkeypatch.setattr(bridge, "channel", lambda *_: None)

    asyncio.run(bridge.on_status("locker/gateway/status", {"online": False}))
    assert ("locker/node/status", {"online": False}, True) in pub

    pub.clear()
    asyncio.run(bridge.on_status("locker/gateway/status", {"online": True, "fw": "0.1.0"}))
    asyncio.run(bridge.on_status("locker/node/status", {"online": False}))   # no loop back
    assert pub == []
