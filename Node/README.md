# ESP32 node

The firmware for the ESP32-S3 inside the locker. It drives the hardware and
talks to the Pi over UART. It has no network connection of its own, and it
enforces the door rules by itself so the locker stays safe when the Pi or the
internet is gone.

| It owns | It does not own |
|---|---|
| 4 servo latches, 4 reed switches, 2 HX711 load cells, 2 per-slot LEDs | camera, PIR, BH1750, MPU6050, LED matrix, face AI — all on the Pi |

Every frame it sends and accepts is defined in [`../protocol.md`](../protocol.md) §3.
This README does not repeat the frame tables; the firmware's constants are
checked against them by the tests below.

## Layout

| Path | What it is |
|---|---|
| `node_firmware/node_firmware.ino` | the firmware. One file, no external libraries. |
| `platformio.ini` | PlatformIO build. The folder also opens directly in Arduino IDE. |
| `wiring.md` | wiring the sensors, latches, LEDs and the Pi, one stage at a time, with a test after each (English). |
| `setup.md` | the same bring-up in Thai, plus the rules the node enforces and troubleshooting. |
| `circuit-brief.md` | what to draw for the full locker schematic (node, Pi, power), split into sheets. |
| `tools/` | bring-up sketches for reed switches, all sensors, and the servos. Not shipped. |
| `tests/test_codec.py` | the part's tests. No hardware needed. |
| `pyproject.toml`, `uv.lock` | the dev tools (PlatformIO, pytest), installed into `.venv/` by `uv sync`. |

## The interface to the Pi

UART, 115200 8N1, 3.3 V, no flow control, COBS + CRC-16/CCITT-FALSE
(`../protocol.md` §3.1–3.2). On the ESP32 it is **UART2 on GPIO 1 (TX) and
GPIO 2 (RX)** — UART0 is left for flashing and the debug log, so you can watch
the log while the protocol runs. Full wiring, including the Pi side and the
`raspi-config` step that frees the Pi's UART, is in [`wiring.md`](wiring.md) §7.
The link must use these pins: the ESP32's USB sockets carry only flashing and
the log, never protocol frames.

## Build and flash

Run these from `Node/`. `uv sync` installs PlatformIO into `.venv/` the first
time; after that, `uv run` uses it.

```sh
uv sync
uv run pio run -e usb  -t upload && uv run pio device monitor   # native USB socket (marked USB)
uv run pio run -e uart -t upload && uv run pio device monitor   # USB-UART socket (marked UART)
```

Arduino IDE works too: open `node_firmware/node_firmware.ino`, pick
*ESP32S3 Dev Module*. Tested on ESP32 core 3.3.11; the LEDC calls are guarded
for core 2.x as well.

**Read [`wiring.md`](wiring.md) §5 and §8 before the first flash.** All four latch
angle pairs are still placeholders, and flashing as-is drives a servo against
its end stop. Take the bolt arms off until the angles are right.

## Tests

```sh
uv run pytest tests -q    # from Node/, 15 tests
```

They check the COBS + CRC codec against the frame examples in `../protocol.md`
§3.2, and read the firmware's own frame types, payload lengths, R/U split,
result codes, alert codes and timings out of the `.ino` to compare them with
`Gateway/node.py`. If either side changes a constant alone, these fail.

The node also runs the same three spec vectors through its real C codec at
boot (`selfTest()`) and prints the result to the debug log.

## Status

Verified: the codec, on the board, against the `../protocol.md` §3.2 vectors;
every protocol constant against `Gateway/node.py`; and the live UART link
(`HELLO`, `STATE`, `DOOR`, `RESULT`, `CMD`, `TARE`, `SERVO 0x85` + NVS
persistence) against the Raspberry Pi 5 over `/dev/ttyAMA4` (`fw=0.1.0`,
`proto_ok=True`, `bad_frames=0`). Slot 0's load cell is calibrated (a 5 kg cell,
938.029 counts/g).

## To be done

- [x] Move servo angle tuning (`unlockedDeg`/`lockedDeg`) into NVS with a live
      UART command (`SERVO 0x85`, tuned interactively from the Pi TUI and loaded
      on boot via `loadServoAngles()`).
- [ ] Save calibrated `unlockedDeg`/`lockedDeg` for all 4 doors via the Pi TUI
      (or update the compiled defaults in `DOOR[]`).
- [ ] Confirm `reedActiveLow` per door with `tools/reed_test` (`c`). Only
      compartment 1 has been wired/checked.
- [ ] Calibrate slot 1's load cell with `tools/sensor_test` and fill `SLOT[1]`.
      Until then it reports its fault bit and the Pi leaves it out of `weight_g`.
- [ ] Bump `FW_*` off `0.1.0` once compartment 2 hardware is wired and verified.
- [ ] Decide whether a latch needs a limit switch. Without one the servo fault
      bit and `RESULT` code 3 can never be set.
