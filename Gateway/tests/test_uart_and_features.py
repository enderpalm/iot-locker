import asyncio
import struct
import time

import gateway
import hardware
import node


def test_frame_examples_match_protocol_spec():
    # protocol.md §3.2 verified wire examples
    assert node.crc16_ccitt(b"123456789") == 0x29B1
    cmd_wire = node.encode_frame(node.T_CMD, 7, bytes([1, 0, 60]))
    assert cmd_wire == bytes.fromhex("04 81 07 01 04 3c 4f 08 00")
    assert node.decode_frame(cmd_wire) == (node.T_CMD, 7, bytes([1, 0, 60]))

    ack_wire = node.encode_frame(node.T_LINK_ACK, 0, bytes([7]))
    assert ack_wire == bytes.fromhex("01 01 04 07 7b bc 00")
    assert node.decode_frame(ack_wire) == (node.T_LINK_ACK, 0, bytes([7]))

    st_payload = struct.pack("<hhBBB", 850, 0, 0x0F, 0x0F, 0)
    st_wire = node.encode_frame(node.T_STATE, 0, st_payload)
    assert st_wire == bytes.fromhex("02 02 03 52 03 01 03 0f 0f 03 8e a6 00")
    assert node.decode_frame(st_wire) == (node.T_STATE, 0, st_payload)


def test_parse_state_omits_faulted_load_cell_instead_of_null():
    # Fault bit 0 set -> slot 1 omitted, slot 2 present
    w, doors, locks, faults = node.parse_state(struct.pack("<hhBBB", 850, 120, 0b1101, 0b1110, 0x01))
    assert w == {"2": 120} and "1" not in w
    assert doors == {"c1_out": True, "c1_in": False, "c2_out": True, "c2_in": True}
    assert locks == {"c1_out": "unlocked", "c1_in": "locked", "c2_out": "locked", "c2_in": "locked"}
    assert faults == 1


class LoopbackSerial:
    """In-memory serial port that emulates an ESP32 answering R frames."""

    def __init__(self):
        self.rx = bytearray()
        self.tx_history: list[tuple[int, int, bytes]] = []
        self.auto_ack = True
        self.auto_result: tuple[int, int] | None = (0, 0)  # (locked_b, code)

    @property
    def in_waiting(self) -> int:
        return len(self.rx)

    def read(self, n: int) -> bytes:
        out = bytes(self.rx[:n])
        del self.rx[:n]
        return out

    def push_from_esp(self, ftype: int, seq: int, payload: bytes = b""):
        self.rx.extend(node.encode_frame(ftype, seq, payload))

    def write(self, data: bytes):
        ftype, seq, payload = node.decode_frame(data)
        self.tx_history.append((ftype, seq, payload))
        if ftype in node.R_TYPES and self.auto_ack:
            self.push_from_esp(node.T_LINK_ACK, 0, bytes([seq]))
            if ftype == node.T_CMD and self.auto_result is not None:
                _op, door_idx, _ttl = payload
                locked_b, code = self.auto_result
                self.push_from_esp(node.T_RESULT, 1, struct.pack("<BBBB", seq, door_idx, locked_b, code))


def test_serial_link_end_to_end_hello_state_unlock_and_dedup():
    port = LoopbackSerial()
    link = node.SerialLink(port, start_thread=False)

    # Boot HELLO from ESP32 -> Pi sends LINK_ACK
    port.push_from_esp(node.T_HELLO, 1, struct.pack("<BBBBB", 1, 1, 2, 3, 1))
    port.push_from_esp(node.T_STATE, 0, struct.pack("<hhBBB", 500, 0, 0x0F, 0x0F, 0))
    snap = link.read()
    assert link.fw == "1.2.3" and snap["weight_g"] == {"1": 500, "2": 0}
    assert port.tx_history[0] == (node.T_LINK_ACK, 0, bytes([1]))

    # Duplicate DOOR R-frame with same seq is acked again but queued only once
    port.push_from_esp(node.T_DOOR, 2, bytes([0, 0]))
    port.push_from_esp(node.T_DOOR, 2, bytes([0, 0]))
    link.step()
    assert list(link.events) == [("door", {"door": "c1_out", "closed": False})]

    # Unlock command gets LINK_ACK + RESULT -> unlocked
    res = link.unlock("c1_out", 60)
    assert res == {"ok": True, "state": "unlocked", "reason": None}


def test_imu_calibration_tilt_and_shake(tmp_path):
    readings = [(0.0, 0.0, 1.0)]
    imu = node.ImuSensor(lambda: readings[0], baseline_file=tmp_path / "imu.json")
    assert imu.calibrate(samples=3) == (0.0, 0.0, 1.0)
    assert imu.sample(now=1.0) == (0.0, False)

    # 30 degree tilt around X axis
    readings[0] = (0.0, 0.5, 0.866)
    tilt, shake = imu.sample(now=2.0)
    assert 29.5 <= tilt <= 30.5 and not shake

    # 1.7 g spike -> shake stays True for 1 s
    readings[0] = (0.0, 0.0, 1.7)
    _, shake = imu.sample(now=3.0)
    assert shake is True
    readings[0] = (0.0, 0.0, 1.0)
    assert imu.sample(now=3.5)[1] is True
    assert imu.sample(now=4.5)[1] is False


def test_door_slam_suppresses_shake_alert_but_not_tilt():
    cur_shake = {"doors": {d: True for d in node.DOORS}, "locks": {d: "locked" for d in node.DOORS},
                 "tilt_deg": 1.0, "shake": True}
    assert node.alerts(None, cur_shake, {}, 1.0, suppress_shake=True) == []
    assert [a["type"] for a in node.alerts(None, cur_shake, {}, 1.0, suppress_shake=False, dark=True)] == ["tamper"]
    assert "in the dark" in node.alerts(None, cur_shake, {}, 1.0, suppress_shake=False, dark=True)[0]["detail"]

    cur_tilt = {**cur_shake, "tilt_deg": node.TILT_ALERT_DEG + 5}
    assert [a["type"] for a in node.alerts(None, cur_tilt, {}, 1.0, suppress_shake=True)] == ["tamper"]


def test_two_stage_liveness_band_and_cloud_fallback(monkeypatch):
    assert gateway.liveness_band(0.85) == "pass"
    assert gateway.liveness_band(0.20) == "fail"
    assert gateway.liveness_band(0.55) == "uncertain"

    # High local confidence -> local pass, no cloud call
    res_local = asyncio.run(gateway.check_liveness("img", local_score=0.92))
    assert res_local["result"] == "pass" and res_local["stage"] == "local"

    # Uncertain local score without LIVENESS_URL -> fail
    monkeypatch.setattr(gateway, "LIVENESS_URL", "")
    res_no_cloud = asyncio.run(gateway.check_liveness("img", local_score=0.55))
    assert res_no_cloud["result"] == "fail" and res_no_cloud["stage"] == "local"

    # Uncertain local score with LIVENESS_URL -> cloud decides
    monkeypatch.setattr(gateway, "LIVENESS_URL", "https://example.com/api/gateway/liveness")

    async def fake_cloud(crop_b64, attempt_id=None, local_score=None):
        return {"result": "pass", "stage": "cloud", "score": 0.91, "local_score": local_score, "latency_ms": 12}

    monkeypatch.setattr(gateway, "cloud_liveness", fake_cloud)
    res_cloud = asyncio.run(gateway.check_liveness("img", local_score=0.55, attempt_id="a1"))
    assert res_cloud["result"] == "pass" and res_cloud["stage"] == "cloud" and res_cloud["local_score"] == 0.55


def test_embeddings_version_tag_invalidation(tmp_path):
    p = tmp_path / "emb.json"
    gateway.save_known({7: [[1.0, 0.0, 0.0]]}, path=p, model_tag="v1")
    assert gateway.load_known(path=p, model_tag="v1") == {7: [[1.0, 0.0, 0.0]]}
    assert gateway.load_known(path=p, model_tag="v2") == {}


def test_camera_capture_enrollment_and_matrix_feedback(tmp_path, monkeypatch):
    monkeypatch.setattr(gateway, "EMBEDDINGS_FILE", tmp_path / "emb.json")
    monkeypatch.setattr(gateway, "FAKE_EMBED", True)
    sent = []

    async def go():
        g = gateway.Gateway()
        g.matrix = hardware.MatrixDisplay(lambda _b: None)

        async def pub(topic, payload, **_):
            sent.append((topic, payload))

        monkeypatch.setattr(g, "pub", pub)
        await g.enroll_capture({"request_id": "cap-1", "user_id": 11, "frames": 3}, grab_fn=lambda: "frame")
        await g.on_message(f"{gateway.T}/feedback", {"attempt_id": "a", "result": "unlocked", "compartment": 2})
        return g

    g = asyncio.run(go())
    assert len(g.known[11]) == 3
    states = [p["state"] for t, p in sent if t.endswith("enroll/progress")]
    assert states == ["capturing", "capturing", "capturing", "done"]
    assert g.matrix.current == "slot_2"


def test_virtual_esp32_uart_pty_end_to_end():
    """VirtualEsp32 communicates with SerialLink over a real OS pty pair using COBS+CRC16 UART frames."""
    sim, link = node.open_virtual_esp32()
    try:
        for _ in range(25):
            sim.tick()
            link.step()
            if link.last_state is not None:
                break
            time.sleep(0.01)
        snap = link.read()
        assert link.fw == "1.0.0" and snap["doors"]["c1_out"] is True and snap["locks"]["c1_out"] == "locked"

        # Web/Bridge asks Pi to unlock c1_out -> Pi sends UART CMD -> VirtualEsp32 unlocks servo and replies RESULT
        res = link.unlock("c1_out", 60)
        assert res == {"ok": True, "state": "unlocked", "reason": None}
        assert sim.locks[0] is False

        # Interlock enforced over UART: unlocking c1_in while c1_out is unlocked is refused with code 1
        res_bad = link.unlock("c1_in", 60)
        assert res_bad == {"ok": False, "state": "locked", "reason": "interlock"}

        # User toggles reed switch in TUI (opens c1_out, drops 850 g parcel, closes c1_out) -> auto-relocks
        sim.set_door(0, False)
        sim.set_weight(0, 850)
        sim.set_door(0, True)
        for _ in range(20):
            sim.tick()
            link.step()
            time.sleep(0.01)
        snap2 = link.read()
        assert snap2["weight_g"]["1"] == 850 and snap2["doors"]["c1_out"] is True and snap2["locks"]["c1_out"] == "locked"
        kinds = [k for k, _ in link.events]
        assert "door" in kinds and "ack" in kinds

        # Forced door while locked -> VirtualEsp32 emits UART ALERT(forced_door)
        link.events.clear()
        sim.set_door(1, False)
        for _ in range(15):
            sim.tick()
            link.step()
            time.sleep(0.01)
        alerts = [p for k, p in link.events if k == "alert"]
        assert alerts and alerts[0]["type"] == "forced_door" and alerts[0]["door"] == "c1_in"
    finally:
        sim.close()


def test_tui_bench_end_to_end_esp32_sensors_and_web_unlock():
    """Bench TUI controls virtual ESP32 reed switches & load cells over UART and reflects web unlock commands."""
    import scripts.tui as tui
    from datetime import UTC, datetime
    b = tui.Bench()
    b.init_virtual_esp32()
    sent = []

    async def go():
        async def pub(topic, payload, retain=False, qos=1):
            sent.append((topic, payload))
        b.gw.client = object()
        b.gw.pub = pub

        # 1. Initial tick brings node online and sends telemetry over UART -> MQTT
        await b.step_async(now=1.0)
        assert any(t == "locker/node/status" and p.get("online") is True for t, p in sent)

        # 2. Web/Bridge sends locker/node/cmd unlock for c1_out -> Pi sends UART CMD -> VirtualEsp32 unlocks servo
        now_iso = datetime.now(UTC).isoformat()
        await b.gw.on_message("locker/node/cmd", {"request_id": "web-1", "cmd": "unlock", "door": "c1_out", "ttl_s": 60, "ts": now_iso})
        await b.step_async(now=1.2)
        assert b.sim.locks[0] is False
        assert any(t == "locker/node/ack" and p.get("request_id") == "web-1" and p.get("state") == "unlocked" for t, p in sent)

        # 3. User in TUI toggles reed switch (opens c1_out), adds +500 g load cell weight, closes c1_out -> auto-relocks
        b.toggle_reed(0)
        b.adjust_weight(0, 500)
        b.toggle_reed(0)
        await b.step_async(now=2.5)
        assert b.sim.locks[0] is True
        doors_sent = [p for t, p in sent if t == "locker/node/door"]
        assert [p["closed"] for p in doors_sent] == [False, True]
        tels = [p for t, p in sent if t == "locker/node/telemetry"]
        assert tels[-1]["weight_g"]["1"] == 500 and tels[-1]["locks"]["c1_out"] == "locked"

        # 4. User adjusts tare offset by +150 g in TUI -> net weight sent to web drops to 350 g; UART TARE zeroes net weight
        b.adjust_tare(0, 150)
        await b.step_async(now=3.6)
        assert sent[-1][1]["weight_g"]["1"] == 350
        b.link.tare(0)
        await b.step_async(now=4.7)
        assert sent[-1][1]["weight_g"]["1"] == 0 and b.sim.tare_g[0] == 500

        # 5. Emergent events in TUI: PIR in the dark raises after_hours_motion, and IMU shake/tilt raises tamper
        b.lux = 5.0
        b.gw.lux = 5.0
        for step_i in range(20):
            t_cur = 10.0 + step_i * 0.2
            await b.check_pir_alert_async(pir_active=True, now=t_cur, dt=0.2)
        assert any(t == "locker/alert/after_hours_motion" for t, _ in sent)
    try:
        asyncio.run(go())
    finally:
        b.close()


