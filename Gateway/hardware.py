"""Locker-side hardware for the gateway: PIR presence sensor, BH1750 light sensor, camera.
Pins and the I2C address are not decided yet. Each part is off while its setting is empty, so this also runs
on a laptop with nothing wired. Hardware libraries are imported only when a part is turned on.

Publishes locker/gateway/presence {"present"} on change and locker/gateway/light {"lux"} (QoS 0).
Wakes the camera only when someone is there AND parcels are waiting, and feeds frames to Gateway.attempt().
The office is closed when it's dark, so motion in the dark raises locker/alert/after_hours_motion (QoS 1)."""
import asyncio
import base64
import io
import logging
import math
import os
import time
from collections import deque

import aiomqtt

e = os.environ.get
PIR_PIN = e("PIR_PIN", "")                    # BCM number
PIR_HOLD_S = float(e("PIR_HOLD_S", "5"))      # still "present" this long after the PIR goes low
LIGHT_I2C_ADDR = e("LIGHT_I2C_ADDR", "")      # BH1750: 0x23, or 0x5C with its ADDR pin high
LIGHT_EVERY_S = float(e("LIGHT_EVERY_S", "5"))
LUX_DARK = float(e("LUX_DARK", "50"))         # below this the office counts as closed; tune on site
# Motion in the dark: PIR active this many seconds within the window. Many PIR modules hold their output high
# for 2-3 s after a single trigger, so a glitch stays under MOTION_CONFIRM_S and a moving person goes over it.
MOTION_CONFIRM_S = float(e("MOTION_CONFIRM_S", "3"))
MOTION_WINDOW_S = float(e("MOTION_WINDOW_S", "10"))
MOTION_ALERT_COOLDOWN_S = float(e("MOTION_ALERT_COOLDOWN_S", "300"))
CAMERA = e("CAMERA", "")                      # picamera2 | usb | empty = off
TICK_S = 0.2

log = logging.getLogger("hardware")


# ---- pure decisions (tested in tests/test_hardware.py) ----------------------
def camera_should_wake(present: bool, waiting: set[int], paused: bool, session_done: bool) -> bool:
    """Wake only for a person when parcels wait, not during the 30 s pause, and not again for the same visit."""
    return present and bool(waiting) and not paused and not session_done


def motion_alert_due(active: list[tuple[float, float]], now: float, lux: float | None,
                     alerted_this_visit: bool, last_alert: float) -> bool:
    """`active` holds (tick time, seconds it covered) for ticks with the PIR high. Alert when it's dark, the PIR
    was high MOTION_CONFIRM_S of the last MOTION_WINDOW_S, once per visit and not within the cooldown.
    No light sensor = never: without it every motion would alert."""
    if lux is None or lux >= LUX_DARK or alerted_this_visit or now - last_alert < MOTION_ALERT_COOLDOWN_S:
        return False
    return round(sum(dt for t, dt in active if t > now - MOTION_WINDOW_S), 3) >= MOTION_CONFIRM_S


# ---- devices: each open_* returns None when its setting is empty ------------
def open_pir():
    if not PIR_PIN:
        return log.info("PIR_PIN empty: no presence sensor, camera never wakes")
    from gpiozero import DigitalInputDevice
    return DigitalInputDevice(int(PIR_PIN))      # PIR output is push-pull, active high


def open_light():
    if not LIGHT_I2C_ADDR:
        return log.info("LIGHT_I2C_ADDR empty: no light sensor, gateway/light and the after-hours alert are off")
    from smbus2 import SMBus, i2c_msg
    addr, bus = int(LIGHT_I2C_ADDR, 0), SMBus(1)
    bus.write_byte(addr, 0x10)                   # continuous high-res mode, ~120 ms per reading

    def read() -> float:
        msg = i2c_msg.read(addr, 2)
        bus.i2c_rdwr(msg)
        hi, lo = list(msg)
        return (hi << 8 | lo) / 1.2              # BH1750 datasheet: counts / 1.2 = lux
    return read


def open_camera():
    """Returns (grab, close); grab() gives one JPEG frame as base64, or None."""
    b64 = lambda jpg: base64.b64encode(jpg).decode()
    if CAMERA == "picamera2":
        from picamera2 import Picamera2
        cam = Picamera2()
        cam.configure(cam.create_still_configuration(main={"size": (1280, 720)}))
        cam.start()

        def grab():
            buf = io.BytesIO()
            cam.capture_file(buf, format="jpeg")
            return b64(buf.getvalue())
        return grab, cam.close
    if CAMERA == "usb":
        import cv2                               # apt install python3-opencv
        cap = cv2.VideoCapture(0)                # ponytail: first USB camera only, add CAMERA_INDEX if there are two

        def grab():
            ok, img = cap.read()
            return b64(cv2.imencode(".jpg", img)[1].tobytes()) if ok else None
        return grab, cap.release
    raise ValueError(f"CAMERA must be picamera2 or usb, not {CAMERA!r}")


# ---- loop -------------------------------------------------------------------
async def send(gw, sub: str, payload: dict):
    if gw.client:                                # sensor readings are QoS 0: drop them while offline
        try:
            await gw.pub(f"locker/gateway/{sub}", payload, qos=0)
        except aiomqtt.MqttError:
            pass


async def sense_loop(gw):
    pir, light = open_pir(), open_light()
    if not CAMERA:
        log.info("CAMERA empty: no camera, face pickup off")
    present, last_seen, session_done = False, -math.inf, False
    lux, next_light, cam = None, 0.0, None
    active, prev, alerted, last_alert = deque(), time.monotonic(), False, -math.inf   # after-hours motion
    while True:
        try:
            now = time.monotonic()
            dt, prev = min(now - prev, 1.0), now   # ponytail: a stalled tick counts as at most 1 s of motion
            if pir and pir.is_active:
                last_seen = now
                active.append((now, dt))
            while active and active[0][0] <= now - MOTION_WINDOW_S:
                active.popleft()
            if (now - last_seen < PIR_HOLD_S) != present:
                present = not present
                session_done = session_done and present   # walking away ends the visit
                alerted = alerted and present
                await send(gw, "presence", {"present": present})

            awake = camera_should_wake(present, gw.waiting, now < gw.paused_until, session_done) and bool(CAMERA)
            if awake and cam is None:
                cam = await asyncio.to_thread(open_camera)
            elif not awake and cam:
                cam[1]()
                cam = None

            if light and now >= next_light:
                lux = await asyncio.to_thread(light)
                next_light = now + LIGHT_EVERY_S
                await send(gw, "light", {"lux": round(lux, 1)})

            if gw.client and motion_alert_due(active, now, lux, alerted, last_alert):
                await gw.pub("locker/alert/after_hours_motion", {
                    "type": "after_hours_motion", "door": None,
                    "detail": f"motion for {MOTION_CONFIRM_S:g} s in the dark ({lux:.0f} lux)"})
                alerted, last_alert = True, now

            if cam and gw.client:
                # ponytail: no face detector here; embed() returns None for frames without a face.
                # A cheap detector (e.g. a Haar cascade) before attempt() would save the model's CPU.
                frame = await asyncio.to_thread(cam[0])
                if frame and await gw.attempt(frame):
                    session_done = True          # final: done until the person leaves and comes back
        except aiomqtt.MqttError:
            pass                                 # gw.run() reconnects; try again next tick
        except Exception:
            log.exception("hardware tick failed")
            await asyncio.sleep(1)
        await asyncio.sleep(TICK_S)
