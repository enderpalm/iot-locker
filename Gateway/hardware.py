"""Locker-side hardware: PIR presence sensor, BH1750 light sensor, MAX7219 8x8 LED matrix, and camera.
Each part is off while its setting is empty. Hardware libraries are imported lazily inside open_*()."""
import asyncio, base64, io, logging, math, os, time
from collections import deque

try:
    import aiomqtt
    MqttError = aiomqtt.MqttError
except ImportError:  # pragma: no cover
    aiomqtt, MqttError = None, type("MqttError", (Exception,), {})

e = os.environ.get
PIR_PIN, PIR_HOLD_S = e("PIR_PIN", ""), float(e("PIR_HOLD_S", "5"))
LIGHT_I2C_ADDR, LIGHT_EVERY_S, LUX_DARK = e("LIGHT_I2C_ADDR", ""), float(e("LIGHT_EVERY_S", "5")), float(e("LUX_DARK", "50"))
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
    if MATRIX_SPI == "fake":
        return MatrixDisplay(lambda _b: None)
    import spidev
    bus, dev = (int(x) for x in MATRIX_SPI.split(":")) if ":" in MATRIX_SPI else (0, 0)
    spi = spidev.SpiDev(); spi.open(bus, dev); spi.max_speed_hz = 1_000_000
    return MatrixDisplay(spi.xfer2)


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
    b64 = lambda jpg: base64.b64encode(_rotate_jpeg(jpg, CAMERA_ROTATE)).decode()
    if CAMERA == "picamera2":
        from picamera2 import Picamera2
        cam = Picamera2()
        cam.configure(cam.create_still_configuration(main={"size": (1280, 720)}))
        cam.start()
        time.sleep(0.3)                     # let AE/AWB settle before AF & first frame
        try:
            cam.set_controls({"AfMode": 1, "AfSpeed": 1})
            cam.autofocus_cycle()           # actively focus IMX708 before first shot
            cam.set_controls({"AfMode": 2, "AfSpeed": 1})
        except Exception:
            pass                            # fixed-focus camera modules have no AF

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
    if CAMERA == "usb":
        import cv2
        cap = cv2.VideoCapture(0)
        return (lambda: b64(cv2.imencode(".jpg", img)[1].tobytes()) if (res := cap.read())[0] and (img := res[1]) is not None else None), cap.release
    raise ValueError(f"CAMERA must be picamera2 or usb, not {CAMERA!r}")


# ---- loop -------------------------------------------------------------------
async def send(gw, sub: str, payload: dict):
    if gw.client:
        try:
            await gw.pub(f"locker/gateway/{sub}", payload, qos=0)
        except MqttError:
            pass


async def sense_loop(gw):
    pir, light = open_pir(), open_light()
    if getattr(gw, "matrix", None) is None:
        gw.matrix = open_matrix()
    if not CAMERA:
        log.info("CAMERA empty: no camera, face pickup off")
    present, last_seen, session_done = False, -math.inf, False
    lux, next_light, light_retry_at, cam = None, 0.0, 0.0, None
    active, prev, alerted, last_alert = deque(), time.monotonic(), False, -math.inf
    while True:
        try:
            now = time.monotonic()
            dt, prev = min(now - prev, 1.0), now
            if pir and pir.is_active:
                last_seen = now
                active.append((now, dt))
            while active and active[0][0] <= now - MOTION_WINDOW_S:
                active.popleft()
            if (now - last_seen < PIR_HOLD_S) != present:
                present = not present
                gw.present = present
                session_done, alerted = session_done and present, alerted and present
                await send(gw, "presence", {"present": present})

            capturing = getattr(gw, "capturing", False)
            awake = camera_should_wake(present, gw.waiting, now < gw.paused_until, session_done, capturing) and bool(CAMERA)
            cam_lock = getattr(gw, "cam_lock", None)
            if awake and cam is None:
                try:
                    if cam_lock:
                        async with cam_lock:
                            cam, gw.camera_ok = await asyncio.to_thread(open_camera), True
                            gw.cam = cam
                    else:
                        cam, gw.camera_ok = await asyncio.to_thread(open_camera), True
                except Exception:
                    log.warning("camera open failed; marking camera down")
                    cam, gw.camera_ok = None, False
            elif not awake and cam:
                if cam_lock:
                    async with cam_lock:
                        cam[1](); cam = None; gw.cam = None
                else:
                    cam[1](); cam = None

            if gw.matrix:
                gw.matrix.show("face" if awake else "clear", now=now)

            if light and now >= max(next_light, light_retry_at):
                try:
                    lux = await asyncio.to_thread(light)
                    gw.lux, gw.lux_dark, next_light = lux, LUX_DARK, now + LIGHT_EVERY_S
                    await send(gw, "light", {"lux": round(lux, 1)})
                except OSError:
                    log.warning("BH1750 read failed; retrying in 10 s")
                    light_retry_at, lux, gw.lux = now + 10.0, None, None

            if gw.client and motion_alert_due(active, now, lux, alerted, last_alert):
                await gw.pub("locker/alert/after_hours_motion", {
                    "type": "after_hours_motion", "door": None,
                    "detail": f"motion for {MOTION_CONFIRM_S:g} s in the dark ({lux:.0f} lux)"})
                alerted, last_alert = True, now

            if cam and gw.client and not capturing:
                if cam_lock:
                    async with cam_lock:
                        frame = await asyncio.to_thread(cam[0]) if cam else None
                else:
                    frame = await asyncio.to_thread(cam[0])
                if frame and await gw.attempt(frame):
                    session_done = True
        except MqttError:
            pass
        except Exception:
            log.exception("hardware tick failed")
            await asyncio.sleep(1)
        await asyncio.sleep(TICK_S)
