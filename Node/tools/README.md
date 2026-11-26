# Bring-up tools

Three standalone sketches for testing the hardware before the real firmware
runs. Each folder opens straight in Arduino IDE. They are **not** part of the
shipped firmware and they speak no protocol — they only print to the serial log
at 115200. Set the Serial Monitor's line ending to **Newline**: some commands
wait for Enter. Wiring and the step-by-step test for each sketch are in
[`../wiring.md`](../wiring.md).

PlatformIO can flash them too, from `Node/`:
`PLATFORMIO_SRC_DIR=tools/reed_test uv run pio run -e uart -t upload`
(`-e usb` if the cable is in the socket marked USB; see `../wiring.md` §0).

They exist because most of the node's configuration cannot be derived, only
measured: servo angles depend on how the arm sits on the bolt, reed polarity
depends on which module you bought, and load cell scale depends on the cell.
The numbers these print go into `DOOR[]` and `SLOT[]` in the firmware.

| Sketch | What it is for | Gives you |
|---|---|---|
| `reed_test/` | the 4 reed switches on their own | `reedActiveLow` per door, bounce time, interlock sanity |
| `sensor_test/` | every sensor, wired or not | HX711 tare and counts/gram; survives missing hardware |
| `servo_test/` | the latch servos, direct GPIO | `unlockedDeg` / `lockedDeg` per latch |

## reed_test

Debounces each reed, measures the worst bounce in µs, and reports the
interlock. `c` auto-calibrates polarity — the 3-pin LM393 modules are not
consistent, so run it rather than guessing. `g` shows the raw pins live.

## sensor_test

Written for a half-built rig: each sensor is probed independently and reported
as present, absent or unsure, so a missing HX711 does not stop the load cell you
did wire. `d` re-probes after you plug something in. For the load cells: `t`
tares, then put a known mass on and `k<grams>` prints `countsPerGram`.

## servo_test

**PWM is disabled at boot** — nothing moves until you press `e`. Take the bolt
arms off before the first run. Only latches 1 and 2 are enabled; uncomment the
two `c2_` lines in `LATCH[]` to test 3 and 4.

`1`–`4` pick a latch, `a<deg>` goes to an angle, `+`/`-` and `[`/`]` nudge,
`w` sweeps, `u` and `k` save the current angle as unlocked or locked, `o`/`c`
jump to the saved pair, `t` cycles them, and `x` switches PWM off. `p` prints
one `{"c1_out", 15, <unlocked>, <locked>},` line per latch: copy the last two
numbers into that door's `DOOR[]` line in the firmware. `-1` means not saved
yet. Don't change the pulse range with `r`: the firmware always uses
544–2400 µs.
