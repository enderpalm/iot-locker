"""Interactive SSH TUI for testing Raspberry Pi hardware, ESP32 UART/fake node, and AI face models locally.
No MQTT broker required. Uses Python's built-in curses library.

Run on the Pi (or laptop):
  PIR_PIN=5 LIGHT_I2C_ADDR=0x23 IMU_I2C_ADDR=0x68 MATRIX_SPI=0:0 CAMERA=picamera2 NODE_SERIAL_PORT=fake \
    uv run --env-file .env python scripts/tui.py"""
from collections import deque
import curses
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import gateway
import hardware
import node

MATRIX_CYCLE = ("face", "slot_1", "slot_2", "check", "cross", "clear")


class Bench:
    def __init__(self):
        self.logs: deque[str] = deque(maxlen=50)
        self.pir = None
        self.light = None
        self.imu = None
        self.matrix = None
        self.cam = None
        self.link = None
        self.lux: float | None = None
        self.pir_raw = False
        self.present = False
        self.last_seen = -1e9
        self.tilt_deg: float | None = None
        self.shake = False
        self.node_snap: dict | None = None
        self.node_err: str | None = None
        self.matrix_idx = 0
        self.auto_face = False
        self.last_ai: dict = {"status": "idle", "latency_ms": 0}
        self.enroll_uid = 1

    def log(self, msg: str):
        ts = time.strftime("%H:%M:%S")
        self.logs.appendleft(f"[{ts}] {msg}")

    def init_hardware(self):
        # Defaults for quick Pi bench testing if .env isn't populated yet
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
        if not (node.NODE_SERIAL_PORT or node.NODE_I2C_ADDR):
            node.NODE_SERIAL_PORT = "fake"

        migrations = (
            (f"PIR (GPIO {hardware.PIR_PIN or 'off'})", hardware.open_pir, "pir"),
            (f"BH1750 ({hardware.LIGHT_I2C_ADDR or 'off'})", hardware.open_light, "light"),
            (f"MPU6050 ({node.IMU_I2C_ADDR or 'off'})", node.open_imu, "imu"),
            (f"MAX7219 ({hardware.MATRIX_SPI or 'off'})", hardware.open_matrix, "matrix"),
            (f"ESP32 ({node.NODE_SERIAL_PORT or node.NODE_I2C_ADDR or 'off'})", node.open_node, "link"),
        )
        for name, fn, attr in migrations:
            try:
                val = fn()
                setattr(self, attr, val)
                self.log(f"{name}: {'READY' if val is not None else 'off'}")
            except Exception as err:
                self.log(f"{name}: ERROR ({err})")
        if self.matrix:
            self.matrix.show("face", hold_s=5.0)

        models_ok = gateway.load_face_models()
        self.log(f"ONNX Face Models ({gateway.MODELS_DIR}): {'LOADED' if models_ok else 'missing (run scripts/download_models.py or FAKE_EMBED=1)'}")

    def poll_sensors(self):
        now = time.monotonic()
        if self.pir is not None:
            try:
                self.pir_raw = bool(self.pir.is_active)
                if self.pir_raw:
                    self.last_seen = now
                self.present = (now - self.last_seen) < hardware.PIR_HOLD_S
            except Exception as err:
                self.log(f"PIR error: {err}")
                self.pir = None

        if self.light is not None:
            try:
                self.lux = round(self.light(), 1)
            except Exception as err:
                self.log(f"BH1750 error: {err}")

        if self.imu is not None:
            res = self.imu.sample(now)
            if res is not None:
                self.tilt_deg, self.shake = res

        if self.link is not None:
            try:
                self.node_snap = self.link.read()
                self.node_err = None
                while getattr(self.link, "events", None):
                    kind, p = self.link.events.popleft()
                    self.log(f"ESP32 event [{kind}]: {p}")
            except Exception as err:
                self.node_err = str(err)

    def ensure_cam(self) -> bool:
        if self.cam is not None:
            return True
        if not hardware.CAMERA:
            if gateway.FAKE_EMBED:
                self.cam = (lambda: "fake_frame", lambda: None)
                return True
            self.log("CAMERA is empty (set CAMERA=picamera2 or usb, or press 'm' for FAKE_EMBED)")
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
                self.last_ai = {"status": "no frame from camera", "latency_ms": int((time.monotonic() - t0) * 1000)}
                self.log("Camera returned empty frame")
                return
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
                gateway. KNOWN_TMP = getattr(self, "known", None)
                known = gateway.load_known()
                known.setdefault(uid, []).append(emb)
                known[uid] = known[uid][-5:]
                gateway.save_known(known)
                self.last_ai = {"status": f"ENROLLED user {uid} ({len(known[uid])} samples)",
                                "live": live_score, "latency_ms": dt_ms}
                self.log(f"Enrolled user {uid} (total {len(known[uid])} embeddings, live={live_score}, {dt_ms} ms)")
                if self.matrix:
                    self.matrix.show("check", hold_s=2.0)
                return

            known = gateway.load_known()
            waiting = set(known.keys()) or {1}
            best, score, match, compared = gateway.decide(emb, waiting, known, gateway.MATCH_THRESHOLD)
            band = gateway.liveness_band(live_score)
            self.last_ai = {
                "status": "MATCH" if (match and band == "pass") else ("SPOOF/UNCERTAIN" if match else "NO MATCH"),
                "best_uid": best,
                "score": score,
                "match": match,
                "compared": compared,
                "live": live_score,
                "band": band,
                "latency_ms": dt_ms,
            }
            self.log(f"Face: best=user {best} cosine={score:.3f} match={match} live={live_score} ({band}) [{dt_ms} ms]")
            if self.matrix:
                self.matrix.show("slot_1" if (match and band == "pass") else "cross", hold_s=2.0)
        except Exception as err:
            self.last_ai = {"status": f"error: {err}", "latency_ms": int((time.monotonic() - t0) * 1000)}
            self.log(f"AI error: {err}")

    def toggle_door_lock(self, idx: int):
        if not self.link:
            return self.log("No ESP32 link configured")
        door = node.DOORS[idx]
        cur_lock = (self.node_snap or {}).get("locks", {}).get(door, "locked")
        if cur_lock == "locked":
            res = self.link.unlock(door, 60)
            self.log(f"unlock({door}) -> {res}")
        else:
            res = self.link.lock(door)
            self.log(f"lock({door}) -> {res}")

    def cycle_matrix(self):
        if not self.matrix:
            self.matrix = hardware.MatrixDisplay(lambda _b: None)
            self.log("MAX7219 not wired; using virtual matrix preview")
        icon = MATRIX_CYCLE[self.matrix_idx % len(MATRIX_CYCLE)]
        self.matrix_idx += 1
        self.matrix.show(icon, hold_s=5.0)
        self.log(f"MAX7219 matrix -> icon '{icon}'")


def draw(stdscr, b: Bench):
    curses.curs_set(0)
    stdscr.nodelay(True)
    stdscr.timeout(200)
    curses.start_color()
    curses.use_default_colors()
    curses.init_pair(1, curses.COLOR_GREEN, -1)
    curses.init_pair(2, curses.COLOR_YELLOW, -1)
    curses.init_pair(3, curses.COLOR_RED, -1)
    curses.init_pair(4, curses.COLOR_CYAN, -1)

    b.init_hardware()
    last_poll = 0.0

    while True:
        now = time.monotonic()
        if now - last_poll >= 0.25:
            b.poll_sensors()
            last_poll = now
            if b.auto_face:
                b.run_face_once(enroll=False)

        ch = stdscr.getch()
        if ch in (ord("q"), ord("Q")):
            if b.cam:
                b.cam[1]()
            break
        elif ch == ord("c"):
            if b.imu:
                g = b.imu.calibrate()
                b.log(f"Calibrated MPU6050 baseline: {g}")
            else:
                b.log("MPU6050 not active")
        elif ch == ord("l"):
            b.cycle_matrix()
        elif ch == ord("f"):
            b.run_face_once(enroll=False)
        elif ch == ord("a"):
            b.auto_face = not b.auto_face
            b.log(f"Continuous face recognition: {'ON' if b.auto_face else 'OFF'}")
        elif ch == ord("e"):
            b.run_face_once(enroll=True)
        elif ch in (ord("+"), ord("=")):
            b.enroll_uid += 1
            b.log(f"Selected enroll user_id = {b.enroll_uid}")
        elif ch == ord("-"):
            b.enroll_uid = max(1, b.enroll_uid - 1)
            b.log(f"Selected enroll user_id = {b.enroll_uid}")
        elif ch == ord("x"):
            gateway.save_known({})
            b.log("Cleared all stored embeddings in embeddings.json")
        elif ch == ord("m"):
            gateway.FAKE_EMBED = not gateway.FAKE_EMBED
            b.log(f"FAKE_EMBED toggled to {gateway.FAKE_EMBED}")
        elif ch in (ord("1"), ord("2"), ord("3"), ord("4")):
            b.toggle_door_lock(ch - ord("1"))
        elif ch in (ord("t"), ord("T")):
            if b.link and hasattr(b.link, "tare"):
                ok1, ok2 = b.link.tare(0), b.link.tare(1)
                b.log(f"Tare slot 1={ok1}, slot 2={ok2}")

        stdscr.erase()
        max_y, max_x = stdscr.getmaxyx()

        def put(y, x, s, attr=0):
            if 0 <= y < max_y and 0 <= x < max_x:
                stdscr.addstr(y, x, s[: max(0, max_x - x - 1)], attr)

        put(0, 0, "=== Anti-Fanum Tax Vault: Pi Hardware & AI Bench TUI ===", curses.color_pair(4) | curses.A_BOLD)
        put(1, 0, "Keys: [f] Face once  [a] Auto-face  [e] Enroll frame  [+/-] User ID  [x] Wipe faces  [m] Toggle FAKE_EMBED")
        put(2, 0, "      [c] Calibrate IMU  [l] Cycle LED Matrix  [1-4] Unlock/Lock door 1-4  [t] Tare scales  [q] Quit")

        # --- Pi Gateway Sensors ---
        put(4, 0, "[ Pi Gateway Sensors & Matrix ]", curses.A_BOLD)
        pir_str = f"RAW={'HIGH (1)' if b.pir_raw else 'LOW (0)'}  PRESENT={b.present}" if b.pir else "OFF"
        put(5, 2, f"PIR (GPIO {hardware.PIR_PIN or '-'}):     {pir_str}",
            curses.color_pair(1 if b.present else 2))

        if b.lux is not None:
            dark_tag = "DARK (after-hours)" if b.lux < hardware.LUX_DARK else "BRIGHT (office open)"
            put(6, 2, f"BH1750 ({hardware.LIGHT_I2C_ADDR}):   {b.lux:6.1f} lux  [{dark_tag}]",
                curses.color_pair(2 if b.lux < hardware.LUX_DARK else 1))
        else:
            put(6, 2, f"BH1750 ({hardware.LIGHT_I2C_ADDR or '-'}):   OFF / no reading")

        if b.tilt_deg is not None:
            tamper = b.tilt_deg >= node.TILT_ALERT_DEG or b.shake
            put(7, 2, f"MPU6050 ({node.IMU_I2C_ADDR}):  tilt={b.tilt_deg:4.1f} deg  shake={b.shake}  baseline={b.imu.baseline}",
                curses.color_pair(3 if tamper else 1))
        else:
            put(7, 2, f"MPU6050 ({node.IMU_I2C_ADDR or '-'}):  OFF / no reading")

        mat_icon = b.matrix.current if b.matrix else "off"
        put(8, 2, f"MAX7219 ({hardware.MATRIX_SPI or '-'}):  icon='{mat_icon}'")

        # Render 8x8 ASCII preview of current matrix icon on the right
        if max_x >= 72:
            put(4, 56, "[ 8x8 Matrix ]", curses.A_BOLD)
            rows = hardware.MATRIX_ICONS.get(mat_icon, hardware.MATRIX_ICONS["clear"])
            for r_i, row_byte in enumerate(rows):
                bits = "".join("██" if (row_byte >> (7 - bit)) & 1 else "··" for bit in range(8))
                put(5 + r_i, 56, bits, curses.color_pair(1 if mat_icon != "cross" else 3))

        # --- ESP32 Node ---
        put(10, 0, f"[ ESP32 Sensor Node ({node.NODE_SERIAL_PORT or node.NODE_I2C_ADDR or 'off'}) ]", curses.A_BOLD)
        if b.node_snap:
            w = b.node_snap.get("weight_g", {})
            d = b.node_snap.get("doors", {})
            lk = b.node_snap.get("locks", {})
            put(11, 2, f"fw={getattr(b.link, 'fw', '?')}  Slot 1 weight={w.get('1', 'FAULT')} g   Slot 2 weight={w.get('2', 'FAULT')} g")
            door_parts = []
            for i, dn in enumerate(node.DOORS, start=1):
                c_str = "closed" if d.get(dn) else "OPEN"
                l_str = lk.get(dn, "?")
                door_parts.append(f"[{i}]{dn}: {c_str}/{l_str}")
            put(12, 2, "  ".join(door_parts))
        else:
            put(11, 2, f"Status: {b.node_err or 'not connected'}", curses.color_pair(3))

        # --- AI Face Pipeline ---
        known = gateway.load_known()
        total_embs = sum(len(v) for v in known.values())
        put(14, 0, f"[ AI Face Pipeline (Camera={hardware.CAMERA or 'off'}, FAKE_EMBED={gateway.FAKE_EMBED}) ]", curses.A_BOLD)
        put(15, 2, f"Enrolled users: {sorted(known.keys())} ({total_embs} embeddings) | Target enroll user_id={b.enroll_uid} | Auto={b.auto_face}")
        ai = b.last_ai
        put(16, 2, f"Last result: {ai.get('status')}  cosine={ai.get('score', '-')}  best_user={ai.get('best_uid', '-')}  "
                   f"live={ai.get('live', '-')} ({ai.get('band', '-')})  [{ai.get('latency_ms', 0)} ms]",
            curses.color_pair(1 if ai.get("status") == "MATCH" else (3 if "SPOOF" in str(ai.get("status")) else 2)))

        # --- Event Log ---
        put(18, 0, "[ Recent Events ]", curses.A_BOLD)
        for idx, line in enumerate(b.logs):
            if 19 + idx >= max_y:
                break
            put(19 + idx, 2, line)

        stdscr.refresh()


if __name__ == "__main__":
    curses.wrapper(lambda scr: draw(scr, Bench()))
