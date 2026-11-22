"""Sensor node relay, ESP32 UART COBS + CRC-16 codec, and MPU6050 IMU (../protocol.md §3-5).
Publishes locker/node/ack, door, telemetry (QoS 0), status (retained), and locker/alert/<type>.
Subscribes to locker/node/cmd (QoS 0, in gateway.run)."""
import asyncio, copy, json, logging, math, os, struct, threading, time
from collections import deque
from datetime import UTC, datetime
from pathlib import Path

try:
    import aiomqtt
    MqttError = aiomqtt.MqttError
except ImportError:  # pragma: no cover
    aiomqtt, MqttError = None, type("MqttError", (Exception,), {})

e = os.environ.get
NODE_SERIAL_PORT, NODE_BAUD = e("NODE_SERIAL_PORT", ""), int(e("NODE_BAUD", "115200"))
NODE_I2C_ADDR = e("NODE_I2C_ADDR", "")          # backwards-compatible alias ("fake" or serial port)
IMU_I2C_ADDR, IMU_BASELINE_FILE = e("IMU_I2C_ADDR", ""), Path(e("IMU_BASELINE_FILE", "imu_baseline.json"))
NODE_POLL_S, TELEMETRY_EVERY_S, STATUS_EVERY_S = 0.2, 1.0, 30
NODE_FAIL_READS, CMD_MAX_AGE_S = 3, 5
DOORS = ("c1_out", "c1_in", "c2_out", "c2_in")
DOOR_OPEN_ALERT_S = int(e("DOOR_OPEN_ALERT_S", "120"))
TILT_ALERT_DEG, SHAKE_G = float(e("TILT_ALERT_DEG", "20")), float(e("SHAKE_G", "0.5"))
TAMPER_COOLDOWN_S, DOOR_SLAM_GRACE_S = float(e("TAMPER_COOLDOWN_S", "60")), float(e("DOOR_SLAM_GRACE_S", "3.0"))
LINK_TIMEOUT_S, R_ACK_TIMEOUT_S, R_MAX_TRIES, CMD_RESULT_TIMEOUT_S = float(e("LINK_TIMEOUT_S", "1.0")), 0.1, 5, 1.0
PROTO_VERSION = 1

T_LINK_ACK, T_HELLO, T_STATE, T_DOOR, T_RESULT, T_ALERT = 0x00, 0x01, 0x02, 0x03, 0x04, 0x05
T_CMD, T_LED, T_TARE, T_SYNC = 0x81, 0x82, 0x83, 0x84
PAYLOAD_LEN = {T_LINK_ACK: 1, T_HELLO: 5, T_STATE: 7, T_DOOR: 2, T_RESULT: 4, T_ALERT: 2,
               T_CMD: 3, T_LED: 3, T_TARE: 1, T_SYNC: 0}
R_TYPES = {T_HELLO, T_DOOR, T_RESULT, T_ALERT, T_CMD, T_LED, T_TARE, T_SYNC}
RESULT_REASONS = {0: None, 1: "interlock", 2: "door_open", 3: "fault", 4: "fault"}
ALERT_TYPES = {
    1: ("forced_door", "door opened while its latch was locked"),
    2: ("door_left_open", f"open for {DOOR_OPEN_ALERT_S} s"),
    3: ("interlock_fault", "both doors open or latch fault"),
}

log = logging.getLogger("node")


# ---- COBS + CRC-16/CCITT-FALSE frame codec (protocol.md §3.2) ----------------
def crc16_ccitt(data: bytes) -> int:
    crc = 0xFFFF
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if (crc & 0x8000) else (crc << 1) & 0xFFFF
    return crc


def cobs_encode(data: bytes) -> bytes:
    out, block = bytearray(), bytearray()
    for b in data:
        if b == 0:
            out.append(len(block) + 1); out.extend(block); block.clear()
        else:
            block.append(b)
            if len(block) == 254:
                out.append(255); out.extend(block); block.clear()
    out.append(len(block) + 1); out.extend(block)
    return bytes(out)


def cobs_decode(data: bytes) -> bytes:
    if not data or 0 in data:
        raise ValueError("invalid COBS data")
    out, i, n = bytearray(), 0, len(data)
    while i < n:
        code = data[i]
        end = i + code
        if end > n:
            raise ValueError("COBS code overflows buffer")
        out.extend(data[i + 1:end])
        i = end
        if code < 255 and i < n:
            out.append(0)
    return bytes(out)


def encode_frame(ftype: int, seq: int, payload: bytes = b"") -> bytes:
    seq = 0 if ftype not in R_TYPES else seq
    if ftype in R_TYPES and not (1 <= seq <= 255):
        raise ValueError(f"R-frame seq must be 1..255, got {seq}")
    if ftype in PAYLOAD_LEN and len(payload) != PAYLOAD_LEN[ftype]:
        raise ValueError(f"bad payload length for 0x{ftype:02x}: {len(payload)}")
    body = bytes([ftype, seq]) + payload
    return cobs_encode(body + struct.pack("<H", crc16_ccitt(body))) + b"\x00"


def decode_frame(wire: bytes) -> tuple[int, int, bytes]:
    wire = wire[:-1] if wire.endswith(b"\x00") else wire
    if not wire or len(wire) > 32:
        raise ValueError("frame empty or exceeds 32 bytes")
    raw = cobs_decode(wire)
    if len(raw) < 4 or crc16_ccitt(raw[:-2]) != struct.unpack("<H", raw[-2:])[0]:
        raise ValueError("short frame or CRC mismatch")
    ftype, seq, payload = raw[0], raw[1], raw[2:-2]
    if (ftype in PAYLOAD_LEN and len(payload) != PAYLOAD_LEN[ftype]) or (ftype in R_TYPES and seq == 0):
        raise ValueError(f"invalid payload length or seq for 0x{ftype:02x}")
    return ftype, seq, payload


def parse_state(payload: bytes) -> tuple[dict[str, int], dict[str, bool], dict[str, str], int]:
    w1, w2, closed, locked, faults = struct.unpack("<hhBBB", payload)
    weight_g = {k: int(w) for k, w, bit in (("1", w1, 1), ("2", w2, 2)) if not (faults & bit)}
    doors = {d: bool((closed >> i) & 1) for i, d in enumerate(DOORS)}
    locks = {d: ("locked" if ((locked >> i) & 1) else "unlocked") for i, d in enumerate(DOORS)}
    return weight_g, doors, locks, faults


# ---- IMU math & MPU6050 (protocol.md §2.3, §2.4) -----------------------------
def tilt_angle_deg(g_now: tuple[float, float, float], g_base: tuple[float, float, float]) -> float:
    na, nb = math.hypot(*g_now), math.hypot(*g_base)
    if na < 1e-6 or nb < 1e-6:
        return 0.0
    cos_a = max(-1.0, min(1.0, sum(a * b for a, b in zip(g_now, g_base)) / (na * nb)))
    return round(math.degrees(math.acos(cos_a)), 1)


def is_shake(g_now: tuple[float, float, float], shake_g: float = SHAKE_G) -> bool:
    return abs(math.hypot(*g_now) - 1.0) >= shake_g


class ImuSensor:
    def __init__(self, read_accel, baseline_file: Path = IMU_BASELINE_FILE):
        self._read, self.baseline_file = read_accel, baseline_file
        self.baseline = self._load_baseline()
        self.last_shake_at, self.next_retry = -math.inf, 0.0

    def _load_baseline(self) -> tuple[float, float, float] | None:
        try:
            v = json.loads(self.baseline_file.read_text())["g"]
            return (float(v[0]), float(v[1]), float(v[2]))
        except Exception:
            return None

    def _save(self, g: tuple[float, float, float]):
        self.baseline = g
        try:
            self.baseline_file.write_text(json.dumps({"g": list(g)}))
        except OSError:
            pass

    def calibrate(self, samples: int = 10) -> tuple[float, float, float]:
        n = max(1, samples)
        readings = [self._read() for _ in range(n)]
        self._save(tuple(round(sum(col) / n, 4) for col in zip(*readings)))
        return self.baseline

    def sample(self, now: float | None = None) -> tuple[float, bool] | None:
        now = time.monotonic() if now is None else now
        if now < self.next_retry:
            return None
        try:
            g = self._read()
        except OSError:
            log.warning("MPU6050 read failed; retrying in 10 s")
            self.next_retry = now + 10.0
            return None
        if self.baseline is None:
            self._save(g)
        if is_shake(g):
            self.last_shake_at = now
        return tilt_angle_deg(g, self.baseline), (now - self.last_shake_at) <= 1.0


def open_imu() -> ImuSensor | None:
    if not IMU_I2C_ADDR:
        return log.info("IMU_I2C_ADDR empty: no MPU6050 wired")
    from smbus2 import SMBus
    addr, bus = int(IMU_I2C_ADDR, 0), SMBus(1)
    bus.write_byte_data(addr, 0x6B, 0x00)   # wake MPU6050 (±2 g = 16384 LSB/g)
    time.sleep(0.05)                        # wait for MEMS oscillator startup
    return ImuSensor(lambda: tuple(v / 16384.0 for v in struct.unpack(">hhh", bytes(bus.read_i2c_block_data(addr, 0x3B, 6)))))


# ---- pure rules (tested in tests/test_node.py) -------------------------------
def cmd_fresh(m: dict, now: datetime) -> bool:
    try:
        return abs((now - datetime.fromisoformat(m["ts"])).total_seconds()) <= CMD_MAX_AGE_S
    except (KeyError, TypeError, ValueError):
        return False


def changes(prev: dict | None, cur: dict) -> list[tuple[str, dict]]:
    if prev is None:
        return []
    out = [("door", {"door": d, "closed": cur["doors"][d]}) for d in DOORS if cur["doors"].get(d) != prev["doors"].get(d)]
    out += [("ack", {"request_id": None, "door": d, "state": "locked", "ok": True, "reason": None})
            for d in DOORS if prev["locks"].get(d) == "unlocked" and cur["locks"].get(d) == "locked"]
    return out


def _tampered(s: dict, suppress_shake: bool = False) -> bool:
    return (s.get("tilt_deg") or 0.0) >= TILT_ALERT_DEG or (not suppress_shake and bool(s.get("shake")))


def alerts(prev: dict | None, cur: dict, open_since: dict[str, float], now: float, *,
           suppress_shake: bool = False, dark: bool = False, present: bool = False,
           skip_door_alerts: bool = False) -> list[dict]:
    out = []
    if not skip_door_alerts:
        for d in DOORS:
            if cur["doors"].get(d, True):
                open_since.pop(d, None)
                continue
            if prev and prev["doors"].get(d, True) and prev["locks"].get(d) == "locked" and cur["locks"].get(d) == "locked":
                out.append({"type": "forced_door", "door": d, "detail": "door opened while its latch was locked"})
            if now - open_since.setdefault(d, now) >= DOOR_OPEN_ALERT_S:
                out.append({"type": "door_left_open", "door": d, "detail": f"open for {DOOR_OPEN_ALERT_S} s"})
                open_since[d] = math.inf
    if _tampered(cur, suppress_shake) and not (prev and _tampered(prev, suppress_shake)):
        parts = [f"tilt {cur['tilt_deg']} deg"] if (cur.get("tilt_deg") or 0.0) >= TILT_ALERT_DEG else []
        if cur.get("shake") and not suppress_shake:
            parts.append("shake")
        detail = ", ".join(parts or [f"tilt {cur.get('tilt_deg', 0)} deg"])
        detail += " (in the dark)" if dark else (" (person present)" if present else "")
        out.append({"type": "tamper", "door": None, "detail": detail})
    return out


# ---- links -------------------------------------------------------------------
class FakeNode:
    """In-memory ESP32 for plumbing tests (NODE_SERIAL_PORT=fake)."""
    fw = "fake"

    def __init__(self):
        self.doors = {d: True for d in DOORS}
        self.locks = {d: "locked" for d in DOORS}
        self.weight_g, self.tilt_deg, self.shake = {"1": 0, "2": 0}, 0.0, False
        self.leds = {0: (0, 0), 1: (0, 0)}

    def read(self) -> dict:
        return copy.deepcopy({"weight_g": self.weight_g, "doors": self.doors, "locks": self.locks,
                              "tilt_deg": self.tilt_deg, "shake": self.shake})

    def unlock(self, door: str, ttl_s: int) -> dict:
        c = door[:2]
        other = f"{c}_in" if door.endswith("_out") else f"{c}_out"
        if not (self.doors[f"{c}_out"] and self.doors[f"{c}_in"] and self.locks[other] == "locked"):
            return {"ok": False, "state": self.locks[door], "reason": "interlock"}
        self.locks[door] = "unlocked"
        return {"ok": True, "state": "unlocked", "reason": None}

    def lock(self, door: str) -> dict:
        self.locks[door] = "locked"
        return {"ok": True, "state": "locked", "reason": None}

    def led(self, slot: int, pattern: int, hold_s: int = 5) -> bool:
        self.leds[slot] = (pattern, hold_s)
        return True

    def tare(self, slot: int) -> bool:
        c = f"c{slot + 1}"
        if self.doors[f"{c}_out"] and self.doors[f"{c}_in"]:
            self.weight_g[str(slot + 1)] = 0
            return True
        return False


class VirtualEsp32:
    """Virtual ESP32 node speaking the real COBS + CRC-16 UART binary protocol (protocol.md §3) over an OS pty pair."""

    def __init__(self, master_fd: int, slave_fd: int):
        self.fd, self.slave_fd = master_fd, slave_fd
        self._lock = threading.Lock()
        os.set_blocking(self.fd, False)
        self.rx_buf = bytearray()
        self.tx_seq, self.last_rx_seq = 0, 0
        self.weights = [0, 0]                   # slot 1, slot 2 raw load cell grams
        self.tare_g = [0, 0]                    # slot 1, slot 2 tare offset grams (net sent = weights - tare_g)
        self.doors = [True, True, True, True]   # True = closed
        self.locks = [True, True, True, True]   # True = locked (servo latch)
        self.opened = [False, False, False, False]
        self.ttl_end = [0.0, 0.0, 0.0, 0.0]
        self.leds = [(0, 0), (0, 0)]
        self.faults = 0
        self.last_state_at = 0.0
        self._closed = False
        self._send(T_HELLO, struct.pack("<BBBBB", PROTO_VERSION, 1, 0, 0, 1))

    def _next_seq(self) -> int:
        self.tx_seq = 1 if self.tx_seq >= 255 else self.tx_seq + 1
        return self.tx_seq

    def _send(self, ftype: int, payload: bytes = b""):
        seq = self._next_seq() if ftype in R_TYPES else 0
        try:
            os.write(self.fd, encode_frame(ftype, seq, payload))
        except OSError:
            pass

    def set_door(self, idx: int, closed: bool):
        with self._lock:
            if self.doors[idx] == closed:
                return
            self.doors[idx] = closed
            self._send(T_DOOR, bytes([idx, int(closed)]))
            if not closed:
                if self.locks[idx]:
                    self._send(T_ALERT, bytes([1, idx]))             # forced_door
                else:
                    self.opened[idx] = True
                if not self.doors[idx ^ 1]:
                    self._send(T_ALERT, bytes([3, idx]))             # interlock_fault (both doors of slot open)
            elif not self.locks[idx] and self.opened[idx]:
                self.locks[idx], self.opened[idx], self.ttl_end[idx] = True, False, 0.0
                self._send(T_RESULT, struct.pack("<BBBB", 0, idx, 1, 0))   # self-relock on close

    def set_weight(self, slot: int, grams: int):
        with self._lock:
            self.weights[slot] = max(-32768, min(32767, int(grams)))
            self.last_state_at = 0.0

    def set_tare(self, slot: int, grams: int):
        with self._lock:
            self.tare_g[slot] = max(-32768, min(32767, int(grams)))
            self.last_state_at = 0.0

    def net_weight(self, slot: int) -> int:
        return max(-32768, min(32767, self.weights[slot] - self.tare_g[slot]))

    def tick(self, now: float | None = None):
        with self._lock:
            now = time.monotonic() if now is None else now
            try:
                while chunk := os.read(self.fd, 128):
                    for b in chunk:
                        if b == 0:
                            if self.rx_buf:
                                raw = bytes(self.rx_buf); self.rx_buf.clear()
                                self._on_frame(raw, now)
                        else:
                            self.rx_buf.append(b)
                            if len(self.rx_buf) > 32:
                                self.rx_buf.clear()
            except BlockingIOError:
                pass
            except OSError:
                return
            for i in range(4):
                if not self.locks[i] and not self.opened[i] and self.ttl_end[i] and now >= self.ttl_end[i]:
                    self.locks[i], self.ttl_end[i] = True, 0.0
                    self._send(T_RESULT, struct.pack("<BBBB", 0, i, 1, 0))
            if now - self.last_state_at >= 0.1:
                self.last_state_at = now
                closed_bits = sum((1 << i) for i, c in enumerate(self.doors) if c)
                locked_bits = sum((1 << i) for i, l in enumerate(self.locks) if l)
                self._send(T_STATE, struct.pack("<hhBBB", self.net_weight(0), self.net_weight(1), closed_bits, locked_bits, self.faults))

    def _on_frame(self, raw: bytes, now: float):
        try:
            ftype, seq, payload = decode_frame(raw)
        except ValueError:
            return
        if ftype == T_LINK_ACK:
            return
        if ftype in R_TYPES:
            self._send(T_LINK_ACK, bytes([seq]))
            if ftype != T_SYNC and seq == self.last_rx_seq:
                return
            self.last_rx_seq = seq
        if ftype == T_SYNC:
            self._send(T_HELLO, struct.pack("<BBBBB", PROTO_VERSION, 1, 0, 0, 1))
        elif ftype == T_CMD:
            op, idx, ttl = struct.unpack("<BBB", payload)
            if idx >= 4 or op not in (0, 1):
                return self._send(T_RESULT, struct.pack("<BBBB", seq, idx, 1, 4))
            if op == 0:
                self.locks[idx], self.opened[idx], self.ttl_end[idx] = True, False, 0.0
                return self._send(T_RESULT, struct.pack("<BBBB", seq, idx, 1, 0))
            slot_base = (idx // 2) * 2
            other = idx ^ 1
            if not (self.doors[slot_base] and self.doors[slot_base + 1] and self.locks[other]):
                return self._send(T_RESULT, struct.pack("<BBBB", seq, idx, int(self.locks[idx]), 1))
            self.locks[idx], self.opened[idx] = False, False
            self.ttl_end[idx] = now + (ttl or 60)
            self._send(T_RESULT, struct.pack("<BBBB", seq, idx, 0, 0))
        elif ftype == T_LED and payload[0] < 2:
            self.leds[payload[0]] = (payload[1], payload[2])
        elif ftype == T_TARE and payload[0] < 2:
            s = payload[0]
            if self.doors[s * 2] and self.doors[s * 2 + 1]:
                self.tare_g[s] = self.weights[s]
                self.last_state_at = 0.0

    def loop(self):
        while not self._closed:
            self.tick()
            time.sleep(0.02)

    def close(self):
        self._closed = True
        for fd in (self.fd, self.slave_fd):
            try:
                os.close(fd)
            except OSError:
                pass


def open_virtual_esp32(*, start_threads: bool = False) -> tuple[VirtualEsp32, "SerialLink"]:
    """Create a VirtualEsp32 and a SerialLink connected over an OS pseudo-terminal (pty) pair."""
    import pty, serial
    master_fd, slave_fd = pty.openpty()
    port = serial.Serial(os.ttyname(slave_fd), NODE_BAUD, timeout=0.02)
    sim = VirtualEsp32(master_fd, slave_fd)
    link = SerialLink(port, start_thread=start_threads)
    link.sim = sim
    if start_threads:
        threading.Thread(target=sim.loop, daemon=True, name="virtual-esp32").start()
    return sim, link


class SerialLink:
    """UART COBS + CRC-16 transport to the ESP32 (protocol.md §3)."""
    handles_events = True

    def __init__(self, port, *, start_thread: bool = False):
        self.port, self.fw, self.proto_ok, self.status_reason = port, "0.0.0", True, None
        self.last_rx, self.last_state = -math.inf, None
        self.rx_buf, self.bad_frames, self.unknown_types = bytearray(), 0, set()
        self.tx_seq, self.last_rx_seq, self._acked_seq = 0, 0, 0
        self._cv, self._tx_lock, self._rx_lock = threading.Condition(), threading.Lock(), threading.Lock()
        self._results: dict[int, tuple[int, int, int]] = {}
        self.events: deque[tuple[str, dict]] = deque()
        self._threaded = start_thread
        if start_thread:
            self.send_sync(wait=False)
            threading.Thread(target=self._reader_loop, daemon=True, name="esp32-uart").start()

    def _next_seq(self) -> int:
        self.tx_seq = 1 if self.tx_seq >= 255 else self.tx_seq + 1
        return self.tx_seq

    def _write(self, data: bytes):
        self.port.write(data)
        if hasattr(self.port, "flush"):
            self.port.flush()

    def _reader_loop(self):
        while not getattr(getattr(self, "sim", None), "_closed", False):
            try:
                if chunk := self.port.read(64):
                    self.feed(chunk)
            except Exception:
                if getattr(getattr(self, "sim", None), "_closed", False):
                    break
                log.exception("serial read error")
                time.sleep(0.2)

    def step(self):
        if self._threaded:
            return
        with self._rx_lock:
            if hasattr(self, "sim"):
                self.sim.tick()
            if (n := getattr(self.port, "in_waiting", 0)) > 0:
                try:
                    self.feed(self.port.read(n))
                except OSError:
                    pass

    def _note_bad(self):
        self.bad_frames += 1
        if self.bad_frames % 100 == 0:
            log.warning("dropped %d bad serial frames so far", self.bad_frames)

    def feed(self, data: bytes, now: float | None = None):
        now = time.monotonic() if now is None else now
        for b in data:
            if b == 0:
                if self.rx_buf:
                    raw = bytes(self.rx_buf)
                    self.rx_buf.clear()
                    self._on_frame(raw, now)
            else:
                self.rx_buf.append(b)
                if len(self.rx_buf) > 32:
                    self.rx_buf.clear()
                    self._note_bad()

    def _on_frame(self, raw: bytes, now: float):
        try:
            ftype, seq, payload = decode_frame(raw)
        except ValueError:
            return self._note_bad()
        self.last_rx = now
        if ftype == T_LINK_ACK:
            with self._cv:
                self._acked_seq = payload[0]
                self._cv.notify_all()
            return
        if ftype in R_TYPES:
            self._write(encode_frame(T_LINK_ACK, 0, bytes([seq])))
            if ftype != T_HELLO and seq == self.last_rx_seq:
                return
            self.last_rx_seq = seq
        if ftype == T_HELLO:
            proto, maj, min_, pat, _ = struct.unpack("<BBBBB", payload)
            self.fw, self.proto_ok = f"{maj}.{min_}.{pat}", (proto == PROTO_VERSION)
            self.status_reason = None if self.proto_ok else f"proto {proto}"
        elif ftype == T_STATE:
            w, doors, locks, _ = parse_state(payload)
            self.last_state = {"weight_g": w, "doors": doors, "locks": locks}
        elif ftype == T_DOOR and payload[0] < len(DOORS):
            door, closed = DOORS[payload[0]], bool(payload[1])
            if self.last_state:
                self.last_state["doors"][door] = closed
            self.events.append(("door", {"door": door, "closed": closed}))
        elif ftype == T_RESULT:
            cmd_seq, d_idx, locked_b, code = struct.unpack("<BBBB", payload)
            state = "locked" if locked_b else "unlocked"
            if d_idx < len(DOORS) and self.last_state:
                self.last_state["locks"][DOORS[d_idx]] = state
            if cmd_seq == 0 and d_idx < len(DOORS):
                self.events.append(("ack", {"request_id": None, "door": DOORS[d_idx], "state": state,
                                            "ok": code == 0, "reason": RESULT_REASONS.get(code, "fault")}))
            else:
                with self._cv:
                    self._results[cmd_seq] = (d_idx, locked_b, code)
                    self._cv.notify_all()
        elif ftype == T_ALERT and payload[0] in ALERT_TYPES:
            atype, detail = ALERT_TYPES[payload[0]]
            door = DOORS[payload[1]] if payload[1] < len(DOORS) else None
            self.events.append(("alert", {"type": atype, "door": door, "detail": detail}))
        elif ftype not in self.unknown_types:
            self.unknown_types.add(ftype)
            log.warning("unknown serial frame type 0x%02x", ftype)

    def _wait_for(self, pred, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not self._threaded:
                self.step()
            with self._cv:
                if pred():
                    return True
                rem = deadline - time.monotonic()
                if rem > 0 and (self._threaded or not hasattr(self.port, "in_waiting")):
                    self._cv.wait(timeout=min(rem, 0.02))
            if not self._threaded and hasattr(self.port, "in_waiting"):
                time.sleep(0.002)
        return False

    def send_r(self, ftype: int, payload: bytes = b"") -> int:
        with self._tx_lock:
            seq = self._next_seq()
            frame = encode_frame(ftype, seq, payload)
            for _ in range(R_MAX_TRIES):
                self._write(frame)
                if self._wait_for(lambda: self._acked_seq == seq, R_ACK_TIMEOUT_S):
                    return seq
            raise OSError(f"no LINK_ACK for frame 0x{ftype:02x} seq {seq}")

    def send_sync(self, wait: bool = True):
        self.last_rx_seq = 0
        self.send_r(T_SYNC) if wait else self._write(encode_frame(T_SYNC, self._next_seq()))

    def _cmd(self, op: int, door: str, ttl_s: int = 60) -> dict:
        if not self.proto_ok:
            return {"ok": False, "state": "locked", "reason": "fault"}
        try:
            seq = self.send_r(T_CMD, struct.pack("<BBB", op, DOORS.index(door), max(1, min(255, int(ttl_s))) if op else 0))
        except OSError:
            return {"ok": False, "state": "locked", "reason": "fault"}
        if self._wait_for(lambda: seq in self._results, CMD_RESULT_TIMEOUT_S):
            with self._cv:
                _, locked_b, code = self._results.pop(seq)
            return {"ok": code == 0, "state": "locked" if locked_b else "unlocked",
                    "reason": RESULT_REASONS.get(code, "fault")}
        return {"ok": False, "state": "locked", "reason": "fault"}

    def unlock(self, door: str, ttl_s: int) -> dict: return self._cmd(1, door, ttl_s)
    def lock(self, door: str) -> dict: return self._cmd(0, door, 0)

    def led(self, slot: int, pattern: int, hold_s: int = 5) -> bool:
        try:
            self.send_r(T_LED, struct.pack("<BBB", slot, pattern, max(0, min(255, hold_s))))
            return True
        except OSError:
            return False

    def tare(self, slot: int) -> bool:
        try:
            self.send_r(T_TARE, struct.pack("<B", slot))
            return True
        except OSError:
            return False

    def read(self, now: float | None = None) -> dict:
        self.step()
        now = time.monotonic() if now is None else now
        if not self.proto_ok or self.last_state is None or (now - self.last_rx) > LINK_TIMEOUT_S:
            raise OSError(self.status_reason or "link_timeout")
        return copy.deepcopy(self.last_state)


def open_node():
    if not (cfg := NODE_SERIAL_PORT or NODE_I2C_ADDR):
        return log.info("NODE_SERIAL_PORT empty: no sensor node, locker/node/* not sent")
    if cfg == "fake":
        return FakeNode()
    if cfg in ("sim", "pty"):
        return open_virtual_esp32(start_threads=True)[1]
    import serial
    return SerialLink(serial.Serial(cfg, NODE_BAUD, timeout=0.05), start_thread=True)


# ---- relay -------------------------------------------------------------------
class Node:
    def __init__(self, link, imu: ImuSensor | None = None):
        self.link, self.imu, self.lock = link, imu, asyncio.Lock()
        self.prev, self.online, self.online_reason = None, None, None
        self.fails, self.next_tel, self.next_status = 0, 0.0, 0.0
        self.open_since: dict[str, float] = {}
        self.last_tamper_at, self.last_door_activity = -math.inf, -math.inf

    async def _send(self, gw, topic: str, payload: dict, qos=1, retain=False):
        if gw.client is not None:
            try:
                await gw.pub(topic, payload, retain=retain, qos=qos)
            except MqttError:
                pass

    async def announce(self, gw):
        if self.online is not None:
            p = {"online": True, "fw": self.link.fw} if self.online else {"online": False}
            if not self.online and self.online_reason:
                p["reason"] = self.online_reason
            await self._send(gw, "locker/node/status", p, retain=True)

    async def _status(self, gw, online: bool, now: float, reason: str | None = None):
        if online != self.online or reason != self.online_reason or now >= self.next_status:
            self.online, self.online_reason, self.next_status = online, reason, now + STATUS_EVERY_S
            await self.announce(gw)

    async def led(self, slot: int, pattern: int, hold_s: int = 5):
        if hasattr(self.link, "led"):
            async with self.lock:
                await asyncio.to_thread(self.link.led, slot, pattern, hold_s)

    async def on_cmd(self, gw, m: dict):
        if not cmd_fresh(m, datetime.now(UTC)):
            return log.warning("dropped stale node/cmd: %s", m.get("request_id"))
        cmd = m.get("cmd")
        if cmd == "imu_calibrate":
            if self.imu:
                await asyncio.to_thread(self.imu.calibrate)
            return
        if cmd == "tare":
            if (comp := int(m.get("compartment", 0))) in (1, 2) and hasattr(self.link, "tare"):
                async with self.lock:
                    await asyncio.to_thread(self.link.tare, comp - 1)
            return
        if (door := m.get("door")) not in DOORS or cmd not in ("unlock", "lock"):
            return log.warning("bad node/cmd %s", m)
        try:
            async with self.lock:
                fn = (self.link.unlock, (door, int(m.get("ttl_s", 60)))) if cmd == "unlock" else (self.link.lock, (door,))
                r = await asyncio.to_thread(fn[0], *fn[1])
        except OSError:
            r = {"ok": False, "state": "locked", "reason": "fault"}
        if r.get("ok"):
            self.last_door_activity = time.monotonic()
        if self.prev:
            self.prev["locks"][door] = r["state"]
        await self._send(gw, "locker/node/ack", {"request_id": m.get("request_id"), "door": door,
                                                 "state": r["state"], "ok": r["ok"], "reason": r["reason"]})
        if r["reason"] == "interlock":
            await self._send(gw, "locker/alert/interlock_fault",
                             {"type": "interlock_fault", "door": door, "detail": "node refused unlock"})

    async def tick(self, gw, now: float):
        try:
            async with self.lock:
                cur = await asyncio.to_thread(self.link.read)
        except OSError as err:
            self.fails += 1
            if self.fails >= NODE_FAIL_READS:
                reason = getattr(self.link, "status_reason", None) or (str(err) if str(err).startswith("proto ") else None)
                await self._status(gw, False, now, reason=reason)
            return
        if self.online is False and hasattr(self.link, "send_sync"):
            try:
                await asyncio.to_thread(self.link.send_sync, False)
            except OSError:
                pass
        self.fails = 0
        await self._status(gw, True, now)

        if self.imu is not None:
            if (imu_r := await asyncio.to_thread(self.imu.sample, now)) is not None:
                cur["tilt_deg"], cur["shake"] = imu_r
            else:
                cur.pop("tilt_deg", None); cur.pop("shake", None)

        handles_ev = getattr(self.link, "handles_events", False)
        events = []
        if handles_ev:
            while self.link.events:
                events.append(self.link.events.popleft())
        else:
            events = changes(self.prev, cur)
        for kind, p in events:
            if kind == "door":
                self.last_door_activity = now
            await self._send(gw, f"locker/alert/{p['type']}" if kind == "alert" else f"locker/node/{kind}", p)

        legit_open = any(not cur["doors"].get(d, True) and cur["locks"].get(d) == "unlocked" for d in DOORS)
        suppress_shake = legit_open or (now - self.last_door_activity) <= DOOR_SLAM_GRACE_S
        dark = getattr(gw, "lux", None) is not None and getattr(gw, "lux", math.inf) < getattr(gw, "lux_dark", 50.0)
        for a in alerts(self.prev, cur, self.open_since, now, suppress_shake=suppress_shake, dark=dark,
                        present=bool(getattr(gw, "present", False)), skip_door_alerts=handles_ev):
            if a["type"] == "tamper":
                if now - self.last_tamper_at < TAMPER_COOLDOWN_S:
                    continue
                self.last_tamper_at = now
            await self._send(gw, f"locker/alert/{a['type']}", a)

        if now >= self.next_tel:
            self.next_tel = now + TELEMETRY_EVERY_S
            await self._send(gw, "locker/node/telemetry", dict(cur), qos=0)
        self.prev = cur

    async def loop(self, gw):
        while True:
            try:
                await self.tick(gw, time.monotonic())
            except Exception:
                log.exception("node tick failed")
                await asyncio.sleep(1)
            await asyncio.sleep(NODE_POLL_S)
