import asyncio
import struct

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
