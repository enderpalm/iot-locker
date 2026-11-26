"""Dev/simulation helpers kept out of production gateway.py and node.py:
- FakeNode: in-memory ESP32 stub (NODE_SERIAL_PORT=fake)
- VirtualEsp32 / open_virtual_esp32: real COBS+CRC-16 UART simulator over an OS pty (NODE_SERIAL_PORT=sim)
- serve_control: local Unix-socket NDJSON bridge so scripts/tui.py attaches to vault-gateway.service
- serve_cam_debug (python dev.py): live MJPEG camera debug stream (YuNet + SFace + MiniFAS overlay)"""
import asyncio, copy, json, logging, os, struct, threading, time
from collections import deque
from pathlib import Path

if __name__ == "__main__":
    # Load Gateway/.env before importing hardware/inference so CAMERA_ROTATE, LIVE_PASS, etc. apply.
    _env = Path(__file__).resolve().parent / ".env"
    if _env.exists():
        for _raw in _env.read_text().splitlines():
            if (_line := _raw.strip()) and not _line.startswith("#") and "=" in _line:
                _k, _v = _line.split("=", 1)
                os.environ.setdefault(_k.strip(), _v.strip().strip("\"'"))

import gateway, hardware, inference, node

MATRIX_CYCLE = ("idle", "motion", "empty", "looking", "checking", "slot_1", "locked_1", "slot_2", "locked_2", "denied", "nomatch", "lockout", "enroll", "offline")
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

    def servo(self, door: str | int, op: int, angle: int) -> bool:
        return True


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
        self.servo_angles = [[20, 110] for _ in range(4)]   # [unlockedDeg, lockedDeg]
        self.servo_preview = [90] * 4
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
        elif ftype == node.T_SERVO:
            idx, op, deg = struct.unpack("<BBB", payload)
            if idx < 4 and op <= 2 and deg <= 180:
                self.servo_preview[idx] = deg
                if op in (1, 2):
                    self.servo_angles[idx][op - 1] = deg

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
        "tof_addr": hardware.TOF_I2C_ADDR,
        "dist_mm": gw.dist_mm,
        "tof_present_mm": hardware.TOF_PRESENT_MM,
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
        "servo_cal": getattr(gw, "servo_cal", None),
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
    if not hasattr(gw, "servo_cal"):
        gw.servo_cal = {d: {"angle": 90, "unlocked": None, "locked": None} for d in node.DOORS}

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
            if res.get("ok") and gw.matrix:
                s = 1 if door.startswith("c1_") else 2
                gw.matrix.show(f"slot_{s}" if res["state"] == "unlocked" else f"locked_{s}", hold_s=5.0 if res["state"] == "unlocked" else 3.5)
            emit(f"UART CMD ({door}): {res}")
            return {"ok": bool(res.get("ok")), "result": res}
        if cmd == "servo":
            if not link or not hasattr(link, "servo"):
                return {"ok": False, "error": "no_link"}
            door = str(m.get("door", "c1_in"))
            if door not in node.DOORS:
                return {"ok": False, "error": "bad_door"}
            op = int(m.get("op", 0))
            st = gw.servo_cal[door]
            angle = max(0, min(180, int(m["angle"]) if "angle" in m else st["angle"] + int(m.get("delta", 0))))
            async with gw.node.lock:
                ok = await asyncio.to_thread(link.servo, door, op, angle)
            if ok:
                st["angle"] = angle
                if op == 1:
                    st["unlocked"] = angle
                elif op == 2:
                    st["locked"] = angle
            tag = {0: "preview", 1: "SAVED UNLOCK", 2: "SAVED LOCK"}.get(op, str(op))
            emit(f"UART SERVO ({door}): {tag}={angle}° -> {'OK' if ok else 'FAIL'}")
            return {"ok": ok, "door": door, "op": op, "angle": angle}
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
    cam_srv, cam_task = None, None
    if cam_port := int(os.environ.get("DEV_CAM_PORT") or 0):
        hub = StreamHub()
        cam_srv = make_cam_server(hub, "0.0.0.0", cam_port)
        threading.Thread(target=cam_srv.serve_forever, daemon=True, name="dev-cam-http").start()
        log.info("dev camera debug stream sharing gateway camera at http://0.0.0.0:%d/", cam_port)

        async def _tap_cam():
            import base64, cv2, numpy as np
            t_prev, fps = time.monotonic(), 0.0
            try:
                while True:
                    active = hub.viewers > 0 or (time.monotonic() - hub.last_req <= 5.0)
                    gw.cam_keep_open = active
                    if not active or gw.cam is None:
                        await asyncio.sleep(0.1)
                        continue
                    b64 = await gw.grab_frame()
                    if b64:
                        bgr = cv2.imdecode(np.frombuffer(base64.b64decode(b64), dtype=np.uint8), cv2.IMREAD_COLOR)
                        if bgr is not None:
                            now = time.monotonic()
                            fps = 0.7 * fps + 0.3 * (1.0 / max(1e-3, now - t_prev))
                            t_prev = now
                            lens_d, dist_mm = hardware.LAST_LENS_DIOPTERS, gw.dist_mm
                            annotated, dets = await asyncio.to_thread(
                                annotate_bgr, bgr, gw.known, fps=fps, rot=hardware.CAMERA_ROTATE,
                                lens_d=lens_d, dist_mm=dist_mm,
                            )
                            ok, buf = cv2.imencode(".jpg", annotated, [int(cv2.IMWRITE_JPEG_QUALITY), 75])
                            if ok:
                                hub.publish(buf.tobytes(), {
                                    "fps": round(fps, 1), "enrolled": sorted(gw.known),
                                    "lens_diopters": lens_d,
                                    "focus_cm": round(100.0 / lens_d, 1) if lens_d and lens_d > 0.05 else None,
                                    "dist_mm": dist_mm,
                                    "faces": dets,
                                })
                    await asyncio.sleep(0.02)
            finally:
                gw.cam_keep_open = False

        cam_task = asyncio.create_task(_tap_cam())
    try:
        async with server:
            while True:
                await asyncio.sleep(0.25)
                if clients:
                    broadcast({"type": "state", "data": snapshot(gw)})
    finally:
        if cam_task:
            cam_task.cancel()
        if cam_srv:
            cam_srv.shutdown()
            cam_srv.server_close()
        logging.getLogger().removeHandler(handler)
        gw.pub, gw.on_message = orig_pub, orig_msg
        path.unlink(missing_ok=True)


# ---- live MJPEG camera debug stream (dev-only; stdlib HTTP, zero Flask dep) --
_CAM_HTML = b"""<!doctype html><meta charset=utf-8><title>Vault Cam Debug</title>
<style>body{margin:0;background:#111;color:#eee;font:14px monospace;display:flex;flex-direction:column;align-items:center}
header{padding:8px 12px;width:100%;box-sizing:border-box;background:#1b1b1b;display:flex;justify-content:space-between}
img{max-width:100vw;max-height:calc(100vh - 40px);object-fit:contain}a{color:#7dd3fc}</style>
<header><b>Vault Pi Camera Debug (YuNet + SFace + MiniFAS)</b>
<span><a href=/frame.jpg>snapshot</a> &middot; <a href=/status.json>status.json</a></span></header>
<img src=/stream alt="live stream">"""


def _draw_label(img, text: str, x: int, y: int, bg: tuple[int, int, int]):
    import cv2
    font, scale, thick = cv2.FONT_HERSHEY_SIMPLEX, 0.55, 1
    (tw, th), base = cv2.getTextSize(text, font, scale, thick)
    y = max(th + 6, min(img.shape[0] - base - 4, y))
    x = max(2, min(img.shape[1] - tw - 8, x))
    cv2.rectangle(img, (x, y - th - 4), (x + tw + 6, y + base + 2), bg, -1)
    cv2.putText(img, text, (x + 3, y), font, scale, (255, 255, 255), thick, cv2.LINE_AA)


def annotate_bgr(bgr, known: dict[int, list[list[float]]], *,
                 fps: float = 0.0, rot: int = 0, lens_d: float | None = None, dist_mm: int | None = None):
    """Run YuNet + SFace + 2-scale MiniFAS on a BGR frame and draw boxes, landmarks, identity, liveness & distance."""
    import cv2, numpy as np
    out = bgr.copy()
    h, w = out.shape[:2]
    dets: list[dict] = []
    too_close = hardware.focus_too_close(lens_d) or hardware.tof_too_close(dist_mm)
    if inference.load_models():
        inference._M.detector.setInputSize((w, h))
        _, faces = inference._M.detector.detect(bgr)
        for face in (sorted(faces, key=lambda f: f[2] * f[3], reverse=True) if faces is not None else []):
            x, y, fw, fh = (int(v) for v in face[:4])
            roi = bgr[max(0, y):min(h, y + fh), max(0, x):min(w, x + fw)]
            if roi.size == 0:
                continue
            gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
            luma, sharp = round(float(gray.mean()), 1), round(float(cv2.Laplacian(gray, cv2.CV_64F).var()), 1)
            hint = ("move back" if too_close else
                    "move closer" if (fw < 80 or fh < 80) else
                    "too dark" if luma < inference.BRIGHT_MIN else
                    "hold still" if sharp < inference.SHARP_MIN else None)

            feat = inference._M.recognizer.feature(inference._M.recognizer.alignCrop(bgr, face)).flatten()
            norm = float(np.linalg.norm(feat))
            emb = (feat / norm if norm > 0 else feat).tolist()
            uid, cos, match, _ = inference.decide(emb, set(known), known, inference.MATCH_THRESHOLD)

            live, parts = inference.score_local_liveness(bgr, x, y, fw, fh)
            band = inference.liveness_band(live) if live is not None else "unavailable"

            sz = max(1, int(max(fw, fh) * 1.5))
            x0, y0 = int(x + fw / 2.0 - sz / 2.0), int(y + fh / 2.0 - sz / 2.0)
            color = ((0, 180, 0) if (match and band == "pass" and not hint) else
                     (0, 165, 255) if (hint or band == "uncertain") else (0, 0, 220))
            cv2.rectangle(out, (max(0, x0), max(0, y0)), (min(w - 1, x0 + sz), min(h - 1, y0 + sz)), (200, 200, 0), 1)
            cv2.rectangle(out, (x, y), (x + fw, y + fh), color, 2)
            for i in range(5):
                cv2.circle(out, (int(face[4 + 2 * i]), int(face[5 + 2 * i])), 2, (255, 255, 0), -1)

            who = f"UID {uid}" if match else (f"NO MATCH (near {uid})" if uid is not None else "NO ENROLLED")
            sub_s = " ".join(f"{k[0]}={v:.2f}" for k, v in parts.items())
            live_s = f"{live:.3f} [{sub_s}] ({band})" if live is not None else "off"
            _draw_label(out, f"{who} cos={cos:.3f} | live={live_s}", x, y - 8, color)
            _draw_label(out, f"box={fw}x{fh} luma={luma:.0f} sharp={sharp:.0f}" + (f" [{hint}]" if hint else ""), x, y + fh + 18, (40, 40, 40))
            dets.append({"uid": uid, "match": match, "cos": cos, "live": live, "scores": parts, "band": band,
                         "hint": hint, "luma": luma, "sharp": sharp, "box": [x, y, fw, fh]})

    focus_s = f"  focus={lens_d:.2f}D ({100.0/lens_d:.0f}cm)" if (lens_d and lens_d > 0.05) else ""
    if dist_mm is not None:
        focus_s += f"  tof={dist_mm}mm"
    if too_close:
        focus_s += " [TOO CLOSE]"
    hud = (f"FPS:{fps:4.1f}  {w}x{h} rot={rot}  enrolled={sorted(known)}{focus_s}  "
           f"live>={inference.LIVE_PASS} maxD={hardware.MAX_LENS_DIOPTERS:g}")
    cv2.rectangle(out, (0, 0), (w, 26), (120, 20, 20) if too_close else (20, 20, 20), -1)
    cv2.putText(out, hud, (8, 18), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (230, 230, 230), 1, cv2.LINE_AA)
    return out, dets


class StreamHub:
    """Single-producer thread-safe MJPEG frame + JSON status buffer."""

    def __init__(self):
        self.cv = threading.Condition()
        self.jpeg, self.seq, self.status = b"", 0, {"fps": 0.0, "enrolled": [], "faces": []}
        self.viewers, self.last_req = 0, 0.0

    def publish(self, jpeg: bytes, status: dict):
        with self.cv:
            self.jpeg, self.status, self.seq = jpeg, status, self.seq + 1
            self.cv.notify_all()


def make_cam_server(hub: StreamHub, host: str = "0.0.0.0", port: int = 8080):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def do_GET(self):
            hub.last_req = time.monotonic()
            if self.path in ("/", "/index.html"):
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(_CAM_HTML)
            elif self.path == "/status.json":
                body = json.dumps(hub.status).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
            elif self.path == "/frame.jpg":
                with hub.cv:
                    jpg = hub.jpeg
                self.send_response(200 if jpg else 503)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                if jpg:
                    self.wfile.write(jpg)
            elif self.path == "/stream":
                self.send_response(200)
                self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                last = -1
                with hub.cv:
                    hub.viewers += 1
                try:
                    while True:
                        with hub.cv:
                            hub.cv.wait_for(lambda: hub.seq != last, timeout=2.0)
                            jpg, last = hub.jpeg, hub.seq
                        if not jpg:
                            continue
                        self.wfile.write(
                            f"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: {len(jpg)}\r\n\r\n".encode() + jpg + b"\r\n"
                        )
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                finally:
                    with hub.cv:
                        hub.viewers = max(0, hub.viewers - 1)
            else:
                self.send_error(404)

    ThreadingHTTPServer.allow_reuse_address = True
    return ThreadingHTTPServer((host, port), Handler)


def serve_cam_debug(host: str = "0.0.0.0", port: int = 8080, width: int = 1280, height: int = 720, quality: int = 80):
    """Run live Pi Camera debug MJPEG server (stop vault-gateway if a waiting parcel is actively holding the camera)."""
    import cv2
    from picamera2 import Picamera2
    rot_codes = {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_COUNTERCLOCKWISE}
    try:
        cam = Picamera2()
        # Picamera2's RGB888 yields BGR byte order in memory (matches OpenCV directly).
        cam.configure(cam.create_preview_configuration(main={"size": (width, height), "format": "RGB888"}))
        cam.start()
        time.sleep(0.3)
        try:
            cam.set_controls({"AfMode": 2, "AfSpeed": 1})
        except Exception:
            pass
    except Exception as err:
        log.error("Camera unavailable (%s) — stop vault-gateway if busy: sudo systemctl stop vault-gateway", err)
        raise SystemExit(1)

    hub, stop = StreamHub(), threading.Event()

    def capture_loop():
        rot = hardware.CAMERA_ROTATE
        known, known_mtime, t_prev, fps = inference.load_known(), 0.0, time.monotonic(), 0.0
        try:
            while not stop.is_set():
                try:
                    mt = inference.EMBEDDINGS_FILE.stat().st_mtime
                    if mt != known_mtime:
                        known, known_mtime = inference.load_known(), mt
                except OSError:
                    pass
                bgr = cam.capture_array()
                if code := rot_codes.get(rot):
                    bgr = cv2.rotate(bgr, code)
                now = time.monotonic()
                fps = 0.8 * fps + 0.2 * (1.0 / max(1e-3, now - t_prev))
                t_prev = now
                annotated, dets = annotate_bgr(bgr, known, fps=fps, rot=rot)
                ok, buf = cv2.imencode(".jpg", annotated, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
                if ok:
                    hub.publish(buf.tobytes(), {"fps": round(fps, 1), "enrolled": sorted(known), "faces": dets})
        finally:
            for fn in (cam.stop, cam.close):
                try:
                    fn()
                except Exception:
                    pass

    t = threading.Thread(target=capture_loop, daemon=True, name="cam-debug")
    t.start()
    srv = make_cam_server(hub, host, port)
    log.info("Debug camera stream at http://%s:%d/  (Ctrl+C to stop)", host, port)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        srv.server_close()
        t.join(timeout=2.0)


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="Dev-only MJPEG debug stream for Vault Pi camera")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--width", type=int, default=1280)
    ap.add_argument("--height", type=int, default=720)
    ap.add_argument("--quality", type=int, default=80)
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s:%(name)s:%(message)s")
    serve_cam_debug(args.host, args.port, args.width, args.height, args.quality)
