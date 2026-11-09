"""Locker-side hardware for the gateway: PIR presence sensor, BH1750 light sensor, face-lighting LED, camera.
Pins and the I2C address are not decided yet. Each part is off while its setting is empty, so this also runs
on a laptop with nothing wired. Hardware libraries are imported only when a part is turned on.

Publishes locker/gateway/presence {"present"} on change and locker/gateway/light {"lux", "led_on"} (QoS 0).
Wakes the camera only when someone is there AND parcels are waiting, and feeds frames to Gateway.attempt()."""
import asyncio
import base64
import io
import logging
import math
import os
import time

import aiomqtt

e = os.environ.get
PIR_PIN = e("PIR_PIN", "")                    # BCM number
PIR_HOLD_S = float(e("PIR_HOLD_S", "5"))      # still "present" this long after the PIR goes low
LIGHT_I2C_ADDR = e("LIGHT_I2C_ADDR", "")      # BH1750: 0x23, or 0x5C with its ADDR pin high
LIGHT_EVERY_S = float(e("LIGHT_EVERY_S", "5"))
LUX_DARK = float(e("LUX_DARK", "50"))         # below this the LED lights the face; tune on site
LED_PIN = e("LED_PIN", "")                    # BCM number, drives the MOSFET gate
LED_LEVEL = float(e("LED_LEVEL", "1.0"))      # PWM duty 0..1
CAMERA = e("CAMERA", "")                      # picamera2 | usb | empty = off
TICK_S = 0.2

log = logging.getLogger("hardware")


# ---- pure decisions (tested in tests/test_hardware.py) ----------------------
def camera_should_wake(present: bool, waiting: set[int], paused: bool, session_done: bool) -> bool:
    """Wake only for a person when parcels wait, not during the 30 s pause, and not again for the same visit."""
    return present and bool(waiting) and not paused and not session_done


def led_should_be_on(camera_awake: bool, lux: float | None, dark_below: float) -> bool:
    """LED only while the camera is awake and it's dark. No light sensor: light the face anyway."""
    return camera_awake and (lux is None or lux < dark_below)


# ---- devices: each open_* returns None when its setting is empty ------------
def open_pir():
    if not PIR_PIN:
        return log.info("PIR_PIN empty: no presence sensor, camera never wakes")
    from gpiozero import DigitalInputDevice
    return DigitalInputDevice(int(PIR_PIN))      # PIR output is push-pull, active high


def open_led():
    if not LED_PIN:
        return log.info("LED_PIN empty: no face LED")
    from gpiozero import PWMLED
    return PWMLED(int(LED_PIN))


def open_light():
    if not LIGHT_I2C_ADDR:
        return log.info("LIGHT_I2C_ADDR empty: no light sensor, gateway/light not sent")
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
    pir, led, light = open_pir(), open_led(), open_light()
    if not CAMERA:
        log.info("CAMERA empty: no camera, face pickup off")
    present, last_seen, session_done = False, -math.inf, False
    lux, next_light, cam, led_on = None, 0.0, None, False
    while True:
        try:
            now = time.monotonic()
            if pir and pir.is_active:
                last_seen = now
            if (now - last_seen < PIR_HOLD_S) != present:
                present = not present
                session_done = session_done and present   # walking away ends the visit
                await send(gw, "presence", {"present": present})

            awake = camera_should_wake(present, gw.waiting, now < gw.paused_until, session_done) and bool(CAMERA)
            if awake and cam is None:
                cam = await asyncio.to_thread(open_camera)
            elif not awake and cam:
                cam[1]()
                cam = None

            led_on = led_should_be_on(awake, lux, LUX_DARK)
            if led:
                led.value = LED_LEVEL if led_on else 0

            if light and now >= next_light:
                reading = await asyncio.to_thread(light)
                # the sensor sees our own LED, so only a reading taken with the LED off decides "dark"
                if not led_on:
                    lux = reading
                next_light = now + LIGHT_EVERY_S
                await send(gw, "light", {"lux": round(reading, 1), "led_on": led_on})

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
