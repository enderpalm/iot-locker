"""RPi-attached hardware: PIR, BH1750 light sensor, MPU6050 IMU, MAX7219 8x8 matrix, and Pi Camera (picamera2).
Pure hardware drivers & decisions (no MQTT). Hardware libraries are imported lazily inside open_*()."""
import base64, io, json, logging, math, os, struct, time
from pathlib import Path

e = os.environ.get
PIR_PIN, PIR_HOLD_S = e("PIR_PIN", ""), float(e("PIR_HOLD_S", "5"))
LIGHT_I2C_ADDR, LIGHT_EVERY_S, LUX_DARK = e("LIGHT_I2C_ADDR", ""), float(e("LIGHT_EVERY_S", "5")), float(e("LUX_DARK", "50"))
IMU_I2C_ADDR, IMU_BASELINE_FILE = e("IMU_I2C_ADDR", ""), Path(e("IMU_BASELINE_FILE", "imu_baseline.json"))
SHAKE_G = float(e("SHAKE_G", "0.5"))
MOTION_CONFIRM_S, MOTION_WINDOW_S = float(e("MOTION_CONFIRM_S", "3")), float(e("MOTION_WINDOW_S", "10"))
MOTION_ALERT_COOLDOWN_S = float(e("MOTION_ALERT_COOLDOWN_S", "300"))
CAMERA, CAMERA_ROTATE = e("CAMERA", ""), int(e("CAMERA_ROTATE", "0"))
MATRIX_SPI, MATRIX_BRIGHTNESS = e("MATRIX_SPI", ""), int(e("MATRIX_BRIGHTNESS", "3"))
TICK_S = 0.2

log = logging.getLogger("hardware")

MATRIX_ICONS = {
    "clear":  (0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00),
    "face":   (0x3C, 0x42, 0xA5, 0x81, 0xA5, 0x99, 0x42, 0x3C),
    "check":  (0x00, 0x01, 0x03, 0x86, 0xCC, 0x78, 0x30, 0x00),
    "cross":  (0x81, 0x42, 0x24, 0x18, 0x18, 0x24, 0x42, 0x81),
    "slot_1": (0x18, 0x38, 0x18, 0x18, 0x18, 0x18, 0x7E, 0x00),
    "slot_2": (0x3C, 0x66, 0x06, 0x1C, 0x30, 0x60, 0x7E, 0x00),
}


# ---- pure decisions (tested in tests/test_hardware.py) ----------------------
def camera_should_wake(present: bool, waiting: set[int], paused: bool, session_done: bool,
                       capturing: bool = False) -> bool:
    return True if capturing else (present and bool(waiting) and not paused and not session_done)


def motion_alert_due(active: list[tuple[float, float]], now: float, lux: float | None,
                     alerted_this_visit: bool, last_alert: float) -> bool:
    if lux is None or lux >= LUX_DARK or alerted_this_visit or now - last_alert < MOTION_ALERT_COOLDOWN_S:
        return False
    return round(sum(dt for t, dt in active if t > now - MOTION_WINDOW_S), 3) >= MOTION_CONFIRM_S


# ---- devices ----------------------------------------------------------------
class MatrixDisplay:
    def __init__(self, xfer, brightness: int = MATRIX_BRIGHTNESS):
        self._xfer, self.current, self.hold_until = xfer, "clear", 0.0
        for reg, val in ((0x09, 0x00), (0x0A, max(0, min(15, brightness))), (0x0B, 0x07), (0x0C, 0x01), (0x0F, 0x00)):
            self._send(reg, val)
        self.show("clear")

    def _send(self, reg: int, val: int):
        try:
            self._xfer([reg, val])
        except OSError:
            pass

    def show(self, icon: str, hold_s: float = 0.0, now: float | None = None):
        now = time.monotonic() if now is None else now
        if hold_s == 0.0 and now < self.hold_until and icon in ("clear", "face"):
            return
        for i, row in enumerate(MATRIX_ICONS.get(icon, MATRIX_ICONS["clear"]), start=1):
            self._send(i, row)
        self.current = icon
        if hold_s > 0:
            self.hold_until = now + hold_s


def open_matrix() -> MatrixDisplay | None:
    if not MATRIX_SPI:
        return log.info("MATRIX_SPI empty: no MAX7219 LED matrix wired")
    import spidev
    bus, dev = (int(x) for x in MATRIX_SPI.split(":")) if ":" in MATRIX_SPI else (0, 0)
    spi = spidev.SpiDev(); spi.open(bus, dev); spi.max_speed_hz = 1_000_000
    return MatrixDisplay(spi.xfer2)


def tilt_angle_deg(g_now: tuple[float, float, float], g_base: tuple[float, float, float]) -> float:
    na, nb = math.hypot(*g_now), math.hypot(*g_base)
    if na < 1e-6 or nb < 1e-6:
        return 0.0
    cos_a = max(-1.0, min(1.0, math.sumprod(g_now, g_base) / (na * nb)))
    return round(math.degrees(math.acos(cos_a)), 1)


def is_shake(g_now: tuple[float, float, float], shake_g: float = SHAKE_G) -> bool:
    return abs(math.hypot(*g_now) - 1.0) >= shake_g


class ImuSensor:
    """MPU6050 IMU attached to RPi I2C bus 1 (protocol.md §2.3, §2.4)."""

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


def open_pir():
    if not PIR_PIN:
        return log.info("PIR_PIN empty: no presence sensor, camera never wakes")
    try:
        from gpiozero import DigitalInputDevice
        return DigitalInputDevice(int(PIR_PIN))
    except Exception as err:
        return log.warning("PIR_PIN %s busy or unavailable (%s): continuing without PIR", PIR_PIN, err)


def open_light():
    if not LIGHT_I2C_ADDR:
        return log.info("LIGHT_I2C_ADDR empty: no light sensor, gateway/light and after-hours alert are off")
    from smbus2 import SMBus, i2c_msg
    addr, bus = int(LIGHT_I2C_ADDR, 0), SMBus(1)
    bus.write_byte(addr, 0x10)
    time.sleep(0.18)                        # BH1750 first high-res integration (~120-180 ms)

    def read() -> float:
        msg = i2c_msg.read(addr, 2)
        bus.i2c_rdwr(msg)
        hi, lo = list(msg)
        return (hi << 8 | lo) / 1.2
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
        buf = io.BytesIO()
        cam.capture_file(buf, format="jpeg")
        return b64(buf.getvalue())

    def close():
        for fn in (cam.stop, cam.close):
            try:
                fn()
            except Exception:
                pass
    return grab, close
