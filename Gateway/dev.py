"""Dev/simulation helpers kept out of production gateway.py and node.py:
- FakeNode: in-memory ESP32 stub (NODE_SERIAL_PORT=fake)
- VirtualEsp32 / open_virtual_esp32: real COBS+CRC-16 UART simulator over an OS pty (NODE_SERIAL_PORT=sim)
- serve_control: local Unix-socket NDJSON bridge so scripts/tui.py attaches to vault-gateway.service"""
import asyncio, copy, json, logging, os, struct, threading, time
from collections import deque
from pathlib import Path

import gateway, hardware, inference, node

MATRIX_CYCLE = ("idle", "motion", "empty", "looking", "checking", "slot_1", "slot_2", "denied", "nomatch", "lockout", "enroll", "offline")
log = logging.getLogger("dev")


# ---- virtual & fake ESP32 nodes ----------------------------------------------
class FakeNode:
    """In-memory ESP32 stub for plumbing tests (NODE_SERIAL_PORT=fake)."""
    fw = "fake"

    def __init__(self):
        self.doors = {d: True for d in node.DOORS}
        self.locks = {d: "locked" for d in node.DOORS}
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
        self.rx_buf, self.tx_seq, self.last_rx_seq = bytearray(), 0, 0
        self.weights, self.tare_g = [0, 0], [0, 0]
        self.doors, self.locks = [True] * 4, [True] * 4
        self.opened, self.ttl_end = [False] * 4, [0.0] * 4
        self.leds, self.faults, self.last_state_at, self._closed = [(0, 0), (0, 0)], 0, 0.0, False
        self._send(node.T_HELLO, struct.pack("<BBBBB", node.PROTO_VERSION, 1, 0, 0, 1))

    def _next_seq(self) -> int:
        self.tx_seq = 1 if self.tx_seq >= 255 else self.tx_seq + 1
        return self.tx_seq

    def _send(self, ftype: int, payload: bytes = b""):
        seq = self._next_seq() if ftype in node.R_TYPES else 0
        try:
            os.write(self.fd, node.encode_frame(ftype, seq, payload))
        except OSError:
            pass

    def set_door(self, idx: int, closed: bool):
        with self._lock:
            if self.doors[idx] == closed:
                return
            self.doors[idx] = closed
            self._send(node.T_DOOR, bytes([idx, int(closed)]))
            if not closed:
                if self.locks[idx]:
                    self._send(node.T_ALERT, bytes([1, idx]))              # forced_door
                else:
                    self.opened[idx] = True
                if not self.doors[idx ^ 1]:
                    self._send(node.T_ALERT, bytes([3, idx]))              # interlock_fault
            elif not self.locks[idx] and self.opened[idx]:
                self.locks[idx], self.opened[idx], self.ttl_end[idx] = True, False, 0.0
                self._send(node.T_RESULT, struct.pack("<BBBB", 0, idx, 1, 0))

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
            except (BlockingIOError, OSError):
                pass
            for i in range(4):
                if not self.locks[i] and not self.opened[i] and self.ttl_end[i] and now >= self.ttl_end[i]:
                    self.locks[i], self.ttl_end[i] = True, 0.0
                    self._send(node.T_RESULT, struct.pack("<BBBB", 0, i, 1, 0))
            if now - self.last_state_at >= 0.1:
                self.last_state_at = now
                closed_bits = sum((1 << i) for i, c in enumerate(self.doors) if c)
                locked_bits = sum((1 << i) for i, l in enumerate(self.locks) if l)
                self._send(node.T_STATE, struct.pack("<hhBBB", self.net_weight(0), self.net_weight(1), closed_bits, locked_bits, self.faults))

    def _on_frame(self, raw: bytes, now: float):
        try:
            ftype, seq, payload = node.decode_frame(raw)
        except ValueError:
            return
        if ftype == node.T_LINK_ACK:
            return
        if ftype in node.R_TYPES:
            self._send(node.T_LINK_ACK, bytes([seq]))
            if ftype != node.T_SYNC and seq == self.last_rx_seq:
                return
            self.last_rx_seq = seq
        if ftype == node.T_SYNC:
            self._send(node.T_HELLO, struct.pack("<BBBBB", node.PROTO_VERSION, 1, 0, 0, 1))
        elif ftype == node.T_CMD:
            op, idx, ttl = struct.unpack("<BBB", payload)
            if idx >= 4 or op not in (0, 1):
                return self._send(node.T_RESULT, struct.pack("<BBBB", seq, idx, 1, 4))
            if op == 0:
                self.locks[idx], self.opened[idx], self.ttl_end[idx] = True, False, 0.0
                return self._send(node.T_RESULT, struct.pack("<BBBB", seq, idx, 1, 0))
            base, other = (idx // 2) * 2, idx ^ 1
            if not (self.doors[base] and self.doors[base + 1] and self.locks[other]):
                return self._send(node.T_RESULT, struct.pack("<BBBB", seq, idx, int(self.locks[idx]), 1))
            self.locks[idx], self.opened[idx], self.ttl_end[idx] = False, False, now + (ttl or 60)
            self._send(node.T_RESULT, struct.pack("<BBBB", seq, idx, 0, 0))
        elif ftype == node.T_LED and payload[0] < 2:
            self.leds[payload[0]] = (payload[1], payload[2])
        elif ftype == node.T_TARE and payload[0] < 2:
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


def open_virtual_esp32(*, start_threads: bool = False) -> tuple[VirtualEsp32, node.SerialLink]:
    """Create a VirtualEsp32 and a SerialLink connected over an OS pseudo-terminal (pty) pair."""
    import pty, serial
    master_fd, slave_fd = pty.openpty()
    port = serial.Serial(os.ttyname(slave_fd), node.NODE_BAUD, timeout=0.02)
    sim = VirtualEsp32(master_fd, slave_fd)
    link = node.SerialLink(port, start_thread=start_threads)
    link.sim = sim
    if start_threads:
        threading.Thread(target=sim.loop, daemon=True, name="virtual-esp32").start()
    return sim, link


# ---- local Unix-socket control server for scripts/tui.py ---------------------
def snapshot(gw: gateway.Gateway) -> dict:
    link = gw.node.link if gw.node else None
    sim = getattr(link, "sim", None) if link else None
    snap = gw.node.prev if gw.node else None
    return {
        "mqtt_connected": gw.client is not None,
        "mqtt_host": gateway.MQTT_HOST,
        "pir_pin": hardware.PIR_PIN,
        "present": gw.present,
        "lux": round(gw.lux, 1) if gw.lux is not None else None,
        "lux_dark": gw.lux_dark,
        "fill_led_pin": hardware.LIGHT_LED_PIN,
        "fill_on": gw.fill_on,
        "tilt_deg": snap.get("tilt_deg") if snap else None,
        "shake": bool(snap.get("shake")) if snap else False,
        "tilt_alert_deg": node.TILT_ALERT_DEG,
        "waiting": sorted(gw.waiting),
        "enrolled": sorted(gw.known.keys()),
        "camera": hardware.CAMERA,
        "last_ai": gw.last_ai,
        "uart_dev": getattr(getattr(link, "port", None), "name", "none") if link else "none",
        "fw": getattr(link, "fw", "?") if link else "?",
        "has_sim": sim is not None,
        "raw_weights": list(sim.weights) if sim else None,
        "tare_g": list(sim.tare_g) if sim else None,
        "node": snap,
        "matrix_icon": gw.matrix.current if gw.matrix else "clear",
        "matrix_rows": list(gw.matrix.rows) if gw.matrix else [0] * 8,
    }


async def serve_control(gw: gateway.Gateway, sock_path: str | Path, ready: asyncio.Event | None = None):
    """Attach a local Unix-socket NDJSON server to `gw` so scripts/tui.py can inspect & drive it."""
    path = Path(sock_path)
    if not str(path):
        return
    loop = asyncio.get_running_loop()
    recent: deque[str] = deque(maxlen=150)
    clients: set[asyncio.StreamWriter] = set()
    matrix_idx = [0]

    def broadcast(obj: dict):
        if not clients:
            return
        raw = (json.dumps(obj) + "\n").encode()
        for w in list(clients):
            try:
                w.write(raw)
            except Exception:
                clients.discard(w)

    def emit(msg: str):
        line = f"[{time.strftime('%H:%M:%S')}] {msg}"
        recent.append(line)
        if clients:
            loop.call_soon_threadsafe(broadcast, {"type": "log", "line": line})

    class _LogBridge(logging.Handler):
        def emit(self, record):
            emit(f"{record.name}: {record.getMessage()}")

    orig_pub, orig_msg = gw.pub, gw.on_message

    async def wrapped_pub(topic: str, payload: dict, retain=False, qos=1):
        if not topic.endswith("/telemetry") and not topic.endswith("/light"):
            emit(f"MQTT TX -> {topic}: {payload}")
        await orig_pub(topic, payload, retain=retain, qos=qos)

    async def wrapped_msg(topic: str, m: dict):
        emit(f"MQTT RX <- {topic}: {m}")
        await orig_msg(topic, m)

    async def control(m: dict) -> dict:
        cmd = m.get("cmd")
        link = gw.node.link if gw.node else None
        sim = getattr(link, "sim", None) if link else None
        if cmd == "reed":
            if not sim:
                emit("Reed toggle requires virtual ESP32 (NODE_SERIAL_PORT=sim)")
                return {"ok": False, "error": "no_sim"}
            idx = int(m["idx"])
            new_closed = not sim.doors[idx]
            sim.set_door(idx, new_closed)
            emit(f"ESP32 Reed [{node.DOORS[idx]}] -> {'CLOSED' if new_closed else 'OPEN'}")
            return {"ok": True, "door": node.DOORS[idx], "closed": new_closed}
        if cmd == "weight":
            if not sim:
                return {"ok": False, "error": "no_sim"}
            slot, delta = int(m["slot"]), int(m["delta"])
            sim.set_weight(slot, max(0, sim.weights[slot] + delta))
            emit(f"Slot {slot+1} raw={sim.weights[slot]}g tare={sim.tare_g[slot]}g -> net={sim.net_weight(slot)}g")
            return {"ok": True, "net": sim.net_weight(slot)}
        if cmd == "tare":
            if not sim:
                return {"ok": False, "error": "no_sim"}
            slot, delta = int(m["slot"]), int(m["delta"])
            sim.set_tare(slot, sim.tare_g[slot] + delta)
            emit(f"Slot {slot+1} tare={sim.tare_g[slot]}g (raw={sim.weights[slot]}g -> net={sim.net_weight(slot)}g)")
            return {"ok": True, "tare": sim.tare_g[slot], "net": sim.net_weight(slot)}
        if cmd == "uart_tare":
            if not link or not hasattr(link, "tare"):
                return {"ok": False, "error": "no_link"}
            async with gw.node.lock:
                r0, r1 = await asyncio.to_thread(link.tare, 0), await asyncio.to_thread(link.tare, 1)
            emit(f"UART TARE -> slot1={r0}, slot2={r1}")
            return {"ok": bool(r0 and r1)}
        if cmd == "lock_toggle":
            if not link:
                return {"ok": False, "error": "no_link"}
            door = node.DOORS[int(m["idx"])]
            cur_lock = (gw.node.prev or {}).get("locks", {}).get(door, "locked")
            async with gw.node.lock:
                res = await asyncio.to_thread(link.unlock, door, 60) if cur_lock == "locked" else await asyncio.to_thread(link.lock, door)
            emit(f"UART CMD ({door}): {res}")
            return {"ok": bool(res.get("ok")), "result": res}
        if cmd == "calib_imu":
            if not gw.node or not gw.node.imu:
                emit("MPU6050 off")
                return {"ok": False, "error": "no_imu"}
            g = await asyncio.to_thread(gw.node.imu.calibrate)
            emit(f"IMU calibrated: {g}")
            return {"ok": True, "baseline": list(g)}
        if cmd == "matrix":
            if not gw.matrix:
                emit("MAX7219 off")
                return {"ok": False, "error": "no_matrix"}
            icon = MATRIX_CYCLE[matrix_idx[0] % len(MATRIX_CYCLE)]
            matrix_idx[0] += 1
            gw.matrix.show(icon, hold_s=5.0)
            emit(f"MAX7219 -> '{icon}'")
            return {"ok": True, "icon": icon}
        if cmd in ("face", "enroll"):
            t0 = time.monotonic()
            want_live = (cmd == "face" and gw.waiting and gw.client and time.monotonic() >= gw.paused_until and not gw.capturing)
            frames = await gw.grab_frames(inference.LIVE_FRAMES if want_live else 1)
            if not frames:
                emit("Camera unavailable or returned empty frame")
                return {"ok": False, "error": "no_frame"}
            if want_live:
                await gw.attempt(frames[0], extra_frames=frames[1:])
                emit(f"AI Face (live MQTT): {gw.last_ai}")
                return {"ok": True, "ai": gw.last_ai}
            emb, live_score, _crop, hint = await asyncio.to_thread(inference.analyze, frames[0])
            dt_ms = int((time.monotonic() - t0) * 1000)
            if emb is None:
                gw.last_ai = {"status": f"rejected ({hint})", "latency_ms": dt_ms}
                emit(f"AI Face: {hint} ({dt_ms} ms)")
                if gw.matrix:
                    gw.matrix.show("cross", hold_s=1.5)
                return {"ok": False, "ai": gw.last_ai}
            if cmd == "enroll":
                uid = int(m.get("uid", 1))
                gw.known.setdefault(uid, []).append(emb)
                gw.known[uid] = gw.known[uid][-5:]
                gw.save()
                gw.last_ai = {"status": f"ENROLLED user {uid} ({len(gw.known[uid])}x)", "live": live_score, "latency_ms": dt_ms}
                emit(f"AI Enrolled user {uid} (samples={len(gw.known[uid])}, live={live_score}, {dt_ms} ms)")
                if gw.matrix:
                    gw.matrix.show("check", hold_s=2.0)
                return {"ok": True, "ai": gw.last_ai}
            waiting = gw.waiting or set(gw.known.keys()) or {1}
            best, score, match, _ = inference.decide(emb, waiting, gw.known, inference.MATCH_THRESHOLD)
            band = inference.liveness_band(live_score)
            gw.last_ai = {
                "status": "MATCH" if (match and band == "pass") else ("SPOOF/UNCERTAIN" if match else "NO MATCH"),
                "best_user_id": best, "score": score, "live": live_score, "band": band, "latency_ms": dt_ms,
            }
            emit(f"AI Face (local): best=u{best} cos={score:.3f} match={match} live={live_score} ({band}) [{dt_ms} ms]")
            if gw.matrix:
                gw.matrix.show("slot_1" if (match and band == "pass") else "cross", hold_s=2.0)
            return {"ok": True, "ai": gw.last_ai}
        return {"ok": False, "error": f"unknown cmd {cmd!r}"}

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        clients.add(writer)
        try:
            for line in list(recent):
                writer.write((json.dumps({"type": "log", "line": line}) + "\n").encode())
            writer.write((json.dumps({"type": "state", "data": snapshot(gw)}) + "\n").encode())
            await writer.drain()
            while raw := await reader.readline():
                try:
                    res = await asyncio.wait_for(control(json.loads(raw)), timeout=10.0)
                    writer.write((json.dumps({"type": "reply", "data": res}) + "\n").encode())
                except Exception as err:
                    emit(f"[err] control command failed: {type(err).__name__}: {err}")
                writer.write((json.dumps({"type": "state", "data": snapshot(gw)}) + "\n").encode())
                await writer.drain()
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            clients.discard(writer)
            writer.close()

    handler = _LogBridge()
    logging.getLogger().addHandler(handler)
    gw.pub, gw.on_message = wrapped_pub, wrapped_msg
    path.unlink(missing_ok=True)
    server = await asyncio.start_unix_server(handle, path=str(path))
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    if ready:
        ready.set()
    log.info("control socket listening on %s", path)
    try:
        async with server:
            while True:
                await asyncio.sleep(0.25)
                if clients:
                    broadcast({"type": "state", "data": snapshot(gw)})
    finally:
        logging.getLogger().removeHandler(handler)
        gw.pub, gw.on_message = orig_pub, orig_msg
        path.unlink(missing_ok=True)
