"""ESP32 UART transport: COBS + CRC-16/CCITT-FALSE codec, SerialLink, and state/alert rules (../protocol.md §3-5).
Pure UART & protocol layer (all MQTT lives in gateway.py)."""
import binascii, copy, logging, math, os, struct, threading, time
from collections import deque
from datetime import datetime
from cobs import cobs

e = os.environ.get
NODE_SERIAL_PORT, NODE_BAUD = e("NODE_SERIAL_PORT", ""), int(e("NODE_BAUD", "115200"))
NODE_POLL_S, TELEMETRY_EVERY_S, STATUS_EVERY_S = 0.2, 1.0, 30
NODE_FAIL_READS, CMD_MAX_AGE_S = 3, 5
DOORS = ("c1_out", "c1_in", "c2_out", "c2_in")
DOOR_OPEN_ALERT_S = int(e("DOOR_OPEN_ALERT_S", "120"))
TILT_ALERT_DEG = float(e("TILT_ALERT_DEG", "20"))
TAMPER_COOLDOWN_S, DOOR_SLAM_GRACE_S = float(e("TAMPER_COOLDOWN_S", "60")), float(e("DOOR_SLAM_GRACE_S", "3.0"))
LINK_TIMEOUT_S, R_ACK_TIMEOUT_S, R_MAX_TRIES, CMD_RESULT_TIMEOUT_S = float(e("LINK_TIMEOUT_S", "1.0")), 0.1, 5, 1.0
PROTO_VERSION = 1

T_LINK_ACK, T_HELLO, T_STATE, T_DOOR, T_RESULT, T_ALERT = 0x00, 0x01, 0x02, 0x03, 0x04, 0x05
T_CMD, T_LED, T_TARE, T_SYNC, T_SERVO = 0x81, 0x82, 0x83, 0x84, 0x85
PAYLOAD_LEN = {T_LINK_ACK: 1, T_HELLO: 5, T_STATE: 7, T_DOOR: 2, T_RESULT: 4, T_ALERT: 2,
               T_CMD: 3, T_LED: 3, T_TARE: 1, T_SYNC: 0, T_SERVO: 3}
R_TYPES = {T_HELLO, T_DOOR, T_RESULT, T_ALERT, T_CMD, T_LED, T_TARE, T_SYNC, T_SERVO}
RESULT_REASONS = {0: None, 1: "interlock", 2: "door_open", 3: "fault", 4: "fault"}
ALERT_TYPES = {
    1: ("forced_door", "door opened while its latch was locked"),
    2: ("door_left_open", f"open for {DOOR_OPEN_ALERT_S} s"),
    3: ("interlock_fault", "both doors open or latch fault"),
}

log = logging.getLogger("node")


# ---- COBS + CRC-16/CCITT-FALSE frame codec (protocol.md §3.2) ----------------
def crc16_ccitt(data: bytes) -> int:
    return binascii.crc_hqx(data, 0xFFFF)


def encode_frame(ftype: int, seq: int, payload: bytes = b"") -> bytes:
    seq = 0 if ftype not in R_TYPES else seq
    if ftype in R_TYPES and not (1 <= seq <= 255):
        raise ValueError(f"R-frame seq must be 1..255, got {seq}")
    if ftype in PAYLOAD_LEN and len(payload) != PAYLOAD_LEN[ftype]:
        raise ValueError(f"bad payload length for 0x{ftype:02x}: {len(payload)}")
    body = bytes([ftype, seq]) + payload
    return cobs.encode(body + struct.pack("<H", crc16_ccitt(body))) + b"\x00"


def decode_frame(wire: bytes) -> tuple[int, int, bytes]:
    wire = wire[:-1] if wire.endswith(b"\x00") else wire
    if not wire or len(wire) > 32:
        raise ValueError("frame empty or exceeds 32 bytes")
    try:
        raw = cobs.decode(wire)
    except cobs.DecodeError as err:
        raise ValueError(str(err)) from err
    if len(raw) < 4 or crc16_ccitt(raw[:-2]) != struct.unpack("<H", raw[-2:])[0]:
        raise ValueError("short frame or CRC mismatch")
    ftype, seq, payload = raw[0], raw[1], raw[2:-2]
    if (ftype in PAYLOAD_LEN and len(payload) != PAYLOAD_LEN[ftype]) or (ftype in R_TYPES and seq == 0):
        raise ValueError(f"invalid payload length or seq for 0x{ftype:02x}")
    return ftype, seq, payload


def parse_state(payload: bytes) -> tuple[dict[str, int], dict[str, bool], dict[str, str], int]:
    w1, w2, closed, locked, faults = struct.unpack("<hhBBB", payload)
    weight_g = {k: max(0, int(w)) for k, w, bit in (("1", w1, 1), ("2", w2, 2)) if not (faults & bit)}
    doors = {d: bool((closed >> i) & 1) for i, d in enumerate(DOORS)}
    locks = {d: ("locked" if ((locked >> i) & 1) else "unlocked") for i, d in enumerate(DOORS)}
    return weight_g, doors, locks, faults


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
    tilted = (cur.get("tilt_deg") or 0.0) >= TILT_ALERT_DEG
    shaken = not suppress_shake and bool(cur.get("shake"))
    prev_tilted = bool(prev and (prev.get("tilt_deg") or 0.0) >= TILT_ALERT_DEG)
    prev_shaken = bool(prev and not suppress_shake and prev.get("shake"))
    if (tilted and not prev_tilted) or (shaken and not prev_shaken):
        parts = [f"tilt {cur['tilt_deg']} deg"] if tilted else []
        if shaken:
            parts.append("shake")
        detail = ", ".join(parts or [f"tilt {cur.get('tilt_deg', 0)} deg"])
        detail += " (in the dark)" if dark else (" (person present)" if present else "")
        out.append({"type": "tamper", "door": None, "detail": detail})
    return out


# ---- UART link (dev FakeNode / VirtualEsp32 live in dev.py) ------------------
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

    def servo(self, door: str | int, op: int, angle: int) -> bool:
        """Send SERVO (0x85): op 0=preview angle, 1=save unlockedDeg, 2=save lockedDeg (0..180 deg)."""
        idx = door if isinstance(door, int) else DOORS.index(door)
        if not (0 <= idx < len(DOORS)) or op not in (0, 1, 2):
            return False
        try:
            self.send_r(T_SERVO, struct.pack("<BBB", idx, op, max(0, min(180, int(angle)))))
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
    if not (cfg := NODE_SERIAL_PORT):
        return log.info("NODE_SERIAL_PORT empty: no ESP32 UART configured")
    if cfg in ("fake", "sim", "pty"):
        import dev
        return dev.FakeNode() if cfg == "fake" else dev.open_virtual_esp32(start_threads=True)[1]
    import serial
    return SerialLink(serial.Serial(cfg, NODE_BAUD, timeout=0.05), start_thread=True)
