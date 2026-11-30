"""RPi-attached hardware: PIR, BH1750 light sensor, MPU6050 IMU, MAX7219 8x8 matrix, and Pi Camera (picamera2).
Pure hardware drivers & decisions (no MQTT). Hardware libraries are imported lazily inside open_*()."""
import base64, io, json, logging, math, os, struct, threading, time
from pathlib import Path

e = os.environ.get
PIR_PIN, PIR_HOLD_S, PIR_CONFIRM_S = e("PIR_PIN", ""), float(e("PIR_HOLD_S", "5")), float(e("PIR_CONFIRM_S", "0"))
TOF_I2C_ADDR, TOF_PRESENT_MM, TOF_MIN_MM = e("TOF_I2C_ADDR", ""), int(e("TOF_PRESENT_MM", "800")), int(e("TOF_MIN_MM", "250"))
TOF_MIN_SIG = float(e("TOF_MIN_SIG", "0.5"))              # VL53L0X signal MCPS floor (filters empty-air ambient/phase spikes)
LIGHT_I2C_ADDR, LIGHT_EVERY_S, LUX_DARK = e("LIGHT_I2C_ADDR", ""), float(e("LIGHT_EVERY_S", "5")), float(e("LUX_DARK", "50"))
LIGHT_LED_PIN, LIGHT_LED_ACTIVE_HIGH = e("LIGHT_LED_PIN", ""), e("LIGHT_LED_ACTIVE_HIGH", "0") == "1"
IMU_I2C_ADDR, IMU_BASELINE_FILE = e("IMU_I2C_ADDR", ""), Path(e("IMU_BASELINE_FILE", "imu_baseline.json"))
SHAKE_G = float(e("SHAKE_G", "0.5"))
MOTION_CONFIRM_S, MOTION_WINDOW_S = float(e("MOTION_CONFIRM_S", "3")), float(e("MOTION_WINDOW_S", "10"))
MOTION_ALERT_COOLDOWN_S = float(e("MOTION_ALERT_COOLDOWN_S", "300"))
CAMERA, CAMERA_ROTATE = e("CAMERA", ""), int(e("CAMERA_ROTATE", "0"))
MAX_LENS_DIOPTERS = float(e("MAX_LENS_DIOPTERS", "4.0"))   # IMX708 PDAF: >4.0 D (~25 cm) rejects phone crammed to lens
LAST_LENS_DIOPTERS: float | None = None
MATRIX_SPI, MATRIX_BRIGHTNESS = e("MATRIX_SPI", ""), int(e("MATRIX_BRIGHTNESS", "3"))
MATRIX_ROTATE, MATRIX_FLIP = int(e("MATRIX_ROTATE", "0")), e("MATRIX_FLIP") == "1"
TICK_S = 0.2

log = logging.getLogger("hardware")

# Fallback static icons as compact 64-bit bitmaps (1 byte per row, MSB = left pixel)
MATRIX_ICONS = {
    "clear":   0x0000000000000000,
    "face":    0x3C42A581A599423C,
    "check":   0x00010386CC783000,
    "cross":   0x8142241818244281,
    "slot_1":  0x1838781818187E00,
    "slot_2":  0x3C66061C30607E00,
    "digit_3": 0x3C66061C06663C00,
    "lock":    0x3C6666FFE7E7FF00,
}
MATRIX_ALIASES = {"clear": "idle", "face": "looking", "check": "unlocked", "cross": "denied", "slot_1": "unlocked"}
_BLANK = (0,) * 8


def _load_matrix_anims() -> dict[str, dict]:
    p = Path(__file__).resolve().parent / "matrix_frames.json"
    return json.loads(p.read_text()) if p.exists() else {}


MATRIX_ANIMS = _load_matrix_anims()


def unpack_rows(frame: int | str, rotate: int = MATRIX_ROTATE, flip: bool = MATRIX_FLIP) -> tuple[int, ...]:
    """Decode a 64-bit hex/int 8x8 bitmap into 8 row bytes with optional 90-deg CW rotation and mirror flip."""
    rows = list(frame.to_bytes(8, "big") if isinstance(frame, int) else bytes.fromhex(frame.removeprefix("0x")))
    for _ in range(rotate % 4):
        rows = [sum(((rows[7 - c] >> (7 - r)) & 1) << (7 - c) for c in range(8)) for r in range(8)]
    if flip:
        rows = [int(f"{r:08b}"[::-1], 2) for r in rows]
    return tuple(rows)


# ---- pure decisions (tested in tests/test_hardware.py) ----------------------
def pir_update(active_now: bool, dt: float, was_present: bool, high_s: float, last_seen: float, now: float,
               confirm_s: float = PIR_CONFIRM_S, hold_s: float = PIR_HOLD_S) -> tuple[bool, float, float]:
    """Require PIR to stay high for confirm_s before flipping present True (filters walk-by blips on fixed PIRs)."""
    if active_now:
        high_s += dt
        if was_present or round(high_s, 3) >= confirm_s:
            last_seen = now
    else:
        high_s = 0.0
    return (now - last_seen) < hold_s, high_s, last_seen


def camera_should_wake(present: bool, waiting: set[int], paused: bool, session_done: bool,
                       capturing: bool = False) -> bool:
    return True if capturing else (present and bool(waiting) and not paused and not session_done)


def fill_light_should_be_on(awake: bool, lux: float | None, was_on: bool) -> bool:
    """Turn fill-light relay ON when camera wakes in the dark; latch ON until camera sleeps (prevents BH1750 strobe)."""
    return awake and (was_on or (lux is not None and lux < LUX_DARK))


def focus_too_close(diopters: float | None, max_diopters: float = MAX_LENS_DIOPTERS) -> bool:
    """True when IMX708 autofocus reports subject closer than 1/max_diopters m (blocks full-frame phone replay)."""
    return max_diopters > 0 and diopters is not None and diopters > max_diopters


def tof_too_close(dist_mm: int | None, min_mm: int = TOF_MIN_MM) -> bool:
    """True when VL53L0X reports subject closer than min_mm (blocks close-up full-frame phone replay)."""
    return min_mm > 0 and dist_mm is not None and dist_mm < min_mm


def parse_tof_frame(raw: bytes, min_sig: float = TOF_MIN_SIG) -> int | None:
    """Decode 12-byte VL53L0X 0x14 block; reject bad status, out-of-range, and weak-signal ambient noise."""
    status = (raw[0] & 0x78) >> 3
    sig_mcps = struct.unpack(">H", raw[8:10])[0] / 128.0
    dist_mm = struct.unpack(">H", raw[10:12])[0]
    return dist_mm if (status == 11 and 20 < dist_mm < 8000 and sig_mcps >= min_sig) else None


def motion_alert_due(active: list[tuple[float, float]], now: float, lux: float | None,
                     alerted_this_visit: bool, last_alert: float) -> bool:
    if lux is None or lux >= LUX_DARK or alerted_this_visit or now - last_alert < MOTION_ALERT_COOLDOWN_S:
        return False
    return round(sum(dt for t, dt in active if t > now - MOTION_WINDOW_S), 3) >= MOTION_CONFIRM_S


# ---- devices ----------------------------------------------------------------
class MatrixDisplay:
    """MAX7219 8x8 SPI matrix with smooth multi-frame animations + brightness transitions (matrix_frames.json)."""
    _BG_STATES = {"clear", "idle", "motion", "empty", "face", "looking", "offline"}

    def __init__(self, xfer, brightness: int = MATRIX_BRIGHTNESS, *, animate: bool = False):
        self._xfer, self._brightness = xfer, max(1, min(15, brightness))
        self._lock, self._wake = threading.Lock(), threading.Event()
        self.current, self.hold_until = "idle", 0.0
        self.rows: tuple[int, ...] = _BLANK
        self._seq: list[tuple[int, ...]] = [self.rows]
        self._dims: list[float] = [1.0]
        self._ms, self._loop, self._intro_len, self._idx = 85, True, 0, 0
        for reg, val in ((0x09, 0x00), (0x0A, self._brightness), (0x0B, 0x07), (0x0C, 0x01), (0x0F, 0x00)):
            self._send(reg, val)
        self.show("idle")
        if animate:
            threading.Thread(target=self._play_loop, daemon=True, name="max7219").start()

    def _send(self, reg: int, val: int):
        try:
            self._xfer([reg, val])
        except OSError:
            pass

    def _draw(self, rows: tuple[int, ...], dim: float):
        if dim < 0.05:
            rows = _BLANK
        self._send(0x0A, max(0, min(15, round(min(dim, 1.0) * self._brightness))))
        for i, row in enumerate(rows, start=1):
            self._send(i, row)
        self.rows = rows

    def show(self, icon: str, hold_s: float = 0.0, now: float | None = None):
        now = time.monotonic() if now is None else now
        with self._lock:
            if hold_s == 0.0 and now < self.hold_until and icon in self._BG_STATES:
                return
            if hold_s > 0:
                self.hold_until = now + hold_s
            if icon == self.current and hold_s == 0.0:
                return
            self.current = icon
            key = icon if icon in MATRIX_ANIMS else MATRIX_ALIASES.get(icon, icon)
            if anim := MATRIX_ANIMS.get(key):
                raw = anim.get("intro", []) + anim["frames"]
                self._seq = [unpack_rows(f) for f in raw]
                self._dims = anim.get("dim") or [1.0]
                self._ms, self._loop, self._intro_len, self._idx = anim["ms"], anim["loop"], len(anim.get("intro", [])), 0
            else:
                self._seq, self._dims, self._ms, self._loop, self._intro_len, self._idx = (
                    [unpack_rows(MATRIX_ICONS.get(icon, 0))], [1.0], 500, True, 0, 0
                )
            self._draw(self._seq[0], self._dims[0])
            self._wake.set()

    def show_countdown(self, remaining_s: float, total_s: float, now: float | None = None):
        """Live disappearing-lock countdown synced to remaining lockout seconds, then 3..2..1."""
        now = time.monotonic() if now is None else now
        with self._lock:
            if now < self.hold_until:
                return
            if remaining_s <= 3.0:
                sec = max(1, min(3, math.ceil(remaining_s)))
                tag = f"lockout_{sec}"
                if tag == self.current:
                    return
                self.current = tag
                glyph = {3: MATRIX_ICONS["digit_3"], 2: MATRIX_ICONS["slot_2"], 1: MATRIX_ICONS["slot_1"]}[sec]
                self._seq = [unpack_rows(glyph)] * 5
                self._dims = [1.0, 0.9, 0.7, 0.45, 0.25]
                self._ms, self._loop, self._intro_len, self._idx = 180, False, 0, 0
            else:
                frac = max(0.0, min(1.0, (remaining_s - 3.0) / max(1.0, total_s - 3.0)))
                kept = max(1, min(7, math.ceil(frac * 7)))  # padlock occupies rows 0..6
                tag = f"lockout_r{kept}"
                if tag == self.current:
                    return
                self.current = tag
                lock_raw = MATRIX_ICONS["lock"].to_bytes(8, "big")
                cut = 7 - kept
                full = int.from_bytes(bytes(0 if i < cut else lock_raw[i] for i in range(8)), "big")
                melt = int.from_bytes(bytes(0 if i <= cut else lock_raw[i] for i in range(8)), "big")
                self._seq = [unpack_rows(full), unpack_rows(melt)]
                self._dims = [1.0, 0.7]
                self._ms, self._loop, self._intro_len, self._idx = 260, True, 0, 0
            self._draw(self._seq[0], self._dims[0])
            self._wake.set()

    def _play_loop(self):
        while True:
            with self._lock:
                ms = self._ms
            if self._wake.wait(timeout=ms / 1000.0):
                self._wake.clear()
                continue
            with self._lock:
                if len(self._seq) <= 1:
                    continue
                nxt = self._idx + 1
                if nxt >= len(self._seq):
                    if not self._loop:
                        continue
                    nxt = self._intro_len
                self._idx = nxt
                self._draw(self._seq[nxt], self._dims[nxt % len(self._dims)])


def open_matrix() -> MatrixDisplay | None:
    if not MATRIX_SPI:
        return log.info("MATRIX_SPI empty: no MAX7219 LED matrix wired")
    import spidev
    bus, dev = (int(x) for x in MATRIX_SPI.split(":")) if ":" in MATRIX_SPI else (0, 0)
    spi = spidev.SpiDev(); spi.open(bus, dev); spi.max_speed_hz = 1_000_000
    return MatrixDisplay(spi.xfer2, animate=True)


def tilt_angle_deg(g_now: tuple[float, float, float], g_base: tuple[float, float, float]) -> float:
    na, nb = math.hypot(*g_now), math.hypot(*g_base)
    if na < 1e-6 or nb < 1e-6:
        return 0.0
    cos_a = max(-1.0, min(1.0, math.sumprod(g_now, g_base) / (na * nb)))
    return round(math.degrees(math.acos(cos_a)), 1)


def is_shake(g_now: tuple[float, float, float], shake_g: float = SHAKE_G, ref_g: float = 1.0) -> bool:
    return abs(math.hypot(*g_now) - ref_g) >= shake_g


class ImuSensor:
    """MPU6050 IMU attached to RPi I2C bus 1 (protocol.md §2.3, §2.4)."""

    def __init__(self, read_accel, baseline_file: Path = IMU_BASELINE_FILE):
        self._read, self.baseline_file = read_accel, baseline_file
        self._lock = threading.Lock()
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
        readings = []
        for _ in range(max(1, samples)):
            try:
                with self._lock:
                    g = self._read()
                if g != (0.0, 0.0, 0.0):
                    readings.append(g)
            except OSError:
                time.sleep(0.05)
            else:
                if samples > 1:
                    time.sleep(0.02)
        if not readings:
            raise OSError("MPU6050 returned no valid samples — check I2C/VCC wiring")
        self._save(tuple(round(sum(col) / len(readings), 4) for col in zip(*readings)))
        return self.baseline

    def sample(self, now: float | None = None) -> tuple[float, bool] | None:
        now = time.monotonic() if now is None else now
        if now < self.next_retry:
            return None
        try:
            with self._lock:
                g = self._read()
        except OSError:
            log.warning("MPU6050 read failed; retrying in 2 s")
            self.next_retry = now + 2.0
            return None
        if g == (0.0, 0.0, 0.0):
            log.warning("MPU6050 returned (0,0,0) (asleep/brownout); retrying in 2 s")
            self.next_retry = now + 2.0
            return None
        if self.baseline is None:
            self._save(g)
        if is_shake(g, ref_g=math.hypot(*self.baseline) or 1.0):
            self.last_shake_at = now
        return tilt_angle_deg(g, self.baseline), (now - self.last_shake_at) <= 1.0


def open_imu() -> ImuSensor | None:
    if not IMU_I2C_ADDR:
        return log.info("IMU_I2C_ADDR empty: no MPU6050 wired")
    from smbus2 import SMBus
    addr, bus = int(IMU_I2C_ADDR, 0), SMBus(1)

    def wake():
        # Accel-only (~0.5 mA vs 3.9 mA with gyros): avoids brownout reset on 3.3V-fed GY-521 LDOs.
        bus.write_byte_data(addr, 0x6C, 0x07)   # gyros in standby (XG/YG/ZG off)
        bus.write_byte_data(addr, 0x6B, 0x08)   # wake accel on 8 MHz osc, temp sensor off
        time.sleep(0.05)                        # wait for MEMS oscillator startup

    def read() -> tuple[float, float, float]:
        g = tuple(v / 16384.0 for v in struct.unpack(">hhh", bytes(bus.read_i2c_block_data(addr, 0x3B, 6))))
        if g == (0.0, 0.0, 0.0) and (bus.read_byte_data(addr, 0x6B) & 0x40):
            log.warning("MPU6050 reset to sleep (0x6B=0x40); re-waking in accel-only mode")
            wake()
            g = tuple(v / 16384.0 for v in struct.unpack(">hhh", bytes(bus.read_i2c_block_data(addr, 0x3B, 6))))
        return g

    try:
        wake()
    except OSError as err:
        log.warning("MPU6050 initial wake failed (%s); will auto-wake on next read", err)
    return ImuSensor(read)


def open_pir():
    if not PIR_PIN:
        return log.info("PIR_PIN empty: no PIR presence sensor wired")
    try:
        from gpiozero import DigitalInputDevice
        return DigitalInputDevice(int(PIR_PIN))
    except Exception as err:
        return log.warning("PIR_PIN %s busy or unavailable (%s): continuing without PIR", PIR_PIN, err)


def open_tof():
    """VL53L0X I2C ToF distance sensor in continuous mode using pure smbus2 (zero extra deps)."""
    if not TOF_I2C_ADDR:
        return log.info("TOF_I2C_ADDR empty: no VL53L0X ToF sensor wired")
    from smbus2 import SMBus
    addr, bus, awake = int(TOF_I2C_ADDR, 0), SMBus(1), [False]

    def wake():
        bus.write_byte_data(addr, 0x88, 0x00)
        bus.write_byte_data(addr, 0x80, 0x01); bus.write_byte_data(addr, 0xFF, 0x01); bus.write_byte_data(addr, 0x00, 0x00)
        stop_var = bus.read_byte_data(addr, 0x91)
        bus.write_byte_data(addr, 0x00, 0x01); bus.write_byte_data(addr, 0xFF, 0x00); bus.write_byte_data(addr, 0x80, 0x00)
        bus.write_byte_data(addr, 0x80, 0x01); bus.write_byte_data(addr, 0xFF, 0x01); bus.write_byte_data(addr, 0x00, 0x00)
        bus.write_byte_data(addr, 0x91, stop_var)
        bus.write_byte_data(addr, 0x00, 0x01); bus.write_byte_data(addr, 0xFF, 0x00); bus.write_byte_data(addr, 0x80, 0x00)
        bus.write_byte_data(addr, 0x00, 0x02)  # continuous back-to-back ranging
        time.sleep(0.05)
        awake[0] = True

    def read() -> int | None:
        try:
            if not awake[0]:
                wake()
            raw = bytes(bus.read_i2c_block_data(addr, 0x14, 12))
            if raw[0] == 0:
                wake()                          # recover if VL53L0X reset to standby
                raw = bytes(bus.read_i2c_block_data(addr, 0x14, 12))
            return parse_tof_frame(raw)
        except OSError:
            awake[0] = False
            raise

    try:
        wake()
    except OSError as err:
        log.warning("VL53L0X initial wake failed (%s); will auto-wake on next read", err)
    return read


def open_fill_led():
    if not LIGHT_LED_PIN:
        return log.info("LIGHT_LED_PIN empty: no camera fill-light relay wired")
    try:
        from gpiozero import OutputDevice
        return OutputDevice(int(LIGHT_LED_PIN), active_high=LIGHT_LED_ACTIVE_HIGH, initial_value=False)
    except Exception as err:
        return log.warning("LIGHT_LED_PIN %s busy or unavailable (%s): continuing without fill light", LIGHT_LED_PIN, err)


def open_light():
    if not LIGHT_I2C_ADDR:
        return log.info("LIGHT_I2C_ADDR empty: no light sensor, gateway/light and after-hours alert are off")
    from smbus2 import SMBus, i2c_msg
    addr, bus, awake = int(LIGHT_I2C_ADDR, 0), SMBus(1), [False]

    def wake():
        bus.write_byte(addr, 0x10)          # Continuous H-Res Mode (1 lx)
        time.sleep(0.18)                    # BH1750 first high-res integration (~120-180 ms)
        awake[0] = True

    def raw_read() -> tuple[int, int]:
        msg = i2c_msg.read(addr, 2)
        bus.i2c_rdwr(msg)
        return tuple(msg)

    def read() -> float:
        try:
            if not awake[0]:
                wake()
            hi, lo = raw_read()
            if hi == 0 and lo == 0:
                wake()                      # recover if BH1750 reset into Power-Down mode
                hi, lo = raw_read()
            return (hi << 8 | lo) / 1.2
        except OSError:
            awake[0] = False
            raise

    try:
        wake()
    except OSError as err:
        log.warning("BH1750 initial wake failed (%s); will auto-wake on next read", err)
    return read


def _rotate_jpeg(jpg: bytes, deg: int) -> bytes:
    if deg not in (90, 180, 270):
        return jpg
    import cv2, numpy as np
    img = cv2.imdecode(np.frombuffer(jpg, dtype=np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        return jpg
    code = {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_COUNTERCLOCKWISE}[deg]
    ok, buf = cv2.imencode(".jpg", cv2.rotate(img, code), [int(cv2.IMWRITE_JPEG_QUALITY), 90])
    return buf.tobytes() if ok else jpg


def open_camera():
    """Open the Raspberry Pi Camera Module via Picamera2."""
    from picamera2 import Picamera2
    b64 = lambda jpg: base64.b64encode(_rotate_jpeg(jpg, CAMERA_ROTATE)).decode()
    cam = Picamera2()
    cam.configure(cam.create_still_configuration(main={"size": (1280, 720)}))
    cam.start()
    time.sleep(0.3)                         # let AE/AWB settle before AF & first frame
    try:
        cam.set_controls({"AfMode": 1, "AfSpeed": 1})
        cam.autofocus_cycle()               # actively focus IMX708 before first shot
        cam.set_controls({"AfMode": 2, "AfSpeed": 1})
    except Exception:
        pass                                # fixed-focus camera modules have no AF

    def grab():
        global LAST_LENS_DIOPTERS
        buf = io.BytesIO()
        cam.capture_file(buf, format="jpeg")
        try:
            lp = cam.capture_metadata().get("LensPosition")
            LAST_LENS_DIOPTERS = round(float(lp), 2) if lp is not None else None
        except Exception:
            LAST_LENS_DIOPTERS = None
        return b64(buf.getvalue())

    def close():
        global LAST_LENS_DIOPTERS
        LAST_LENS_DIOPTERS = None
        for fn in (cam.stop, cam.close):
            try:
                fn()
            except Exception:
                pass
    return grab, close
