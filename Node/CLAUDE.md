# Node (ESP32-S3 firmware)

These rules add to the root `CLAUDE.md`. Read `README.md` for the layout and
`../protocol.md` §3 for the frames.

## The shape of this part
- One sketch, `node_firmware/node_firmware.ino`, and **no external libraries**.
  HX711, COBS and CRC-16 are written out in the file. Don't add a library for
  something that is twenty lines.
- It must keep working with the Pi unplugged. The interlock, the unlock window,
  the relock and the three alerts are the node's own job (`../protocol.md` §3.5).
  Never make one of them depend on a frame arriving.
- UART0 is for flashing and the log. The link to the Pi is UART2. Don't print
  protocol bytes to the log or log text to the link.

## Writing C here
- **Arduino IDE injects its generated prototypes immediately above the file's
  first function definition.** Any type named in a signature must be declared
  above that point, or the build fails with "does not name a type" at a
  misleading line number. The forward declarations near the top of the sketch
  exist for this. Add to them rather than moving functions up.
- Guard the LEDC calls: core 3.x uses `ledcAttach(pin, …)` / `ledcWrite(pin, …)`,
  core 2.x uses `ledcSetup` / `ledcAttachPin` / `ledcWrite(channel, …)`. The
  existing `#if ESP_ARDUINO_VERSION_MAJOR >= 3` blocks show the pattern.
- A struct with default member initializers is not an aggregate in C++11, so it
  cannot be brace-initialized. Give it an explicit constructor instead.
- **Serial output stays ASCII.** The Arduino IDE Serial Monitor mangles UTF-8,
  and this log gets read over SSH. Thai belongs in `setup.md`, not in the sketch.
- A servo is powered only while it moves (`SERVO_SETTLE_MS`), then the PWM is
  detached. Keep it that way: four SG90s holding position browns out a rail.

## Before you commit
- `uv run pytest tests -q` from `Node/`. The tools live in `pyproject.toml`;
  `uv sync` installs them into `.venv/`. Build with `uv run pio run`.
- The tests read constants straight out of the `.ino` and compare them with
  `Gateway/node.py`. If you change a frame type, payload length, result code,
  alert code or shared timing, you are changing the contract: update
  `../protocol.md` and the Pi in the same change, per the root `CLAUDE.md`.
- Keep the `README.md` "To be done" list current.
- If you change a pin, update `wiring.md`, `setup.md` §1 and `circuit-brief.md`
  with it.

## Open stubs
Three `ponytail:` comments are in the sketch: the latch angles, slot 1's
calibration, and the servo fault bit that is never set. A test asserts there are
exactly three, so when you fix one, fix the count with it.
