# Wiring the ESP32-S3 node

This guide takes you from a bare ESP32-S3-DevKitC-1 to a node that is wired to
its sensors, latches, LEDs and the Pi, in one pass. You wire one group of parts,
then test it with a bring-up sketch, then move on. If you wire everything first
and test at the end, a single swapped wire can hide behind three others.

The pin numbers here are the ones in `node_firmware/node_firmware.ino`,
`tools/*/` and `setup.md` §1. If you ever change a pin, change it in the sketch
first.

To draw the schematic of the whole locker (this node, the Pi and the power),
use [`circuit-brief.md`](circuit-brief.md).

## 0. Before you start

### Parts

| Part | Qty | Notes |
|---|---|---|
| ESP32-S3-DevKitC-1 | 1 | the node |
| LM393 reed switch module | 4 | 3 pins: `VCC`, `GND`, `DO`. A 4-pin module also has `AO`; leave `AO` unconnected. |
| magnet | 4 | one per door, for the reed modules |
| HX711 board | 2 | one per slot |
| bar load cell, 5 kg | 2 | one per slot, with top and bottom plates and spacers |
| SG90 servo | 4 | one per latch |
| 5 mm LED, red or yellow | 2 | one per slot. Pure green, blue and white LEDs look dim on 3.3 V through 220 Ω. |
| 220 Ω resistor | 2 | one in series with each LED |
| 1000 µF electrolytic capacitor, 10 V or more | 1 | across the servo supply |
| separate 5 V supply, at least 2 A (3 A is better) | 1 | for the servos only. All four latches move at the same moment at boot. |
| breadboard and jumper wires | | male-male, male-female, and female-female for the Pi |

### Tools

- a multimeter with a continuity (beep) mode
- a known mass for the scale: 500 g to 1 kg, weighed on a kitchen scale
- a computer that can flash the board (next section)

### How to flash a sketch and read its log

The board has two USB-C sockets, and either one works for this guide. Pick one
and use the settings that match it everywhere. The log comes out of the socket
you flashed through.

| Socket | PlatformIO | Arduino IDE *USB CDC On Boot* | Port on Linux |
|---|---|---|---|
| marked **UART** | `-e uart` | *Disabled* | `/dev/ttyUSB0` or `/dev/ttyACM0` |
| marked **USB** | `-e usb` | *Enabled* | `/dev/ttyACM0` |

With the wrong setting, the flash still works, but the log goes out of the
other socket and the monitor stays blank.

**Arduino IDE:** open the sketch's `.ino` file. Set *Tools → Board* to
*ESP32S3 Dev Module* and *Tools → USB CDC On Boot* as in the table. Upload,
then open the Serial Monitor at **115200** baud with the line ending set to
**Newline**. The bring-up sketches read a command when you press Enter. With
"No line ending", some prompts wait forever.

**PlatformIO**, from `Node/` (run `uv sync` once first, see `README.md`). The
examples use the USB socket; change `-e usb` to `-e uart` for the other one:

```sh
uv run pio run -e usb -t upload && uv run pio device monitor            # the firmware
PLATFORMIO_SRC_DIR=tools/reed_test uv run pio run -e usb -t upload      # a bring-up sketch
uv run pio device monitor                                               # its log (Ctrl+C quits)
```

Change `tools/reed_test` to `tools/sensor_test` or `tools/servo_test` for the
other two. After a flash the board resets and drops off USB for a moment; if
the monitor can't open the port, run it again. Type `?` in a bring-up sketch
to see its commands.

**On WSL2**, three things have to be in place before Linux can see the board:

1. **usbipd-win shares the board with WSL.** In a PowerShell on Windows:

   ```powershell
   usbipd list                                      # find the ESP32 (303a:1001), note its BUSID, e.g. 2-2
   usbipd bind --busid 2-2                          # once per board, as Administrator
   usbipd attach --wsl --busid 2-2 --auto-attach    # every time; leave the window open
   ```

   `--auto-attach` re-attaches the board after each reset. The USB socket
   needs it, because the board disconnects every time it resets.
2. **WSL runs systemd**, so the serial driver loads and the port belongs to
   the `dialout` group. Without it there is no `/dev/ttyACM0`, and PlatformIO
   falls back to `/dev/ttyS0` ("the port doesn't exist"). Add this to
   `/etc/wsl.conf`, then run `wsl --shutdown` in PowerShell and reopen WSL:

   ```ini
   [boot]
   systemd=true
   ```
3. **`ls -l /dev/ttyACM0`** shows `root dialout`, and you are in `dialout`
   (`id -nG`).

`[env:usb]` in `platformio.ini` uploads with `--no-stub`, because esptool's
helper program gets no replies over usbipd ("No serial data received" right
after "Stub running"). If you see that message with the UART socket, add the
same `upload_flags = --no-stub` line to `[env:uart]`.

Flashing from Arduino IDE on Windows avoids all of this.

### Five rules for the whole job

1. **Wire with every power source off.** Unplug the USB cable and switch off
   the servo supply before you move any wire.
2. **Nothing but the servos gets 5 V.** The reed modules, the HX711 boards and
   the LEDs run on the ESP32's 3.3 V. Their outputs go into ESP32 pins, and an
   ESP32-S3 pin is damaged by 5 V.
3. **Never connect the ESP32's `5V` pin to anything.** Leave it empty.
4. **All grounds are joined:** the ESP32, the servo supply and, at the end, the
   Pi. Without a common ground, servos twitch and inputs read random values.
5. **Read the labels, don't count positions.** Pin order differs between
   module makers. Read the text printed next to each pin.

## 1. Find the pins on the board

Hold the board with the components facing up and the two USB-C sockets at the
bottom, toward you. There is one 22-pin header down each side: J1 on the left,
J3 on the right. Pin 1 of each header is at the top, at the antenna end.

The pins the node uses (the full table is `setup.md` §1):

| Left header (J1) | Label | Goes to | | Right header (J3) | Label | Goes to |
|---|---|---|---|---|---|---|
| 1 | `3V3` | 3V3 rail | | 1 | `G` | GND rail |
| 4 | `4` | HX711 #1 `DT` | | 4 | `1` | Pi RX (Pi GPIO 15) |
| 5 | `5` | HX711 #1 `SCK` | | 5 | `2` | Pi TX (Pi GPIO 14) |
| 6 | `6` | HX711 #2 `DT` | | 7 | `41` | LED slot 1 (via 220 Ω) |
| 7 | `7` | HX711 #2 `SCK` | | 8 | `40` | LED slot 0 (via 220 Ω) |
| 8 | `15` | servo `c1_out` signal | | 21, 22 | `G` | spare ground |
| 9 | `16` | servo `c1_in` signal | | | | |
| 10 | `17` | servo `c2_out` signal | | | | |
| 11 | `18` | servo `c2_in` signal | | | | |
| 16 | `10` | reed `c1_out` `DO` | | | | |
| 17 | `11` | reed `c1_in` `DO` | | | | |
| 18 | `12` | reed `c2_out` `DO` | | | | |
| 19 | `13` | reed `c2_in` `DO` | | | | |
| 21 | `5V` | **nothing** | | | | |
| 22 | `G` | GND rail | | | | |

The labels on the board are the final word. If a label disagrees with this
table, trust the label and tell the team.

The door and slot numbers are fixed by `protocol.md`. The bring-up sketches
also use a short tag from the 3D model:

| Door index | Name | Tag | Slot | Which door |
|---|---|---|---|---|
| 0 | `c1_out` | FL | 0 (compartment 1) | outside (courier) door of slot 1 |
| 1 | `c1_in` | BL | 0 (compartment 1) | inside (office) door of slot 1 |
| 2 | `c2_out` | FR | 1 (compartment 2) | outside door of slot 2 |
| 3 | `c2_in` | BR | 1 (compartment 2) | inside door of slot 2 |

Label both ends of every cable with its door name (`c1_out` and so on) before
it goes into the locker. It takes five minutes and saves an hour of tracing.

**Where the board sits.** The DevKitC-1 is wide. On a standard breadboard it
covers almost every hole on both sides of the center gap, so nothing else can
plug in next to it. Either place it across two breadboards side by side, or
keep it off the breadboard and run male-female jumpers from its header pins to
the rails. One header pin holds one jumper, so every shared connection (3V3,
GND) goes through a rail.

## 2. Stage 0: power rails

Nothing is plugged in yet. Use one breadboard's two side rails like this:

- **3V3 rail:** the red line on one side
- **5V rail:** the red line on the other side
- **GND rail:** both blue lines, joined to each other with a jumper at one end

Steps:

1. ESP32 `3V3` (J1 pin 1) → 3V3 rail.
2. ESP32 `G` (J1 pin 22) → GND rail.
3. Servo supply `+5 V` → 5V rail. Keep the supply switched off.
4. Servo supply `−` (GND) → GND rail. **Do not skip this one.**
5. The 1000 µF capacitor across the 5V and GND rails. The long leg (`+`) goes
   in the 5V rail. The short leg, on the side with the stripe, goes in GND. A
   capacitor fitted backwards can burst.

**Check before you go on** (multimeter in continuity mode, everything off):

- [ ] Each rail beeps from one end to the other. Many long breadboards split
      their rails in the middle; bridge the gap with a jumper if yours does.
- [ ] ESP32 `G` beeps to the servo supply's `−`.
- [ ] 3V3 rail does **not** beep to the 5V rail.
- [ ] 3V3 rail does **not** beep to GND. 5V rail does **not** beep to GND.
      (The capacitor may beep for a moment while it charges. A beep that
      stays on is a short.)
- [ ] The ESP32's `5V` pin has no wire in it.

## 3. Stage 1: the four reed switches

Do one module completely, then the next.

For each module:

1. Find `VCC`, `GND` and `DO` printed on the module.
2. `VCC` → **3V3 rail**. Never 5V: `DO` puts out the module's supply voltage.
3. `GND` → GND rail.
4. `DO` → the ESP32 pin for its door:

| Module | Door | `DO` goes to |
|---|---|---|
| #1 | `c1_out` (FL) | GPIO 10 (J1 pin 16) |
| #2 | `c1_in` (BL) | GPIO 11 (J1 pin 17) |
| #3 | `c2_out` (FR) | GPIO 12 (J1 pin 18) |
| #4 | `c2_in` (BR) | GPIO 13 (J1 pin 19) |

When you mount them in the locker, the module goes on the frame and the magnet
on the door. When the door is shut, the two should end up 2–3 mm apart. Each
module has its own signal LED; it should change as the magnet comes close.

**Test it:**

1. Flash `tools/reed_test` and open its log (§0).
2. Type `c` and press Enter. When it says "OPEN all four doors", move every
   magnet away from its module and press Enter. When it says "CLOSE all four
   doors", put every magnet at its closed position and press Enter.
3. Every door must report `LOW means closed` or `HIGH means closed`.
   `NO CHANGE` means that module's `DO` wire, its power, or its magnet gap is
   wrong; the sketch prints what to check.
4. Move each magnet by hand and watch the log name the right door (FL, BL, FR,
   BR). If moving the `c1_out` magnet prints BL, two `DO` wires are swapped.

- [ ] Write down, per door: `LOW means closed` → `true`, `HIGH means closed` →
      `false`. These go into `reedActiveLow` in §8.

Unplug the USB before the next stage.

## 4. Stage 2: the two load cells

### 4.1 Load cell → HX711

Each load cell has four wires. The usual colors go into the HX711's screw
terminals like this:

| Load cell wire | HX711 terminal |
|---|---|
| red | `E+` |
| black | `E−` |
| green | `A+` |
| white | `A−` |

Some makers use other colors. If yours differ, check the cell's datasheet or
its label. Leave `B+` and `B−` empty. A fifth wire (yellow or bare) is the
shield: connect it to GND or leave it unconnected, never to `A` or `E`.

Strip the ends cleanly and tighten the screws firmly. Then pull each wire
gently: none may move. A loose wire here is the most common cause of a reading
that drifts or jumps.

### 4.2 HX711 → ESP32

| HX711 pin | HX711 #1 (slot 0) | HX711 #2 (slot 1) |
|---|---|---|
| `VCC` | 3V3 rail | 3V3 rail |
| `GND` | GND rail | GND rail |
| `DT` (also `DOUT`) | GPIO 4 (J1 pin 4) | GPIO 6 (J1 pin 6) |
| `SCK` (also `PD_SCK`) | GPIO 5 (J1 pin 5) | GPIO 7 (J1 pin 7) |

If the board has a fifth pin, `VDD`, connect it to the 3V3 rail too. It sets
the logic level of `DT`.

Never 5V, for the same reason as the reed modules.

### 4.3 Mounting

A load cell measures **bending**, not pressing.

1. Screw the end with the wires to the base plate (2 screws).
2. Screw the other end to the top plate (2 screws).
3. Put spacers between the cell and each plate so that the two plates touch
   nothing but the cell, at every corner. The cell must be the only bridge
   between them.
4. The arrow on the cell points down, in the direction of the force.

If both plates are screwed to the same end, or the top plate rests on
something, the reading won't move when you put a parcel in.

**Test it:**

1. Flash `tools/sensor_test` and open its log (§0). The sketch calls slot 0
   `L` and slot 1 `R`. It also looks for an MPU6050, BH1750, PCA9685 and PIR.
   Those belong to the Pi or to an older design, so "absent" for them is
   correct. Don't wire them to the ESP32.
2. Mount the plates first, then empty both scales and type `t` (tare).
3. Put the known mass in the middle of the slot 0 (`L`) top plate. Type `k`
   and its mass in grams, for example `k500`. `R` reports "barely moved": that
   is expected, it has no mass on it, and its value is left alone.
4. Take the mass off, type `t` again, then put the mass on slot 1 (`R`) and
   type `k500` again. This time `L` reports "barely moved".
5. Type `s`. With the mass still on `R`, it should read within a few grams of
   the mass, and `L` should read about 0 g.

- [ ] Write down `tare` and `countsPerGram` for each slot. Take each slot's
      **latest** `tare` (the second `t` re-tared both). These go into `SLOT[]`
      in §8. The values live in RAM only, so write them down before you reset
      the board. Slot 0 was measured before as `-85310` and `938.029`; use your
      new numbers if the cell was re-mounted.

A negative `countsPerGram` works, but it usually means green and white are
swapped. Swap them on the HX711 and calibrate again to keep the numbers tidy.

Unplug the USB before the next stage.

## 5. Stage 3: the four servos

> **Take the arm off every servo first.** The firmware drives every servo to
> "locked" the moment it boots. With an arm fitted and the angles not yet set,
> the servo pushes the arm into the latch and strips its plastic gears.

Each servo has three wires:

| Wire color | Goes to |
|---|---|
| brown | GND rail |
| red | **5V rail** (the separate supply) |
| orange | the ESP32 pin for its latch |

| Servo | Latch | Orange goes to |
|---|---|---|
| #1 | `c1_out` (FL) | GPIO 15 (J1 pin 8) |
| #2 | `c1_in` (BL) | GPIO 16 (J1 pin 9) |
| #3 | `c2_out` (FR) | GPIO 17 (J1 pin 10) |
| #4 | `c2_in` (BR) | GPIO 18 (J1 pin 11) |

The 3.3 V signal from the ESP32 drives a 5 V SG90 directly. No level shifter is
needed.

**Power order, every time from now on:** switch on the servo supply first, then
plug in the ESP32's USB. The other way round, the ESP32 boots and commands the
latches while the servos have no power, and it believes they are locked when
they are not.

**Test it:**

1. Open `tools/servo_test/servo_test.ino`. Servos #3 and #4 are commented out
   in the `LATCH[]` table: remove the `//` from the two `c2_` lines. Nothing
   else needs changing.
2. Flash it and open its log. Nothing moves until you type `e` (enable). With
   the arms still off, type `e`, then `1` to pick servo #1, and `w` to sweep
   it. Do the same with `2`, `3` and `4`. The servo that moves must be the one
   you picked.
3. Type `1`, then `a90` to centre servo #1. **Now** fit its arm, roughly
   halfway between open and closed. Move it with `a<deg>`, `+`/`-` and `[`/`]`
   until the bolt is fully open, then type `u`. Move it until the bolt is
   closed, and stop a few degrees **before** it presses hard against its end:
   a servo pushing against a stop draws its full current and heats up. Then
   type `k`. Check both positions with `o` and `c`. If `o` prints `INTERLOCK`,
   the other latch of the same slot is unlocked: pick that servo, type `c` to
   lock it, and try again. The firmware's own interlock works the same way.
4. Repeat step 3 for servos 2, 3 and 4.
5. Type `p`. It prints one line per latch, like
   `{"c1_out", 15, 30, 120},`. The last two numbers are that latch's
   unlocked and locked angles. `-1` means you never pressed `u` or `k` for it.
6. Type `x` to switch the servos off.

Don't use the `r` command (pulse range) here. The firmware always uses the
default 544–2400 µs range, so angles found with another range won't match.

- [ ] Write down the unlocked and locked angle for each latch. They go into the
      last two columns of `DOOR[]` in §8. They live in RAM only, so write them
      down before you reset the board.

If the ESP32 resets when a servo moves, a servo is drawing from the ESP32's
supply: check that every red servo wire is on the 5V rail, not on 3V3. If no
servo moves at all, check the servo supply is on and its `−` is on the GND
rail.

Unplug the USB and switch off the servo supply before the next stage.

## 6. Stage 4: the two slot LEDs

Each LED in series with a 220 Ω resistor:

```
GPIO 40 (J3 pin 8) ──[ 220 Ω ]──|>|── GND rail     LED for slot 0
GPIO 41 (J3 pin 7) ──[ 220 Ω ]──|>|── GND rail     LED for slot 1
```

The LED's long leg (`+`, anode) faces the resistor. The short leg, on the flat
side of the rim, goes to GND. Fitted backwards, the LED just stays dark.

**Test it,** with no code:

1. Plug the USB back in. The servo supply can stay off.
2. Take the resistor's wire off its GPIO pin and touch it to the 3V3 rail. The
   LED should light. (Through 220 Ω this is about 6 mA, which is safe.)
3. Unplug the USB, then put the wire back on its GPIO pin.

## 7. Stage 5: the link to the Pi

This is the last stage. Do it after every part above has passed its test.

### 7.1 Three wires

Both boards are switched off.

| ESP32-S3 | | Raspberry Pi |
|---|---|---|
| GPIO 1 (J3 pin 4), ESP32 TX | → | header pin 10, GPIO 15, Pi RX |
| GPIO 2 (J3 pin 5), ESP32 RX | ← | header pin 8, GPIO 14, Pi TX |
| GND rail | — | header pin 6, GND |

- **TX goes to RX** on the other side. TX to TX gives silence, and no error.
- Both sides use 3.3 V logic, so the wires go straight across. No level
  shifter.
- **Never join a 3V3 or 5V pin between the boards.** Each has its own power.
  Only the ground is shared.
- **Power the ESP32 before you boot the Pi**, and don't leave one board on for
  long while the other is off. An idle TX line sits at 3.3 V and leaks a little
  current into the unpowered board. A 1 kΩ resistor in series in each of the
  two data wires stops this and does no harm at 115200 baud.

**Use these three wires, not the ESP32's USB socket, for the link.** The
firmware speaks the protocol only on GPIO 1 and 2. Its USB sockets carry the
debug log and flashing, so pointing the Pi's `NODE_SERIAL_PORT` at the ESP32's
USB port (`/dev/ttyUSB0`, `/dev/ttyACM0`) gets log text, not frames.

### 7.2 Free the Pi's UART

`Gateway/setup.sh` turns the UART hardware on, but it leaves the serial login
console in place. Run both lines once on the Pi:

```sh
sudo raspi-config nonint do_serial_cons 1   # no login console on the serial port
sudo raspi-config nonint do_serial_hw 0     # serial port hardware on
sudo reboot
```

After the reboot, find the device for GPIO 14/15:

```sh
ls -l /dev/serial0 /dev/ttyAMA*
```

On a Pi 5, the GPIO 14/15 UART is `/dev/ttyAMA0`. `/dev/ttyAMA10` is the small
3-pin debug connector next to the HDMI ports, and `/dev/serial0` points to it,
so don't use `serial0`. If there is no `/dev/ttyAMA0`, add
`dtparam=uart0=on` to `/boot/firmware/config.txt` and reboot. Don't add
`enable_uart=1` on a Pi 5: it moves the console onto GPIO 14/15.

### 7.3 Tell the gateway

In `Gateway/.env` on the Pi:

```
NODE_SERIAL_PORT=/dev/ttyAMA0
NODE_BAUD=115200
```

Then `sudo systemctl restart vault-gateway`. Don't also start `gateway.py` by
hand while the service runs: two programs would fight over the serial port and
the MQTT client ID.

## 8. Put your numbers into the firmware

Open `node_firmware/node_firmware.ino`.

**`DOOR[]`**, one line per door: `reedActiveLow` from §3, and the unlocked and
locked angles from §5 as the last two numbers. Keep the pins as they are.

```cpp
static DoorCfg DOOR[4] = {
    //  name      reed servo ch slot  reedActiveLow  unlocked locked
    {"c1_out", 10, 15, 0, 0, true, 20, 110},
    {"c1_in", 11, 16, 1, 0, true, 20, 110},
    {"c2_out", 12, 17, 2, 1, true, 20, 110},
    {"c2_in", 13, 18, 3, 1, true, 20, 110},
};
```

**`SLOT[]`**, one line per slot: `tare` and `countsPerGram` from §4.

```cpp
static SlotCfg SLOT[2] = {
    {4, 5, -85310L, 938.029f},   // slot 0
    {6, 7, 0L, 0.0f},            // slot 1, not calibrated yet
};
```

When you replace a placeholder, also remove its `ponytail:` comment and lower
the count in `tests/test_codec.py`
(`test_every_known_shortcut_is_marked_for_the_team`), then run
`uv run pytest tests -q` from `Node/`.

Flash the firmware (§0). Switch the servo supply on first, then plug in USB.

## 9. Final check

Watch the log on the socket you flashed through (§0). The full bring-up is in `setup.md`
§10; in short:

- [ ] At boot: `self test PASSED`.
- [ ] Each latch is in its locked position after boot.
- [ ] Each magnet you move prints `[door] <name> closed` / `open` for the right
      door. Opening a door while its latch is locked also prints
      `[alert] forced_door`; that is correct.
- [ ] Opening both doors of one slot prints `[alert] interlock_fault`.
- [ ] With the Pi connected and the gateway running: `[link] up`, then
      `[link] SYNC from Pi, answering HELLO`.

If something is wrong, `setup.md` §12 lists the usual causes.
