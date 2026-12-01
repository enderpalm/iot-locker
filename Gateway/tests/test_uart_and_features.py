import asyncio
import struct
import time

import pytest

import dev
import gateway
import hardware
import inference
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
    # Fault bit 0 set -> slot 1 omitted, slot 2 present; negative drift clamped to 0
    w, doors, locks, faults = node.parse_state(struct.pack("<hhBBB", 850, 120, 0b1101, 0b1110, 0x01))
    assert w == {"2": 120} and "1" not in w
    assert doors == {"c1_out": True, "c1_in": False, "c2_out": True, "c2_in": True}
    assert locks == {"c1_out": "unlocked", "c1_in": "locked", "c2_out": "locked", "c2_in": "locked"}
    assert faults == 1
    w_neg, *_ = node.parse_state(struct.pack("<hhBBB", -15, 0, 0x0F, 0x0F, 0x00))
    assert w_neg == {"1": 0, "2": 0}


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
    imu = hardware.ImuSensor(lambda: readings[0], baseline_file=tmp_path / "imu.json")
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
    assert inference.liveness_band(0.85) == "pass"
    assert inference.liveness_band(0.20) == "fail"
    assert inference.liveness_band(0.55) == "uncertain"

    # High local confidence -> local pass, no cloud call
    res_local = asyncio.run(inference.check_liveness("img", local_score=0.92))
    assert res_local["result"] == "pass" and res_local["stage"] == "local"

    # Uncertain local score without LIVENESS_URL -> fail
    monkeypatch.setattr(inference, "LIVENESS_URL", "")
    res_no_cloud = asyncio.run(inference.check_liveness("img", local_score=0.55))
    assert res_no_cloud["result"] == "fail" and res_no_cloud["stage"] == "local"

    # Uncertain local score with LIVENESS_URL -> cloud decides
    monkeypatch.setattr(inference, "LIVENESS_URL", "https://example.com/api/gateway/liveness")

    async def fake_cloud(crop_b64, attempt_id=None, local_score=None):
        return {"result": "pass", "stage": "cloud", "score": 0.91, "local_score": local_score, "latency_ms": 12}

    monkeypatch.setattr(inference, "cloud_liveness", fake_cloud)
    res_cloud = asyncio.run(inference.check_liveness("img", local_score=0.55, attempt_id="a1"))
    assert res_cloud["result"] == "pass" and res_cloud["stage"] == "cloud" and res_cloud["local_score"] == 0.55


def test_embeddings_version_tag_invalidation(tmp_path):
    p = tmp_path / "emb.json"
    inference.save_known({7: [[1.0, 0.0, 0.0]]}, path=p, model_tag="v1")
    assert inference.load_known(path=p, model_tag="v1") == {7: [[1.0, 0.0, 0.0]]}
    assert inference.load_known(path=p, model_tag="v2") == {}


def test_camera_capture_enrollment_and_matrix_feedback(tmp_path, monkeypatch):
    monkeypatch.setattr(inference, "EMBEDDINGS_FILE", tmp_path / "emb.json")
    monkeypatch.setattr(inference, "analyze", lambda f: ([1.0, 0.0, 0.0], 0.95, f, None))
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
    sim, link = dev.open_virtual_esp32()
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


def test_tui_frontend_client_controls_live_gateway_service(tmp_path, monkeypatch):
    """TUI GatewayClient attaches to Gateway.serve_control() over Unix socket and drives VirtualEsp32 + MQTT + AI."""
    import scripts.tui as tui
    from datetime import UTC, datetime

    monkeypatch.setattr(inference, "EMBEDDINGS_FILE", tmp_path / "emb.json")
    monkeypatch.setattr(inference, "analyze", lambda f: ([1.0, 0.0, 0.0], 0.95, f, None))
    sock_path = tmp_path / "gw.sock"
    sim, link = dev.open_virtual_esp32(start_threads=True)
    sent = []

    async def go():
        gw = gateway.Gateway()
        gw.node = gateway.Node(link)
        gw.client = object()
        gw.cam = (lambda: "frame", lambda: None)

        async def pub(topic, payload, retain=False, qos=1):
            sent.append((topic, payload))
        gw.pub = pub

        ready = asyncio.Event()
        srv_task = asyncio.create_task(dev.serve_control(gw, sock_path, ready=ready))
        await ready.wait()
        # Wait for threaded VirtualEsp32 -> SerialLink initial STATE frame
        for _ in range(30):
            if link.last_state is not None:
                break
            await asyncio.sleep(0.02)
        await gw.node.tick(gw, time.monotonic())
        assert any(t == "locker/node/status" and p.get("online") is True for t, p in sent)

        client = tui.GatewayClient(str(sock_path))
        await client.connect()
        try:
            async def next_state():
                for _ in range(20):
                    msg = await asyncio.wait_for(client.recv(), timeout=2.0)
                    if msg and msg.get("type") == "state":
                        return msg["data"]
                raise AssertionError("no state message received")

            st0 = await next_state()
            assert st0["mqtt_connected"] is True and st0["has_sim"] is True

            # 1. Web sends unlock -> VirtualEsp32 unlocks servo over threaded pty UART
            now_iso = datetime.now(UTC).isoformat()
            await gw.on_message("locker/node/cmd", {"request_id": "web-1", "cmd": "unlock", "door": "c1_out", "ttl_s": 60, "ts": now_iso})
            assert sim.locks[0] is False
            assert any(t == "locker/node/ack" and p.get("request_id") == "web-1" and p.get("state") == "unlocked" for t, p in sent)

            # 2. TUI frontend sends reed open -> +500 g weight -> reed close -> auto-relocks
            await client.send({"cmd": "reed", "idx": 0})
            await client.send({"cmd": "weight", "slot": 0, "delta": 500})
            await client.send({"cmd": "reed", "idx": 0})
            await asyncio.sleep(0.15)
            await gw.node.tick(gw, time.monotonic() + 2.0)
            assert sim.locks[0] is True
            tels = [p for t, p in sent if t == "locker/node/telemetry"]
            assert tels[-1]["weight_g"]["1"] == 500 and tels[-1]["locks"]["c1_out"] == "locked"

            # 3. TUI frontend adjusts tare by +150 g -> net drops to 350 g; UART TARE zeroes net
            await client.send({"cmd": "tare", "slot": 0, "delta": 150})
            await asyncio.sleep(0.15)
            await gw.node.tick(gw, time.monotonic() + 3.5)
            assert [p for t, p in sent if t == "locker/node/telemetry"][-1]["weight_g"]["1"] == 350

            await client.send({"cmd": "uart_tare"})
            await asyncio.sleep(0.15)
            await gw.node.tick(gw, time.monotonic() + 5.0)
            assert [p for t, p in sent if t == "locker/node/telemetry"][-1]["weight_g"]["1"] == 0 and sim.tare_g[0] == 500

            # 4. TUI frontend enrolls user 3 -> persisted to embeddings.json
            await client.send({"cmd": "enroll", "uid": 3})
            await asyncio.sleep(0.1)
            assert 3 in inference.load_known(path=tmp_path / "emb.json")
        finally:
            await client.close()
            srv_task.cancel()
            try:
                await srv_task
            except asyncio.CancelledError:
                pass

    try:
        asyncio.run(go())
    finally:
        sim.close()


def test_grab_frame_times_out_cleanly_on_hung_camera(monkeypatch):
    """A hung Picamera2 capture must time out and return None instead of wedging the gateway."""
    monkeypatch.setattr(hardware, "CAMERA", "picamera2")
    closed = []

    def fake_open():
        return (lambda: time.sleep(1.0)), (lambda: closed.append(True))

    monkeypatch.setattr(hardware, "open_camera", fake_open)
    gw = gateway.Gateway()
    res = asyncio.run(gw.grab_frame(timeout_s=0.05))
    assert res is None and gw.camera_ok is False and closed == [True]


def test_camera_rotate_90_transposes_dimensions():
    import cv2, numpy as np
    img = np.zeros((40, 80, 3), dtype=np.uint8)
    ok, buf = cv2.imencode(".jpg", img)
    assert ok
    rot = hardware._rotate_jpeg(buf.tobytes(), 90)
    out = cv2.imdecode(np.frombuffer(rot, dtype=np.uint8), cv2.IMREAD_COLOR)
    assert out.shape[:2] == (80, 40)
    assert hardware._rotate_jpeg(buf.tobytes(), 0) == buf.tobytes()


def test_multiframe_passive_liveness_consensus_blocks_lucky_spoof_frame(tmp_path, monkeypatch):
    """Median across 3 frames blocks a 1-lucky-frame spoof [0.97, 0.24, 0.54] while tolerating 1 soft real frame."""
    monkeypatch.setattr(inference, "EMBEDDINGS_FILE", tmp_path / "emb.json")
    monkeypatch.setattr(inference, "LIVE_FRAMES", 3)
    monkeypatch.setattr(inference, "LIVE_PASS", 0.65)
    monkeypatch.setattr(inference, "LIVENESS_URL", "")
    scores = iter([0.97, 0.24, 0.54, 0.08, 0.72, 0.85])

    def fake_analyze(_frame):
        return [1.0, 0.0, 0.0], next(scores), "crop", None

    monkeypatch.setattr(inference, "analyze", fake_analyze)
    sent = []

    async def go():
        gw = gateway.Gateway()
        gw.waiting = {4}
        gw.known = {4: [[1.0, 0.0, 0.0]]}
        gw.client = object()

        async def pub(topic, payload, **_):
            sent.append((topic, payload))
        gw.pub = pub

        # Attempt 1: phone spoof [0.97, 0.24, 0.54] -> median=0.54 (< 0.65, no cloud) -> fail
        await gw.attempt("f1", extra_frames=["f2", "f3"])
        # Attempt 2: real face with 1 soft frame [0.08, 0.72, 0.85] -> median=0.72 (>= 0.65) -> pass
        await gw.attempt("f4", extra_frames=["f5", "f6"])

    asyncio.run(go())
    faces = [p for t, p in sent if t.endswith("/face")]
    assert faces[0]["liveness"]["result"] == "fail" and faces[0]["liveness"]["score"] == 0.54
    assert faces[0]["liveness"]["frame_scores"] == [0.97, 0.24, 0.54]
    assert faces[1]["liveness"]["result"] == "pass" and faces[1]["liveness"]["score"] == 0.72
    assert all(isinstance(f["latency_ms"], int) and f["latency_ms"] >= 0 and "fps" in f for f in faces)


def test_frame_fps_smoothing_and_reset():
    assert inference.frame_fps(None, None, 10.0) is None
    assert inference.frame_fps(5.0, 10.0, 12.5) is None
    assert inference.frame_fps(None, 10.0, 10.2) == pytest.approx(5.0)
    assert inference.frame_fps(5.0, 10.0, 10.1) == pytest.approx(6.5)


def test_direct_gemini_liveness_parses_spoof_verdict(monkeypatch):
    monkeypatch.setattr(inference, "LIVENESS_URL", "")
    monkeypatch.setattr(inference, "GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(inference, "GEMINI_MODEL", "gemini-2.5-flash")

    class FakeResp:
        def raise_for_status(self): return self
        def json(self):
            return {"candidates": [{"content": {"parts": [
                {"text": '{"live": false, "score": 0.08, "reason": "face shown on phone screen"}'}
            ]}}]}

    class FakeClient:
        def __init__(self, **_): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *_): pass
        async def post(self, url, json=None, headers=None):
            assert "gemini-2.5-flash:generateContent" in url and headers["x-goog-api-key"] == "test-key"
            return FakeResp()

    monkeypatch.setattr(inference.httpx, "AsyncClient", FakeClient)
    res = asyncio.run(inference.check_liveness("b64crop", local_score=0.62, attempt_id="g1"))
    assert res["result"] == "fail" and res["stage"] == "cloud" and res["score"] == 0.08
    assert res["reason"] == "face shown on phone screen"


def test_matrix_animations_load_orient_and_hold():
    writes = []
    m = hardware.MatrixDisplay(writes.append, brightness=6, animate=False)
    assert {"idle", "motion", "empty", "looking", "checking", "unlocked", "slot_2", "locked_1", "locked_2", "denied", "nomatch", "lockout", "enroll", "offline"} <= set(hardware.MATRIX_ANIMS)
    # Compact 64-bit hex format (16 hex chars per frame)
    assert all(len(f) == 16 for f in hardware.MATRIX_ANIMS["slot_2"]["frames"])
    assert all(len(f) == 16 for f in hardware.MATRIX_ANIMS["locked_1"]["frames"])
    assert hardware.unpack_rows(0x00010386CC783000, rotate=0, flip=False) == (0x00, 0x01, 0x03, 0x86, 0xCC, 0x78, 0x30, 0x00)
    # 90-deg CW rotation moves top-left pixel (0x8000000000000000) to top-right (0x0100000000000000)
    assert hardware.unpack_rows(0x8000000000000000, rotate=1, flip=False) == (0x01, 0, 0, 0, 0, 0, 0, 0)
    m.show("slot_2", hold_s=5.0, now=10.0)
    assert m.current == "slot_2" and len(m._seq) == 54
    # Background idle must not interrupt a held unlocked animation
    m.show("idle", now=11.0)
    assert m.current == "slot_2"
    m.show("idle", now=16.0)
    assert m.current == "idle"
    # Live disappearing-lock countdown: respects lockout intro hold, then erodes rows top-to-bottom -> 3..2..1
    m.show("lockout", hold_s=1.8, now=20.0)
    m.show_countdown(29.0, 30.0, now=20.5)
    assert m.current == "lockout"
    m.show_countdown(28.0, 30.0, now=22.0)
    assert m.current == "lockout_r7" and m.rows[0] != 0
    m.show_countdown(10.0, 30.0, now=40.0)
    assert m.current == "lockout_r2" and m.rows[0] == 0 and m.rows[6] != 0
    m.show_countdown(2.4, 30.0, now=47.6)
    assert m.current == "lockout_3"
    m.show_countdown(0.8, 30.0, now=49.2)
    assert m.current == "lockout_1"


def test_imu_ignores_asleep_zero_vector_instead_of_false_shake(tmp_path):
    """A sleeping/browned-out MPU6050 returns (0,0,0); must return None, not tilt=0 + shake=True."""
    readings = iter([(0.0, 0.0, 0.0), (0.0, 0.0, 1.0)])
    imu = hardware.ImuSensor(lambda: next(readings), baseline_file=tmp_path / "imu.json")
    assert imu.sample(now=10.0) is None
    assert imu.baseline is None
    # Backs off for 2 s, then recovers cleanly once awake
    assert imu.sample(now=11.0) is None
    assert imu.sample(now=13.0) == (0.0, False)
    assert imu.baseline == (0.0, 0.0, 1.0)


def test_cam_debug_annotates_frame_and_serves_http(monkeypatch):
    """Dev-only dev.py cam debug annotates BGR frames and serves /frame.jpg + /status.json without Flask."""
    import json, threading, urllib.request
    import cv2, numpy as np

    monkeypatch.setattr(inference, "load_models", lambda: False)
    img = np.zeros((120, 160, 3), dtype=np.uint8)
    out, dets = dev.annotate_bgr(img, {4: [[1.0, 0.0]]}, fps=12.5, rot=90)
    assert out.shape == img.shape and dets == [] and int(out[:26].sum()) > 0
    ok, buf = cv2.imencode(".jpg", out)
    assert ok

    hub = dev.StreamHub()
    hub.publish(buf.tobytes(), {"fps": 12.5, "enrolled": [4], "faces": []})
    srv = dev.make_cam_server(hub, "127.0.0.1", 0)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/frame.jpg", timeout=2) as r:
            assert r.status == 200 and r.read()[:2] == b"\xff\xd8"
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/status.json", timeout=2) as r:
            assert json.loads(r.read())["enrolled"] == [4]
    finally:
        srv.shutdown()
        srv.server_close()


def test_local_two_scale_antispoof_ensemble_and_focus_guard(tmp_path, monkeypatch):
    """Wide 2.7x model vetoes a tight-only false accept via min(); focus_too_close rejects close-up phone screens."""
    import numpy as np

    class FakeInput:
        name = "in"

    class FakeSess:
        def __init__(self, logits):
            self._logits = np.array([logits], dtype=np.float32)
        def get_inputs(self): return [FakeInput()]
        def run(self, *_): return [self._logits]

    # tight (class 0 = real) scores ~0.95, wide (class 1 = real) scores ~0.05 -> min() = ~0.05!
    monkeypatch.setattr(inference._M, "antispoof", FakeSess([3.0, 0.0]))
    monkeypatch.setattr(inference._M, "antispoof_wide", FakeSess([3.0, 0.0]))
    score, parts = inference.score_local_liveness(np.zeros((200, 200, 3), dtype=np.uint8), 50, 50, 100, 100)
    assert parts["tight"] > 0.9 and parts["wide"] < 0.1 and score == parts["wide"]

    # IMX708 focus guard rejects close-up frame before publishing face attempt
    monkeypatch.setattr(inference, "EMBEDDINGS_FILE", tmp_path / "emb.json")
    monkeypatch.setattr(inference, "analyze", lambda f: ([1.0, 0.0], 0.99, f, None))
    monkeypatch.setattr(hardware, "LAST_LENS_DIOPTERS", 7.5)
    sent = []

    async def go():
        gw = gateway.Gateway()
        gw.waiting, gw.known, gw.client = {4}, {4: [[1.0, 0.0]]}, object()
        async def pub(t, p, **_): sent.append((t, p))
        gw.pub = pub
        await gw.attempt("f1")
        return gw

    gw = asyncio.run(go())
    assert sent == [] and "move back" in gw.last_ai["status"]


def test_bh1750_auto_rewakes_after_zero_powerdown_and_i2c_glitch(monkeypatch):
    """open_light() re-sends 0x10 if BH1750 resets to Power-Down (0x00, 0x00) or throws OSError."""
    import sys, types
    wakes, seq = [], iter([(0, 0), (0, 120), OSError("bus glitch"), (0, 60)])

    class FakeMsg:
        def __init__(self): self.data = (0, 0)
        def __iter__(self): return iter(self.data)

    class FakeBus:
        def __init__(self, _n): pass
        def write_byte(self, addr, cmd): wakes.append((addr, cmd))
        def i2c_rdwr(self, msg):
            nxt = next(seq)
            if isinstance(nxt, Exception):
                raise nxt
            msg.data = nxt

    fake_smbus = types.SimpleNamespace(SMBus=FakeBus, i2c_msg=types.SimpleNamespace(read=lambda a, n: FakeMsg()))
    monkeypatch.setitem(sys.modules, "smbus2", fake_smbus)
    monkeypatch.setattr(hardware, "LIGHT_I2C_ADDR", "0x23")
    monkeypatch.setattr(hardware.time, "sleep", lambda _: None)

    read = hardware.open_light()
    assert wakes == [(0x23, 0x10)]
    # First read gets (0, 0) -> auto-rewakes and re-reads (0, 120) -> 100.0 lux
    assert read() == 100.0 and len(wakes) == 2
    # Transient OSError marks asleep -> next read re-wakes and returns 50.0 lux
    try:
        read()
        assert False, "expected OSError"
    except OSError:
        pass
    assert read() == 50.0 and len(wakes) == 3


def test_vl53l0x_filters_invalid_status_and_blocks_closeup_spoof(monkeypatch):
    """open_tof() returns mm only on status==11 (valid), ignores status 8 (20mm) & 9 (8190mm), and re-wakes on reset."""
    import struct, sys, types
    wakes = []

    def frame(status: int, mm: int, sig_mcps: float = 2.5) -> list[int]:
        return list(struct.pack(">B5xHHH", status << 3, int(sig_mcps * 128), 16, mm))

    frames = iter([frame(8, 20), frame(9, 8190), frame(11, 520), frame(0, 0), frame(11, 180)])

    class FakeBus:
        def __init__(self, _n): pass
        def write_byte_data(self, addr, reg, val):
            if reg == 0x00 and val == 0x02:
                wakes.append(addr)
        def read_byte_data(self, addr, reg): return 0x3C
        def read_i2c_block_data(self, addr, reg, n): return next(frames)

    monkeypatch.setitem(sys.modules, "smbus2", types.SimpleNamespace(SMBus=FakeBus))
    monkeypatch.setattr(hardware, "TOF_I2C_ADDR", "0x29")
    monkeypatch.setattr(hardware.time, "sleep", lambda _: None)

    read = hardware.open_tof()
    assert wakes == [0x29]
    assert read() is None                           # status 8 (phase fail 20 mm) ignored
    assert read() is None                           # status 9 (out of range 8190 mm) ignored
    assert read() == 520                            # status 11 valid -> 520 mm
    assert not hardware.tof_too_close(520, 250)
    # status 0 -> auto-rewakes continuous mode and reads 180 mm (< 250 mm close-up spoof!)
    d = read()
    assert d == 180 and len(wakes) == 2 and hardware.tof_too_close(d, 250)


def test_uart_servo_calibration_frame_roundtrip_and_persist():
    """SerialLink.servo() sends COBS+CRC16 SERVO (0x85) frames to preview and memorize unlock/lock angles."""
    sim, link = dev.open_virtual_esp32(start_threads=True)
    try:
        for _ in range(30):
            if link.last_state is not None:
                break
            time.sleep(0.02)
        assert link.servo("c1_in", 0, 85) is True
        assert link.servo("c1_in", 1, 35) is True
        assert link.servo("c1_in", 2, 125) is True
        assert sim.servo_preview[1] == 125
        assert sim.servo_angles[1] == [35, 125]
    finally:
        sim.close()


def test_empty_courier_drop_suppresses_door_events_so_bridge_resets_to_free():
    """Closing *_out with < 20 g sends only ack(locked) (no door events) so unmodified cloud bridge resets to free."""
    from datetime import UTC, datetime

    sim, link = dev.open_virtual_esp32(start_threads=True)
    sent = []

    async def go():
        gw = gateway.Gateway()
        gw.client = object()
        async def pub(topic, payload, **_): sent.append((topic, payload))
        gw.pub = pub
        n = gateway.Node(link)
        for _ in range(30):
            if link.last_state is not None:
                break
            await asyncio.sleep(0.02)
        await n.tick(gw, 10.0)
        # 1. Empty drop: unlock c1_out, open & close with 0 g -> only ack(locked), NO door events!
        await n.on_cmd(gw, {"request_id": "d1", "cmd": "unlock", "door": "c1_out", "ttl_s": 60, "ts": datetime.now(UTC).isoformat()})
        sim.set_door(0, False)
        sim.set_door(0, True)
        await asyncio.sleep(0.15)
        sent.clear()
        await n.tick(gw, 11.0)
        assert not any(t == "locker/node/door" for t, _ in sent)
        await n.tick(gw, 12.6)
        assert not any(t == "locker/node/door" for t, _ in sent)
        assert any(t == "locker/node/ack" and p["state"] == "locked" for t, p in sent)

        # 2. Real drop: unlock c1_out, open, put 500 g, close -> flushes BOTH door events + ack(locked)!
        await n.on_cmd(gw, {"request_id": "d2", "cmd": "unlock", "door": "c1_out", "ttl_s": 60, "ts": datetime.now(UTC).isoformat()})
        sim.set_door(0, False)
        sim.set_weight(0, 500)
        sim.set_door(0, True)
        await asyncio.sleep(0.15)
        sent.clear()
        await n.tick(gw, 20.0)
        await n.tick(gw, 21.6)
        doors = [p["closed"] for t, p in sent if t == "locker/node/door"]
        assert doors == [False, True]
        assert any(t == "locker/node/ack" and p["state"] == "locked" for t, p in sent)

    try:
        asyncio.run(go())
    finally:
        sim.close()









