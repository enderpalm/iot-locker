"""End-to-end SSH TUI for Raspberry Pi Gateway + Virtual ESP32 over real UART (pty) + Live Cloud MQTT.
Run on the Pi (stop the background service first so both don't share client ID `gateway`):
  sudo systemctl stop vault-gateway
  uv run --env-file .env python scripts/tui.py"""
import asyncio, curses, os, sys, threading, time
from collections import deque
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import gateway, hardware, node

MATRIX_CYCLE = ("face", "slot_1", "slot_2", "check", "cross", "clear")


class Bench:
    def __init__(self):
        self.logs: deque[str] = deque(maxlen=40)
        self.gw = gateway.Gateway()
        self.pir = self.light = self.imu = self.matrix = self.cam = self.link = None
        self.sim: node.VirtualEsp32 | None = None
        self.lux: float | None = None
        self.pir_raw = self.present = self.shake = self.auto_face = self.mqtt_up = False
        self.last_seen, self.tilt_deg = -1e9, None
        self.pir_active_hist: deque[tuple[float, float]] = deque()
        self.dark_alerted, self.last_dark_alert, self._prev_poll = False, -1e9, time.monotonic()
        self.node_snap: dict | None = None
        self.node_err: str | None = None
        self.matrix_idx, self.enroll_uid = 0, 1
        self.last_ai: dict = {"status": "idle", "latency_ms": 0}
        self._loop: asyncio.AbstractEventLoop | None = None

    def log(self, msg: str):
        self.logs.appendleft(f"[{time.strftime('%H:%M:%S')}] {msg}")

    def init_virtual_esp32(self):
        """Spawn VirtualEsp32 connected to SerialLink over a real OS pty pair (COBS + CRC16 UART frames)."""
        self.sim, self.link = node.open_virtual_esp32(start_threads=False)
        for _ in range(15):
            self.sim.tick()
            self.link.step()
            time.sleep(0.005)
        self.gw.node = node.Node(self.link, imu=self.imu)

    def init_hardware(self, *, start_mqtt: bool = True):
        if not hardware.PIR_PIN and os.path.exists("/sys/class/gpio"):
            hardware.PIR_PIN = os.environ.get("PIR_PIN", "5")
        if not hardware.LIGHT_I2C_ADDR and os.path.exists("/dev/i2c-1"):
            hardware.LIGHT_I2C_ADDR = os.environ.get("LIGHT_I2C_ADDR", "0x23")
        if not node.IMU_I2C_ADDR and os.path.exists("/dev/i2c-1"):
            node.IMU_I2C_ADDR = os.environ.get("IMU_I2C_ADDR", "0x68")
        if not hardware.MATRIX_SPI and os.path.exists("/dev/spidev0.0"):
            hardware.MATRIX_SPI = os.environ.get("MATRIX_SPI", "0:0")
        if not hardware.CAMERA and os.path.exists("/dev/video0"):
            hardware.CAMERA = os.environ.get("CAMERA", "picamera2")

        for name, fn, attr in (
            (f"PIR (GPIO {hardware.PIR_PIN or 'off'})", hardware.open_pir, "pir"),
            (f"BH1750 ({hardware.LIGHT_I2C_ADDR or 'off'})", hardware.open_light, "light"),
            (f"MPU6050 ({node.IMU_I2C_ADDR or 'off'})", node.open_imu, "imu"),
            (f"MAX7219 ({hardware.MATRIX_SPI or 'off'})", hardware.open_matrix, "matrix"),
        ):
            try:
                val = fn()
                setattr(self, attr, val)
                self.log(f"{name}: {'READY' if val is not None else 'off'}")
            except Exception as err:
                self.log(f"{name}: ERROR ({err})")

        cfg = node.NODE_SERIAL_PORT or node.NODE_I2C_ADDR
        if not cfg or cfg in ("fake", "sim", "pty"):
            self.init_virtual_esp32()
            self.log(f"ESP32 (Virtual UART over pty {self.link.port.name}): READY (fw={self.link.fw})")
        else:
            try:
                self.link = node.open_node()
                self.gw.node = node.Node(self.link, imu=self.imu)
                self.log(f"ESP32 ({cfg}): READY")
            except Exception as err:
                self.log(f"ESP32 ({cfg}): ERROR ({err})")

        self.gw.matrix = self.matrix
        if self.matrix:
            self.matrix.show("face", hold_s=5.0)
        models_ok = gateway.load_face_models()
        self.log(f"ONNX Face Models ({gateway.MODELS_DIR}): {'LOADED' if models_ok else 'missing'}")

        if start_mqtt and gateway.MQTT_HOST and gateway.MQTT_HOST != "broker.example.com":
            threading.Thread(target=self._mqtt_thread, daemon=True, name="tui-mqtt").start()

    def _mqtt_thread(self):
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        orig_pub = self.gw.pub
        orig_on_msg = self.gw.on_message

        async def wrapped_pub(topic: str, payload: dict, retain=False, qos=1):
            self.mqtt_up = True
            if not topic.endswith("/telemetry") and not topic.endswith("/light"):
                self.log(f"MQTT TX -> {topic}: {payload}")
            await orig_pub(topic, payload, retain=retain, qos=qos)

        async def wrapped_on_msg(topic: str, m: dict):
            self.log(f"MQTT RX <- {topic}: {m}")
            await orig_on_msg(topic, m)

        self.gw.pub = wrapped_pub
        self.gw.on_message = wrapped_on_msg

        async def runner():
            await asyncio.gather(self.gw.run(), self._node_bg_loop())

        self._loop.run_until_complete(runner())

    async def _node_bg_loop(self):
        last_light = 0.0
        while True:
            now = time.monotonic()
            await self.step_async(now)
            if self.gw.client and self.lux is not None and now - last_light >= hardware.LIGHT_EVERY_S:
                last_light = now
                try:
                    await self.gw.pub("locker/gateway/light", {"lux": self.lux}, qos=0)
                except Exception:
                    pass
            await asyncio.sleep(node.NODE_POLL_S)

    async def check_pir_alert_async(self, *, pir_active: bool, now: float, dt: float):
        if pir_active:
            self.pir_active_hist.append((now, min(dt, 1.0)))
        while self.pir_active_hist and self.pir_active_hist[0][0] <= now - hardware.MOTION_WINDOW_S:
            self.pir_active_hist.popleft()
        if not self.present and not pir_active:
            self.dark_alerted = False
        if self.gw.client and hardware.motion_alert_due(self.pir_active_hist, now, self.lux, self.dark_alerted, self.last_dark_alert):
            self.dark_alerted, self.last_dark_alert = True, now
            await self.gw.pub("locker/alert/after_hours_motion", {
                "type": "after_hours_motion", "door": None,
                "detail": f"motion for {hardware.MOTION_CONFIRM_S:g} s in the dark ({self.lux:.0f} lux)"})

    async def step_async(self, now: float | None = None):
        now = time.monotonic() if now is None else now
        if self.sim:
            self.sim.tick(now)
        if self.gw.node:
            await self.gw.node.tick(self.gw, now)
            self.node_snap = self.gw.node.prev
            if self.node_snap and "tilt_deg" in self.node_snap:
                self.tilt_deg = self.node_snap["tilt_deg"]
                self.shake = bool(self.node_snap.get("shake"))

    def poll_sensors(self):
        now = time.monotonic()
        dt, self._prev_poll = min(now - self._prev_poll, 1.0), now
        if self.sim:
            self.sim.tick(now)
        if self.pir is not None:
            try:
                self.pir_raw = bool(self.pir.is_active)
                if self.pir_raw:
                    self.last_seen = now
                was_present = self.present
                self.present = (now - self.last_seen) < hardware.PIR_HOLD_S
                self.gw.present = self.present
                if self._loop and self.gw.client:
                    if self.present != was_present:
                        asyncio.run_coroutine_threadsafe(
                            self.gw.pub("locker/gateway/presence", {"present": self.present}, qos=0), self._loop
                        )
                    asyncio.run_coroutine_threadsafe(
                        self.check_pir_alert_async(pir_active=self.pir_raw, now=now, dt=dt), self._loop
                    )
            except Exception as err:
                self.log(f"PIR error: {err}")
                self.pir = None
        if self.light is not None:
            try:
                self.lux = round(self.light(), 1)
                self.gw.lux = self.lux
            except Exception as err:
                self.log(f"BH1750 error: {err}")
        if self.imu is not None and self._loop is None:
            if (res := self.imu.sample(now)) is not None:
                self.tilt_deg, self.shake = res
        if self.link is not None and self._loop is None:
            try:
                self.node_snap = self.link.read(now)
                self.node_err = None
                while getattr(self.link, "events", None):
                    kind, p = self.link.events.popleft()
                    self.log(f"UART RX [{kind}]: {p}")
            except Exception as err:
                self.node_err = str(err)

    def toggle_reed(self, idx: int):
        """Toggle virtual ESP32 reed switch (open/close door `idx`) over UART."""
        if not self.sim:
            return self.log("Reed switch simulation requires virtual ESP32 (NODE_SERIAL_PORT=sim/fake)")
        new_closed = not self.sim.doors[idx]
        self.sim.set_door(idx, new_closed)
        self.sim.tick()
        if self.link:
            self.link.step()
        self.log(f"ESP32 Reed [{node.DOORS[idx]}] -> {'CLOSED' if new_closed else 'OPEN'}")

    def adjust_weight(self, slot: int, delta_g: int):
        """Change virtual ESP32 raw load cell reading for `slot` (0 or 1) by `delta_g` grams."""
        if not self.sim:
            return self.log("Load cell simulation requires virtual ESP32")
        self.sim.set_weight(slot, max(0, self.sim.weights[slot] + delta_g))
        self.sim.tick()
        if self.link:
            self.link.step()
        self.log(f"ESP32 Load Cell [Slot {slot + 1}] raw={self.sim.weights[slot]}g tare={self.sim.tare_g[slot]}g -> net={self.sim.net_weight(slot)}g")

    def adjust_tare(self, slot: int, delta_g: int):
        """Change virtual ESP32 tare offset for `slot` (0 or 1) by `delta_g` grams."""
        if not self.sim:
            return self.log("Tare simulation requires virtual ESP32")
        self.sim.set_tare(slot, self.sim.tare_g[slot] + delta_g)
        self.sim.tick()
        if self.link:
            self.link.step()
        self.log(f"ESP32 Tare [Slot {slot + 1}] tare={self.sim.tare_g[slot]}g (raw={self.sim.weights[slot]}g -> net={self.sim.net_weight(slot)}g)")

    def toggle_door_lock(self, idx: int):
        """Send UART CMD unlock/lock from Pi to ESP32 for door `idx`."""
        if not self.link:
            return self.log("No ESP32 link configured")
        door = node.DOORS[idx]
        cur_lock = (self.node_snap or {}).get("locks", {}).get(door, "locked")
        res = self.link.unlock(door, 60) if cur_lock == "locked" else self.link.lock(door)
        self.log(f"Pi -> ESP32 UART CMD ({door}): {res}")

    def ensure_cam(self) -> bool:
        if self.cam is not None:
            return True
        if not hardware.CAMERA:
            if gateway.FAKE_EMBED:
                self.cam = (lambda: "fake_frame", lambda: None)
                return True
            self.log("CAMERA is empty (set CAMERA=picamera2 or press 'm' for FAKE_EMBED)")
            return False
        try:
            self.cam = hardware.open_camera()
            self.log(f"Camera ({hardware.CAMERA}) opened")
            return True
        except Exception as err:
            self.log(f"Camera open failed: {err}")
            return False

    def run_face_once(self, enroll: bool = False):
        if not self.ensure_cam():
            return
        t0 = time.monotonic()
        try:
            frame = self.cam[0]()
            if not frame:
                return self.log("Camera returned empty frame")
            if not enroll and self._loop and self.gw.client and self.gw.waiting:
                asyncio.run_coroutine_threadsafe(self.gw.attempt(frame), self._loop)
            emb, live_score, _crop, hint = gateway._analyze_frame(frame)
            dt_ms = int((time.monotonic() - t0) * 1000)
            if emb is None:
                self.last_ai = {"status": f"rejected ({hint})", "hint": hint, "latency_ms": dt_ms}
                self.log(f"Face check: {hint} ({dt_ms} ms)")
                if self.matrix:
                    self.matrix.show("cross", hold_s=1.5)
                return
            if enroll:
                uid = self.enroll_uid
                known = gateway.load_known()
                known.setdefault(uid, []).append(emb)
                known[uid] = known[uid][-5:]
                gateway.save_known(known)
                self.gw.known = known
                self.last_ai = {"status": f"ENROLLED user {uid} ({len(known[uid])} samples)", "live": live_score, "latency_ms": dt_ms}
                self.log(f"Enrolled user {uid} (samples={len(known[uid])}, live={live_score}, {dt_ms} ms)")
                if self.matrix:
                    self.matrix.show("check", hold_s=2.0)
                return
            known = gateway.load_known()
            waiting = self.gw.waiting or set(known.keys()) or {1}
            best, score, match, compared = gateway.decide(emb, waiting, known, gateway.MATCH_THRESHOLD)
            band = gateway.liveness_band(live_score)
            self.last_ai = {
                "status": "MATCH" if (match and band == "pass") else ("SPOOF/UNCERTAIN" if match else "NO MATCH"),
                "best_uid": best, "score": score, "match": match, "compared": compared,
                "live": live_score, "band": band, "latency_ms": dt_ms,
            }
            self.log(f"Face: best=user {best} cosine={score:.3f} match={match} live={live_score} ({band}) [{dt_ms} ms]")
            if self.matrix:
                self.matrix.show("slot_1" if (match and band == "pass") else "cross", hold_s=2.0)
        except Exception as err:
            self.log(f"AI error: {err}")

    def cycle_matrix(self):
        if not self.matrix:
            self.matrix = hardware.MatrixDisplay(lambda _b: None)
        icon = MATRIX_CYCLE[self.matrix_idx % len(MATRIX_CYCLE)]
        self.matrix_idx += 1
        self.matrix.show(icon, hold_s=5.0)
        self.log(f"MAX7219 matrix -> icon '{icon}'")

    def close(self):
        if self.cam:
            self.cam[1]()
        if self.sim:
            self.sim.close()


def draw(stdscr, b: Bench):
    curses.curs_set(0); stdscr.nodelay(True); stdscr.timeout(150)
    curses.start_color(); curses.use_default_colors()
    for i, c in ((1, curses.COLOR_GREEN), (2, curses.COLOR_YELLOW), (3, curses.COLOR_RED), (4, curses.COLOR_CYAN)):
        curses.init_pair(i, c, -1)

    b.init_hardware(start_mqtt=True)
    last_poll = 0.0

    while True:
        now = time.monotonic()
        if now - last_poll >= 0.2:
            b.poll_sensors()
            last_poll = now
            if b.auto_face:
                b.run_face_once(enroll=False)

        ch = stdscr.getch()
        if ch in (ord("q"), ord("Q")):
            b.close()
            break
        elif ch in (ord("1"), ord("2"), ord("3"), ord("4")):
            b.toggle_reed(ch - ord("1"))
        elif ch in (ord("!"), ord("@"), ord("#"), ord("$")):
            b.toggle_door_lock({"!": 0, "@": 1, "#": 2, "$": 3}[chr(ch)])
        elif ch == ord("w"): b.adjust_weight(0, 250)
        elif ch == ord("s"): b.adjust_weight(0, -250)
        elif ch == ord("e"): b.adjust_tare(0, 50)
        elif ch == ord("d"): b.adjust_tare(0, -50)
        elif ch == ord("o"): b.adjust_weight(1, 250)
        elif ch == ord("k"): b.adjust_weight(1, -250)
        elif ch == ord("i"): b.adjust_tare(1, 50)
        elif ch == ord("j"): b.adjust_tare(1, -50)
        elif ch == ord("t"):
            if b.link and hasattr(b.link, "tare"):
                b.log(f"Tare over UART (zero net weight): slot1={b.link.tare(0)}, slot2={b.link.tare(1)}")
        elif ch == ord("c"):
            b.log(f"Calibrated IMU: {b.imu.calibrate()}" if b.imu else "MPU6050 not active")
        elif ch == ord("l"): b.cycle_matrix()
        elif ch == ord("f"): b.run_face_once(enroll=False)
        elif ch == ord("a"):
            b.auto_face = not b.auto_face
            b.log(f"Auto-face: {'ON' if b.auto_face else 'OFF'}")
        elif ch == ord("n"): b.run_face_once(enroll=True)
        elif ch in (ord("+"), ord("=")): b.enroll_uid += 1; b.log(f"Enroll user_id = {b.enroll_uid}")
        elif ch == ord("-"): b.enroll_uid = max(1, b.enroll_uid - 1); b.log(f"Enroll user_id = {b.enroll_uid}")
        elif ch == ord("x"): gateway.save_known({}); b.gw.known = {}; b.log("Cleared embeddings.json")
        elif ch == ord("m"): gateway.FAKE_EMBED = not gateway.FAKE_EMBED; b.log(f"FAKE_EMBED = {gateway.FAKE_EMBED}")

        stdscr.erase()
        max_y, max_x = stdscr.getmaxyx()

        def put(y, x, s, attr=0):
            if 0 <= y < max_y and 0 <= x < max_x:
                stdscr.addstr(y, x, s[: max(0, max_x - x - 1)], attr)

        mqtt_tag = f"CONNECTED ({gateway.MQTT_HOST})" if b.gw.client else f"OFFLINE ({gateway.MQTT_HOST})"
        put(0, 0, f"=== Anti-Fanum Tax Vault: End-to-End Pi + UART ESP32 + Cloud TUI ===  MQTT: {mqtt_tag}",
            curses.color_pair(1 if b.gw.client else 2) | curses.A_BOLD)
        put(1, 0, "ESP32 Sim: [1-4] Reed c1_out..c2_in  [w/s] Slot1 Raw +-250g  [e/d] Slot1 Tare +-50g  [o/k] Slot2 Raw +-250g  [i/j] Slot2 Tare +-50g")
        put(2, 0, "Actions:   [t] UART Tare=Raw  [!@#$] Unlock 1-4  [f] Face  [a] AutoFace  [n] Enroll [+/-] UID [x] Wipe [c] IMU [l] Matrix [q] Quit")

        put(4, 0, "[ Pi Gateway Sensors & Matrix ]", curses.A_BOLD)
        put(5, 2, f"PIR (GPIO {hardware.PIR_PIN or '-'}):    RAW={'1' if b.pir_raw else '0'}  PRESENT={b.present}",
            curses.color_pair(1 if b.present else 2))
        put(6, 2, f"BH1750 ({hardware.LIGHT_I2C_ADDR or '-'}):  {f'{b.lux:6.1f} lux' if b.lux is not None else 'OFF'}  "
                  f"[{'DARK' if (b.lux or 999) < hardware.LUX_DARK else 'BRIGHT'}]",
            curses.color_pair(2 if (b.lux or 999) < hardware.LUX_DARK else 1))
        put(7, 2, f"MPU6050 ({node.IMU_I2C_ADDR or '-'}): {f'tilt={b.tilt_deg:4.1f} deg  shake={b.shake}' if b.tilt_deg is not None else 'OFF'}",
            curses.color_pair(3 if ((b.tilt_deg or 0) >= node.TILT_ALERT_DEG or b.shake) else 1))
        mat_icon = b.matrix.current if b.matrix else "off"
        put(8, 2, f"MAX7219 ({hardware.MATRIX_SPI or '-'}): icon='{mat_icon}'  | Waiting parcel owners: {sorted(b.gw.waiting)}")

        if max_x >= 74:
            put(4, 58, "[ 8x8 Matrix ]", curses.A_BOLD)
            for r_i, rb in enumerate(hardware.MATRIX_ICONS.get(mat_icon, hardware.MATRIX_ICONS["clear"])):
                put(5 + r_i, 58, "".join("██" if (rb >> (7 - bit)) & 1 else "··" for bit in range(8)),
                    curses.color_pair(1 if mat_icon != "cross" else 3))

        uart_name = getattr(getattr(b.link, "port", None), "name", "pty")
        put(10, 0, f"[ ESP32 Node over UART COBS+CRC16 ({uart_name}, fw={getattr(b.link, 'fw', '?')}) ]", curses.A_BOLD)
        if b.node_snap:
            w, d, lk = b.node_snap.get("weight_g", {}), b.node_snap.get("doors", {}), b.node_snap.get("locks", {})
            raw_w = getattr(b.sim, "weights", [0, 0]) if b.sim else [w.get("1", 0), w.get("2", 0)]
            tare_w = getattr(b.sim, "tare_g", [0, 0]) if b.sim else [0, 0]
            put(11, 2, f"Slot 1: raw={raw_w[0]:4}g  tare={tare_w[0]:4}g -> net={w.get('1', 0):4}g (sent to web)  |  "
                       f"Slot 2: raw={raw_w[1]:4}g  tare={tare_w[1]:4}g -> net={w.get('2', 0):4}g")
            for i, dn in enumerate(node.DOORS):
                reed_s = "CLOSED" if d.get(dn, True) else "OPEN  "
                servo_s = lk.get(dn, "locked").upper()
                attr = curses.color_pair(1 if (d.get(dn, True) and servo_s == "LOCKED") else 2) | curses.A_BOLD
                put(12, 2 + i * 24, f"[{i+1}]{dn}: {reed_s}/{servo_s}", attr)
        else:
            put(11, 2, f"Waiting for UART STATE frame... ({b.node_err or ''})", curses.color_pair(2))

        known = gateway.load_known()
        ai = b.last_ai
        put(14, 0, f"[ AI Face Pipeline (Camera={hardware.CAMERA or 'off'}, FAKE_EMBED={gateway.FAKE_EMBED}) ]", curses.A_BOLD)
        put(15, 2, f"Enrolled users: {sorted(known.keys())} | Target enroll user_id={b.enroll_uid} | Auto={b.auto_face} | "
                   f"Last: {ai.get('status')} cos={ai.get('score', '-')} live={ai.get('live', '-')} [{ai.get('latency_ms', 0)} ms]")

        put(17, 0, "[ Live UART & MQTT Event Log ]", curses.A_BOLD)
        for idx, line in enumerate(b.logs):
            if 18 + idx >= max_y:
                break
            put(18 + idx, 2, line)
        stdscr.refresh()


if __name__ == "__main__":
    curses.wrapper(lambda scr: draw(scr, Bench()))
