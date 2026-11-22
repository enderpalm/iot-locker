"""Textual end-to-end SSH TUI for Raspberry Pi Gateway + Virtual ESP32 over UART (pty) + Cloud/Local MQTT.
Run on the Pi (stop the background service first so both don't share client ID `gateway`):
  sudo systemctl stop vault-gateway
  cd ~/gateway && uv run --env-file .env python scripts/tui.py"""
import asyncio, logging, os, sys, threading, time
from collections import deque
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import gateway, hardware, node

MATRIX_CYCLE = ("face", "slot_1", "slot_2", "check", "cross", "clear")


class Bench:
    """Hardware + Virtual ESP32 (UART pty) + MQTT controller shared by tests and the Textual UI."""

    def __init__(self, on_log=None):
        self.logs: deque[str] = deque(maxlen=200)
        self._on_log = on_log
        self.gw = gateway.Gateway()
        self.pir = self.light = self.imu = self.matrix = self.cam = self.link = None
        self.sim: node.VirtualEsp32 | None = None
        self.lux: float | None = None
        self.pir_raw = self.present = self.shake = self.auto_face = False
        self.last_seen, self.tilt_deg = -1e9, None
        self.pir_active_hist: deque[tuple[float, float]] = deque()
        self.dark_alerted, self.last_dark_alert, self._prev_poll = False, -1e9, time.monotonic()
        self.node_snap: dict | None = None
        self.node_err: str | None = None
        self.matrix_idx, self.enroll_uid = 0, 1
        self.last_ai: dict = {"status": "idle", "latency_ms": 0}
        self._loop: asyncio.AbstractEventLoop | None = None

    def log(self, msg: str):
        line = f"[{time.strftime('%H:%M:%S')}] {msg}"
        self.logs.appendleft(line)
        if self._on_log:
            self._on_log(line)

    def init_virtual_esp32(self):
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
            self.log(f"ESP32 (Virtual UART pty {self.link.port.name}): READY (fw={self.link.fw})")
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
        self.log(f"ONNX Models: {'LOADED (YuNet+SFace+MiniFAS)' if models_ok else 'missing'}")
        if start_mqtt and gateway.MQTT_HOST and gateway.MQTT_HOST != "broker.example.com":
            threading.Thread(target=self._mqtt_thread, daemon=True, name="tui-mqtt").start()

    def _mqtt_thread(self):
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        orig_pub, orig_on_msg = self.gw.pub, self.gw.on_message

        async def wrapped_pub(topic: str, payload: dict, retain=False, qos=1):
            if not topic.endswith("/telemetry") and not topic.endswith("/light"):
                self.log(f"MQTT TX -> {topic}: {payload}")
            await orig_pub(topic, payload, retain=retain, qos=qos)

        async def wrapped_on_msg(topic: str, m: dict):
            self.log(f"MQTT RX <- {topic}: {m}")
            await orig_on_msg(topic, m)

        self.gw.pub, self.gw.on_message = wrapped_pub, wrapped_on_msg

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
        if self.sim and self._loop is None:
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
            except Exception as err:
                self.node_err = str(err)

    def toggle_reed(self, idx: int):
        if not self.sim:
            return self.log("Reed toggle requires virtual ESP32")
        new_closed = not self.sim.doors[idx]
        self.sim.set_door(idx, new_closed)
        if self._loop is None and self.link:
            self.link.step()
        self.log(f"ESP32 Reed [{node.DOORS[idx]}] -> {'CLOSED' if new_closed else 'OPEN'}")

    def adjust_weight(self, slot: int, delta_g: int):
        if not self.sim:
            return self.log("Weight simulation requires virtual ESP32")
        self.sim.set_weight(slot, max(0, self.sim.weights[slot] + delta_g))
        if self._loop is None and self.link:
            self.link.step()
        self.log(f"Slot {slot+1} raw={self.sim.weights[slot]}g tare={self.sim.tare_g[slot]}g -> net={self.sim.net_weight(slot)}g")

    def adjust_tare(self, slot: int, delta_g: int):
        if not self.sim:
            return self.log("Tare simulation requires virtual ESP32")
        self.sim.set_tare(slot, self.sim.tare_g[slot] + delta_g)
        if self._loop is None and self.link:
            self.link.step()
        self.log(f"Slot {slot+1} tare={self.sim.tare_g[slot]}g (raw={self.sim.weights[slot]}g -> net={self.sim.net_weight(slot)}g)")

    def toggle_door_lock(self, idx: int):
        if not self.link:
            return self.log("No ESP32 link configured")
        door = node.DOORS[idx]
        cur_lock = (self.node_snap or {}).get("locks", {}).get(door, "locked")
        res = self.link.unlock(door, 60) if cur_lock == "locked" else self.link.lock(door)
        self.log(f"UART CMD ({door}): {res}")

    def ensure_cam(self) -> bool:
        if self.cam is not None:
            return True
        if not hardware.CAMERA:
            if gateway.FAKE_EMBED:
                self.cam = (lambda: "fake_frame", lambda: None)
                return True
            self.log("CAMERA is empty")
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
                self.last_ai = {"status": f"rejected ({hint})", "latency_ms": dt_ms}
                self.log(f"AI Face: {hint} ({dt_ms} ms)")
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
                self.last_ai = {"status": f"ENROLLED user {uid} ({len(known[uid])}x)", "live": live_score, "latency_ms": dt_ms}
                self.log(f"AI Enrolled user {uid} (samples={len(known[uid])}, live={live_score}, {dt_ms} ms)")
                if self.matrix:
                    self.matrix.show("check", hold_s=2.0)
                return
            known = gateway.load_known()
            waiting = self.gw.waiting or set(known.keys()) or {1}
            best, score, match, compared = gateway.decide(emb, waiting, known, gateway.MATCH_THRESHOLD)
            band = gateway.liveness_band(live_score)
            self.last_ai = {
                "status": "MATCH" if (match and band == "pass") else ("SPOOF/UNCERTAIN" if match else "NO MATCH"),
                "best_uid": best, "score": score, "live": live_score, "band": band, "latency_ms": dt_ms,
            }
            self.log(f"AI Face: best=u{best} cos={score:.3f} match={match} live={live_score} ({band}) [{dt_ms} ms]")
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
        self.log(f"MAX7219 -> '{icon}'")

    def close(self):
        if self.cam:
            self.cam[1]()
        if self.sim:
            self.sim.close()


def run_textual():
    from textual.app import App, ComposeResult
    from textual.containers import Horizontal, Vertical
    from textual.widgets import Button, Footer, Header, RichLog, Static

    # Silence stdlib stdout logging so it never corrupts the Textual screen; route logs into the RichLog widget
    class _GuiLogHandler(logging.Handler):
        def __init__(self, cb):
            super().__init__()
            self.cb = cb
        def emit(self, record):
            self.cb(f"[dim]{record.name}:[/dim] {record.getMessage()}")

    class LockerTui(App):
        TITLE = "Anti-Fanum Tax Vault — End-to-End Pi + UART ESP32 + MQTT Console"
        CSS = """
        Screen { layout: vertical; }
        #top { height: auto; max-height: 15; }
        .box { border: round $accent; padding: 0 1; height: auto; }
        #pi-box { width: 1fr; }
        #esp-box { width: 1fr; }
        #mat-box { width: 22; content-align: center middle; }
        #controls { height: auto; padding: 0 1; border: round $secondary; }
        .btn-row { height: auto; margin-bottom: 0; }
        Button { min-width: 10; height: 1; margin: 0 1 0 0; border: none; padding: 0 1; }
        #log-box { height: 1fr; border: round $primary; }
        """
        BINDINGS = [
            ("1", "reed(0)", "Reed c1_out"), ("2", "reed(1)", "Reed c1_in"),
            ("3", "reed(2)", "Reed c2_out"), ("4", "reed(3)", "Reed c2_in"),
            ("w", "w(0, 250)", "S1+250g"), ("s", "w(0, -250)", "S1-250g"),
            ("e", "tare(0, 50)", "S1T+50"), ("d", "tare(0, -50)", "S1T-50"),
            ("o", "w(1, 250)", "S2+250g"), ("k", "w(1, -250)", "S2-250g"),
            ("i", "tare(1, 50)", "S2T+50"), ("j", "tare(1, -50)", "S2T-50"),
            ("t", "uart_tare", "UART Tare"), ("f", "face", "Face"),
            ("n", "enroll", "Enroll"), ("a", "auto_face", "AutoFace"),
            ("c", "calib_imu", "CalibIMU"), ("l", "matrix", "Matrix"),
            ("q", "quit", "Quit"),
        ]

        def __init__(self):
            super().__init__()
            self.bench = Bench(on_log=self._push_log)

        def compose(self) -> ComposeResult:
            yield Header(show_clock=True)
            with Horizontal(id="top"):
                yield Static("Starting Pi sensors...", id="pi-box", classes="box")
                yield Static("Starting Virtual ESP32...", id="esp-box", classes="box")
                yield Static("", id="mat-box", classes="box")
            with Vertical(id="controls"):
                with Horizontal(classes="btn-row"):
                    yield Button("[1] c1_out", id="reed-0", variant="primary")
                    yield Button("[2] c1_in", id="reed-1", variant="primary")
                    yield Button("[3] c2_out", id="reed-2", variant="primary")
                    yield Button("[4] c2_in", id="reed-3", variant="primary")
                    yield Button("Unlock 1", id="lock-0", variant="warning")
                    yield Button("Unlock 2", id="lock-1", variant="warning")
                    yield Button("Unlock 3", id="lock-2", variant="warning")
                    yield Button("Unlock 4", id="lock-3", variant="warning")
                with Horizontal(classes="btn-row"):
                    yield Button("S1 +250g", id="w-0-250", variant="success")
                    yield Button("S1 -250g", id="w-0--250")
                    yield Button("S1 Tare+50", id="t-0-50")
                    yield Button("S1 Tare-50", id="t-0--50")
                    yield Button("S2 +250g", id="w-1-250", variant="success")
                    yield Button("S2 -250g", id="w-1--250")
                    yield Button("S2 Tare+50", id="t-1-50")
                    yield Button("S2 Tare-50", id="t-1--50")
                    yield Button("UART Tare", id="uart-tare", variant="warning")
                with Horizontal(classes="btn-row"):
                    yield Button("[f] Face Try", id="ai-face", variant="success")
                    yield Button("[n] Enroll", id="ai-enroll", variant="primary")
                    yield Button("UID-", id="uid-dec")
                    yield Button("UID+", id="uid-inc")
                    yield Button("[a] AutoFace", id="ai-auto")
                    yield Button("[c] Calib IMU", id="imu-cal")
                    yield Button("[l] Matrix", id="mat-cyc")
                    yield Button("Clear Log", id="log-clr")
            yield RichLog(id="log-box", highlight=True, markup=True, wrap=True, max_lines=300)
            yield Footer()

        def _push_log(self, text: str):
            try:
                log_w = self.query_one("#log-box", RichLog)
                if threading.current_thread() is threading.main_thread():
                    log_w.write(text)
                else:
                    self.call_from_thread(log_w.write, text)
            except Exception:
                pass

        def on_mount(self):
            root_log = logging.getLogger()
            root_log.handlers.clear()
            root_log.setLevel(logging.INFO)
            root_log.addHandler(_GuiLogHandler(self._push_log))
            self.bench.init_hardware(start_mqtt=True)
            self.set_interval(0.25, self._tick_ui)

        def _tick_ui(self):
            b = self.bench
            b.poll_sensors()
            if b.auto_face:
                threading.Thread(target=b.run_face_once, kwargs={"enroll": False}, daemon=True).start()

            mqtt_st = f"[green]CONNECTED ({gateway.MQTT_HOST})[/green]" if b.gw.client else f"[yellow]CONNECTING ({gateway.MQTT_HOST})[/yellow]"
            pir_st = f"[green]HIGH (PRESENT)[/green]" if b.present else "[dim]LOW (idle)[/dim]"
            lux_st = f"{b.lux:6.1f} lux ({'[yellow]DARK[/yellow]' if b.lux < hardware.LUX_DARK else '[green]BRIGHT[/green]'})" if b.lux is not None else "OFF"
            imu_st = (f"[red]TILT={b.tilt_deg:.1f}° SHAKE={b.shake}[/red]"
                      if ((b.tilt_deg or 0) >= node.TILT_ALERT_DEG or b.shake)
                      else f"[green]tilt={b.tilt_deg:.1f}° shake={b.shake}[/green]") if b.tilt_deg is not None else "OFF"
            known = gateway.load_known()
            ai = b.last_ai
            pi_txt = (
                f"[bold]Pi Gateway & AI[/bold]  MQTT: {mqtt_st}\n"
                f"PIR (GPIO {hardware.PIR_PIN or '-'}): {pir_st}  |  BH1750: {lux_st}\n"
                f"MPU6050: {imu_st}\n"
                f"Waiting owners (from Web): [cyan]{sorted(b.gw.waiting)}[/cyan]  |  Enrolled: {sorted(known.keys())} (target UID={b.enroll_uid})\n"
                f"AI ({hardware.CAMERA or 'off'}, auto={b.auto_face}): [bold]{ai.get('status')}[/bold] "
                f"cos={ai.get('score', '-')} live={ai.get('live', '-')} ({ai.get('band', '-')}) [{ai.get('latency_ms', 0)}ms]"
            )
            self.query_one("#pi-box", Static).update(pi_txt)

            uart_dev = getattr(getattr(b.link, "port", None), "name", "pty")
            if b.node_snap:
                w, d, lk = b.node_snap.get("weight_g", {}), b.node_snap.get("doors", {}), b.node_snap.get("locks", {})
                rw = getattr(b.sim, "weights", [0, 0]) if b.sim else [w.get("1", 0), w.get("2", 0)]
                tw = getattr(b.sim, "tare_g", [0, 0]) if b.sim else [0, 0]
                lines = [
                    f"[bold]ESP32 over UART ({uart_dev}, fw={getattr(b.link, 'fw', '?')})[/bold]",
                    f"Slot 1: raw={rw[0]:4}g  tare={tw[0]:4}g -> [bold cyan]net={w.get('1', 0):4}g[/bold cyan]",
                    f"Slot 2: raw={rw[1]:4}g  tare={tw[1]:4}g -> [bold cyan]net={w.get('2', 0):4}g[/bold cyan]",
                ]
                door_row = []
                for i, dn in enumerate(node.DOORS):
                    c = "CLOSED" if d.get(dn, True) else "[yellow]OPEN[/yellow]"
                    l = "[green]LOCK[/green]" if lk.get(dn) == "locked" else "[red]UNLOCK[/red]"
                    door_row.append(f"[{i+1}]{dn}:{c}/{l}")
                lines.append("  ".join(door_row[:2]))
                lines.append("  ".join(door_row[2:]))
                esp_txt = "\n".join(lines)
            else:
                esp_txt = f"[bold]ESP32 UART ({uart_dev})[/bold]\n[yellow]Waiting for STATE frame...[/yellow]"
            self.query_one("#esp-box", Static).update(esp_txt)

            icon = b.matrix.current if b.matrix else "clear"
            color = "red" if icon == "cross" else "green"
            grid = [f"[bold]MAX7219 ({icon})[/bold]"]
            for rb in hardware.MATRIX_ICONS.get(icon, hardware.MATRIX_ICONS["clear"]):
                grid.append(f"[{color}]" + "".join("██" if (rb >> (7 - bit)) & 1 else "··" for bit in range(8)) + f"[/{color}]")
            self.query_one("#mat-box", Static).update("\n".join(grid))

        def on_button_pressed(self, ev: Button.Pressed):
            bid = ev.button.id or ""
            if bid.startswith("reed-"): self.action_reed(int(bid.split("-")[1]))
            elif bid.startswith("lock-"): self.bench.toggle_door_lock(int(bid.split("-")[1]))
            elif bid.startswith("w-"):
                _, s, d = bid.split("-", 2); self.action_w(int(s), int(d))
            elif bid.startswith("t-"):
                _, s, d = bid.split("-", 2); self.action_tare(int(s), int(d))
            elif bid == "uart-tare": self.action_uart_tare()
            elif bid == "ai-face": self.action_face()
            elif bid == "ai-enroll": self.action_enroll()
            elif bid == "uid-inc": self.bench.enroll_uid += 1; self.bench.log(f"Enroll UID = {self.bench.enroll_uid}")
            elif bid == "uid-dec": self.bench.enroll_uid = max(1, self.bench.enroll_uid - 1); self.bench.log(f"Enroll UID = {self.bench.enroll_uid}")
            elif bid == "ai-auto": self.action_auto_face()
            elif bid == "imu-cal": self.action_calib_imu()
            elif bid == "mat-cyc": self.action_matrix()
            elif bid == "log-clr": self.query_one("#log-box", RichLog).clear()

        def action_reed(self, idx: int): self.bench.toggle_reed(idx)
        def action_w(self, slot: int, delta: int): self.bench.adjust_weight(slot, delta)
        def action_tare(self, slot: int, delta: int): self.bench.adjust_tare(slot, delta)
        def action_uart_tare(self):
            if self.bench.link and hasattr(self.bench.link, "tare"):
                self.bench.log(f"UART TARE -> slot1={self.bench.link.tare(0)}, slot2={self.bench.link.tare(1)}")
        def action_face(self): threading.Thread(target=self.bench.run_face_once, kwargs={"enroll": False}, daemon=True).start()
        def action_enroll(self): threading.Thread(target=self.bench.run_face_once, kwargs={"enroll": True}, daemon=True).start()
        def action_auto_face(self):
            self.bench.auto_face = not self.bench.auto_face
            self.bench.log(f"Auto-face: {'ON' if self.bench.auto_face else 'OFF'}")
        def action_calib_imu(self):
            self.bench.log(f"IMU calibrated: {self.bench.imu.calibrate()}" if self.bench.imu else "MPU6050 off")
        def action_matrix(self): self.bench.cycle_matrix()
        def on_unmount(self): self.bench.close()

    LockerTui().run()


if __name__ == "__main__":
    run_textual()
