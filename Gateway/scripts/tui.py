"""Textual SSH frontend that attaches to the live `vault-gateway.service` over its local Unix socket.
Run on the Pi while `vault-gateway.service` is running (attach/detach anytime without dropping MQTT):
  cd ~/gateway && uv run python scripts/tui.py"""
import asyncio, json, os, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import hardware, node

DEFAULT_SOCK = os.environ.get("CONTROL_SOCK", "/tmp/vault-gateway.sock")


class GatewayClient:
    """Thin async NDJSON Unix-socket client for gateway.Gateway.serve_control()."""

    def __init__(self, sock_path: str = DEFAULT_SOCK):
        self.sock_path = sock_path
        self.reader: asyncio.StreamReader | None = None
        self.writer: asyncio.StreamWriter | None = None
        self.connected = False

    async def connect(self):
        self.reader, self.writer = await asyncio.open_unix_connection(self.sock_path)
        self.connected = True

    async def send(self, cmd: dict):
        if not self.writer or not self.connected:
            return False
        try:
            self.writer.write((json.dumps(cmd) + "\n").encode())
            await self.writer.drain()
            return True
        except OSError:
            self.connected = False
            return False

    async def recv(self) -> dict | None:
        if not self.reader:
            return None
        raw = await self.reader.readline()
        if not raw:
            self.connected = False
            return None
        return json.loads(raw)

    async def close(self):
        self.connected = False
        if self.writer:
            self.writer.close()
            try:
                await self.writer.wait_closed()
            except Exception:
                pass
        self.reader = self.writer = None


def run_textual(sock_path: str = DEFAULT_SOCK):
    from textual.app import App, ComposeResult
    from textual.containers import Horizontal, Vertical
    from textual.widgets import Button, Footer, Header, RichLog, Static

    class LockerTui(App):
        TITLE = "Anti-Fanum Tax Vault — Gateway Console (Frontend -> vault-gateway.service)"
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
            ("v", "servo_door", "SrvDoor"), ("[", "servo_step(-5)", "Srv-5°"), ("]", "servo_step(5)", "Srv+5°"),
            ("comma", "servo_step(-1)", "Srv-1°"), ("full_stop", "servo_step(1)", "Srv+1°"),
            ("q", "quit", "Quit"),
        ]

        def __init__(self):
            super().__init__()
            self.client = GatewayClient(sock_path)
            self.state: dict | None = None
            self.enroll_uid = 1
            self.servo_door_idx = 1             # default c1_in
            self.auto_face = False
            self._conn_task: asyncio.Task | None = None

        def compose(self) -> ComposeResult:
            yield Header(show_clock=True)
            with Horizontal(id="top"):
                yield Static(f"Connecting to vault-gateway ({sock_path})...", id="pi-box", classes="box")
                yield Static("Waiting for service state...", id="esp-box", classes="box")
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
                    yield Button("[v] Door:c1_in", id="srv-door", variant="primary")
                    yield Button("-10°", id="srv--10")
                    yield Button("-5°", id="srv--5")
                    yield Button("-1°", id="srv--1")
                    yield Button("+1°", id="srv-1")
                    yield Button("+5°", id="srv-5")
                    yield Button("+10°", id="srv-10")
                    yield Button("Save Unlock", id="srv-save-u", variant="success")
                    yield Button("Save Lock", id="srv-save-l", variant="warning")
                with Horizontal(classes="btn-row"):
                    yield Button("[f] Face Try", id="ai-face", variant="success")
                    yield Button("[n] Enroll", id="ai-enroll", variant="primary")
                    yield Button("UID-", id="uid-dec")
                    yield Button("UID+", id="uid-inc")
                    yield Button("[a] AutoFace", id="ai-auto")
                    yield Button("[c] Calib IMU", id="imu-cal")
                    yield Button("[l] Matrix", id="mat-cyc")
                    yield Button("Clear Log", id="log-clr")
            yield RichLog(id="log-box", highlight=True, markup=False, wrap=True, max_lines=300)
            yield Footer()

        def _write_log(self, line: str):
            try:
                self.query_one("#log-box", RichLog).write(line)
            except Exception:
                pass

        def on_mount(self):
            self._conn_task = asyncio.create_task(self._socket_loop())
            self.set_interval(1.0, self._auto_face_tick)

        async def _auto_face_tick(self):
            if self.auto_face and self.client.connected:
                await self.client.send({"cmd": "face"})

        async def _socket_loop(self):
            announced_wait = False
            while True:
                try:
                    await self.client.connect()
                    announced_wait = False
                    self._write_log(f"[tui] Attached to vault-gateway ({sock_path})")
                    while (msg := await self.client.recv()) is not None:
                        mtype = msg.get("type")
                        if mtype == "log":
                            self._write_log(msg.get("line", ""))
                        elif mtype == "state":
                            self.state = msg.get("data")
                            self._render_state()
                    self._write_log("[tui] Disconnected from vault-gateway; waiting to reattach...")
                except OSError:
                    if not announced_wait:
                        self._write_log(f"[tui] Waiting for vault-gateway.service ({sock_path})... Run: sudo systemctl start vault-gateway")
                        announced_wait = True
                self.state = None
                self._render_state()
                await self.client.close()
                await asyncio.sleep(1.0)

        def _render_state(self):
            s = self.state
            if not s:
                self.query_one("#pi-box", Static).update(
                    f"[bold]Pi Gateway & AI[/bold]  Service: [red]OFFLINE[/red]\n"
                    f"Waiting for [cyan]{sock_path}[/cyan]\n"
                    f"Start service: [bold]sudo systemctl enable --now vault-gateway[/bold]"
                )
                self.query_one("#esp-box", Static).update("[bold]ESP32 UART[/bold]\n[dim]Not attached[/dim]")
                return

            mqtt_st = f"[green]CONNECTED ({s['mqtt_host']})[/green]" if s["mqtt_connected"] else f"[yellow]CONNECTING ({s['mqtt_host']})[/yellow]"
            pir_st = "[green]HIGH (PRESENT)[/green]" if s["present"] else "[dim]LOW (idle)[/dim]"
            tof_st = ""
            if s.get("tof_addr"):
                dm = s.get("dist_mm")
                tof_st = f"  |  ToF: {'[green]' + str(dm) + 'mm[/green]' if (dm is not None and dm <= s.get('tof_present_mm', 800)) else (f'{dm}mm' if dm is not None else '---')}"
            lux = s["lux"]
            lux_st = f"{lux:6.1f} lux ({'[yellow]DARK[/yellow]' if lux < s['lux_dark'] else '[green]BRIGHT[/green]'})" if lux is not None else "OFF"
            fill_st = f"  |  LED(GPIO {s['fill_led_pin']}): {'[yellow]ON[/yellow]' if s.get('fill_on') else '[dim]OFF[/dim]'}" if s.get("fill_led_pin") else ""
            tilt, shake = s.get("tilt_deg"), s.get("shake", False)
            imu_st = (f"[red]TILT={tilt:.1f}° SHAKE={shake}[/red]"
                      if ((tilt or 0) >= s.get("tilt_alert_deg", 20.0) or shake)
                      else f"[green]tilt={tilt:.1f}° shake={shake}[/green]") if tilt is not None else "OFF"
            ai = s.get("last_ai") or {}
            pi_txt = (
                f"[bold]Pi Gateway (service)[/bold]  MQTT: {mqtt_st}\n"
                f"Presence ({'ToF' if s.get('tof_addr') else 'PIR ' + str(s.get('pir_pin') or '-')}): {pir_st}{tof_st}  |  BH1750: {lux_st}{fill_st}\n"
                f"MPU6050: {imu_st}\n"
                f"Waiting owners (from Web): [cyan]{s.get('waiting', [])}[/cyan]  |  Enrolled: {s.get('enrolled', [])} (target UID={self.enroll_uid})\n"
                f"AI ({s.get('camera') or 'off'}, auto={self.auto_face}): [bold]{ai.get('status', 'idle')}[/bold] "
                f"cos={ai.get('score', '-')} live={ai.get('live', '-')} ({ai.get('band', '-')}) [{ai.get('latency_ms', 0)}ms]"
            )
            self.query_one("#pi-box", Static).update(pi_txt)

            snap = s.get("node")
            if snap:
                w, d, lk = snap.get("weight_g", {}), snap.get("doors", {}), snap.get("locks", {})
                rw = s.get("raw_weights") or [w.get("1", 0), w.get("2", 0)]
                tw = s.get("tare_g") or [0, 0]
                sim_tag = "sim" if s.get("has_sim") else "hw"
                lines = [
                    f"[bold]ESP32 UART ({s.get('uart_dev')}, {sim_tag}, fw={s.get('fw')})[/bold]",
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
                dn = node.DOORS[self.servo_door_idx]
                sc = (s.get("servo_cal") or {}).get(dn) or {"angle": 90, "unlocked": None, "locked": None}
                u_s = f"{sc['unlocked']}°" if sc.get("unlocked") is not None else "?"
                l_s = f"{sc['locked']}°" if sc.get("locked") is not None else "?"
                lines.append(f"Servo cal [[cyan]{dn}[/cyan]]: [bold]{sc['angle']}°[/bold]  (U={u_s} L={l_s})")
                esp_txt = "\n".join(lines)
            else:
                esp_txt = f"[bold]ESP32 UART ({s.get('uart_dev')})[/bold]\n[yellow]Waiting for STATE frame...[/yellow]"
            self.query_one("#esp-box", Static).update(esp_txt)

            icon = s.get("matrix_icon", "idle")
            rows = s.get("matrix_rows") or hardware.unpack_rows(hardware.MATRIX_ICONS.get(icon, 0))
            color = "red" if (icon in ("cross", "denied", "offline") or icon.startswith("lockout")) else (
                "yellow" if icon in ("nomatch", "checking", "enroll", "locked_1", "locked_2") else "green"
            )
            grid = [f"[bold]MAX7219 ({icon})[/bold]"]
            for rb in rows:
                grid.append(f"[{color}]" + "".join("██" if (rb >> (7 - bit)) & 1 else "··" for bit in range(8)) + f"[/{color}]")
            self.query_one("#mat-box", Static).update("\n".join(grid))

        def _send(self, cmd: dict):
            asyncio.create_task(self.client.send(cmd))

        def on_button_pressed(self, ev: Button.Pressed):
            bid = ev.button.id or ""
            if bid.startswith("reed-"): self.action_reed(int(bid.split("-")[1]))
            elif bid.startswith("lock-"): self._send({"cmd": "lock_toggle", "idx": int(bid.split("-")[1])})
            elif bid.startswith("w-"):
                _, s, d = bid.split("-", 2); self.action_w(int(s), int(d))
            elif bid.startswith("t-"):
                _, s, d = bid.split("-", 2); self.action_tare(int(s), int(d))
            elif bid == "uart-tare": self.action_uart_tare()
            elif bid == "ai-face": self.action_face()
            elif bid == "ai-enroll": self.action_enroll()
            elif bid == "uid-inc": self.enroll_uid += 1; self._write_log(f"[tui] Enroll UID = {self.enroll_uid}")
            elif bid == "uid-dec": self.enroll_uid = max(1, self.enroll_uid - 1); self._write_log(f"[tui] Enroll UID = {self.enroll_uid}")
            elif bid == "ai-auto": self.action_auto_face()
            elif bid == "imu-cal": self.action_calib_imu()
            elif bid == "mat-cyc": self.action_matrix()
            elif bid == "srv-door": self.action_servo_door()
            elif bid == "srv-save-u": self._servo_save(1)
            elif bid == "srv-save-l": self._servo_save(2)
            elif bid.startswith("srv-"): self.action_servo_step(int(bid.split("-", 1)[1]))
            elif bid == "log-clr": self.query_one("#log-box", RichLog).clear()

        def action_reed(self, idx: int): self._send({"cmd": "reed", "idx": idx})
        def action_w(self, slot: int, delta: int): self._send({"cmd": "weight", "slot": slot, "delta": delta})
        def action_tare(self, slot: int, delta: int): self._send({"cmd": "tare", "slot": slot, "delta": delta})
        def action_uart_tare(self): self._send({"cmd": "uart_tare"})
        def action_face(self): self._send({"cmd": "face"})
        def action_enroll(self): self._send({"cmd": "enroll", "uid": self.enroll_uid})
        def action_auto_face(self):
            self.auto_face = not self.auto_face
            self._write_log(f"[tui] Auto-face: {'ON' if self.auto_face else 'OFF'}")
        def action_calib_imu(self): self._send({"cmd": "calib_imu"})
        def action_matrix(self): self._send({"cmd": "matrix"})
        def action_servo_door(self):
            self.servo_door_idx = (self.servo_door_idx + 1) % len(node.DOORS)
            dn = node.DOORS[self.servo_door_idx]
            try:
                self.query_one("#srv-door", Button).label = f"[v] Door:{dn}"
            except Exception:
                pass
            self._render_state()
        def action_servo_step(self, delta: int):
            self._send({"cmd": "servo", "door": node.DOORS[self.servo_door_idx], "op": 0, "delta": delta})
        def _servo_save(self, op: int):
            self._send({"cmd": "servo", "door": node.DOORS[self.servo_door_idx], "op": op, "delta": 0})

        async def on_unmount(self):
            if self._conn_task:
                self._conn_task.cancel()
            await self.client.close()

    LockerTui().run()


if __name__ == "__main__":
    sock = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_SOCK
    run_textual(sock)
