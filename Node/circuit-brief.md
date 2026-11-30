# Circuit brief: drawing the full locker schematic

This brief tells you what to draw for the whole locker's electronics: the
ESP32-S3 node, the Raspberry Pi 5 gateway, every module on them, and the power
that feeds them. It is a drawing brief, not a wiring guide. To build or test the
hardware, use [`wiring.md`](wiring.md).

Every pin below is copied from a source file, which is named next to it. If a
source and this brief disagree, the source is right. Fix this brief.

## 1. What is in the box

```mermaid
flowchart LR
  subgraph PWR["Power"]
    PSU_S["5 V servo supply<br/>≥ 2 A (3 A better)"]
    PSU_PI["Pi 5 USB-C supply<br/>5 V 5 A"]
    USB_E["ESP32 USB 5 V"]
  end
  subgraph NODE["ESP32-S3-DevKitC-1 (node)"]
    ESP["ESP32-S3"]
  end
  subgraph PI["Raspberry Pi 5 (gateway)"]
    RPI["Pi 5"]
  end
  REED["Reed modules ×4<br/>(LM393)"] --> ESP
  HX["HX711 ×2 + 5 kg load cells ×2"] --> ESP
  ESP --> SERVO["SG90 servos ×4"]
  ESP --> LED["Slot LEDs ×2"]
  ESP <-->|"UART 3.3 V<br/>TX, RX, GND"| RPI
  I2C["I2C bus 1:<br/>BH1750, MPU6050,<br/>VL53L0X (optional)"] <--> RPI
  RPI -->|SPI0| MAT["MAX7219 8×8 matrix"]
  PIR["PIR"] --> RPI
  RPI --> RLY["Relay → fill light"]
  CAM["Camera Module 3<br/>(IMX708)"] -->|CSI ribbon| RPI
  PSU_S --> SERVO
  PSU_PI --> RPI
  USB_E --> ESP
```

Two boards, three power sources, one shared ground. The ESP32 has no network
and owns everything that touches a door. The Pi owns everything that looks at
a person or at the room (root [`README.md`](../README.md)).

## 2. How to split the drawing

Draw it as six sheets. One sheet with all of it is hard to read, because the
ESP32 alone has 15 signal wires.

| Sheet | Content | Section |
|---|---|---|
| 0 | Top-level block diagram: the two boards, the power sources, the link | §1 above |
| 1 | Power and ground: every supply, rail and return | §4 |
| 2 | ESP32 inputs: 4 reed modules, 2 HX711 boards with their load cells | §5 |
| 3 | ESP32 outputs: 4 servos with the bulk capacitor, 2 LEDs | §6 |
| 4 | Pi 5 peripherals: I2C bus, SPI matrix, PIR, relay, camera | §7 |
| 5 | The ESP32 ↔ Pi UART link | §8 |

Sheets 2, 3 and 4 connect to the others only through net labels (§3), so each
one fits on a page.

**Tool.** KiCad is the safest choice for a schematic. Espressif publishes a
KiCad symbol for the ESP32-S3-DevKitC-1. For the Pi, a generic 2×20 connector
(`Conn_02x20_Odd_Even`) labelled with the header pin names works. Draw each
breakout (HX711, BH1750, GY-521, MAX7219, relay, reed, PIR) as a module box
with the pin labels printed on the real board. Don't draw their insides.
Fritzing is fine as well if you also want a breadboard view.

## 3. Conventions

### Net names

| Net | What it is |
|---|---|
| `+5V_SERVO` | the separate servo supply. Feeds only the four servos. |
| `+3V3_ESP` | the ESP32's `3V3` pin. Feeds the reed modules, the HX711 boards, the LEDs. |
| `+5V_PI` | Pi header pins 2 and 4. Feeds the 5 V Pi modules. |
| `+3V3_PI` | Pi header pins 1 and 17. Feeds the 3.3 V Pi modules. |
| `GND` | one ground for everything. See §4. |
| `UART_E2P`, `UART_P2E` | ESP32 TX → Pi RX, and Pi TX → ESP32 RX |
| `REED_<door>`, `SERVO_<door>` | per door, e.g. `REED_C1_OUT`, `SERVO_C2_IN` |
| `HX0_DT`, `HX0_SCK`, `HX1_DT`, `HX1_SCK` | load cell data and clock, per slot |
| `LED_SLOT0`, `LED_SLOT1` | slot indicator LEDs |
| `I2C1_SDA`, `I2C1_SCL` | the Pi's I2C bus 1 |
| `SPI0_MOSI`, `SPI0_SCLK`, `SPI0_CE0` | the Pi's SPI to the matrix |
| `PIR_OUT`, `RELAY_IN` | Pi GPIO inputs and outputs |

### Door and slot names

These are fixed by `../protocol.md`. Use them on the drawing so it matches the
firmware log (table from [`wiring.md`](wiring.md) §1).

| Door index | Name | Tag | Slot | Which door |
|---|---|---|---|---|
| 0 | `c1_out` | FL | 0 | outside (courier) door of compartment 1 |
| 1 | `c1_in` | BL | 0 | inside (office) door of compartment 1 |
| 2 | `c2_out` | FR | 1 | outside door of compartment 2 |
| 3 | `c2_in` | BR | 1 | inside door of compartment 2 |

Group sheets 2 and 3 by compartment: `c1_out` and `c1_in` side by side, then
`c2_*`. Each pair is the interlock pair, and the drawing reads better when the
two are next to each other.

### Pin numbers

Write both numbers on every board pin: the GPIO number and the header pin.
For example `GPIO 15 (J1-8)` on the ESP32, `GPIO 12 (pin 32)` on the Pi.
The code uses GPIO numbers. The person wiring counts header pins.

## 4. Sheet 1: power and ground

```mermaid
flowchart TB
  PS["5 V servo supply"] --> RS["+5V_SERVO"]
  RS --> C["1000 µF ≥10 V<br/>across +5V_SERVO and GND"]
  RS --> SV["SG90 ×4 (red wire)"]
  UE["USB-C into ESP32"] --> E["ESP32 on-board regulator"] --> R3E["+3V3_ESP"]
  R3E --> REED["Reed ×4 VCC"]
  R3E --> HXV["HX711 ×2 VCC (and VDD)"]
  R3E -.->|"via GPIO 40 / 41"| LEDS["LEDs ×2"]
  UP["Pi 5 USB-C supply"] --> P["Pi 5"]
  P --> R5P["+5V_PI"]
  P --> R3P["+3V3_PI"]
  R5P --> M5["GY-521, MAX7219, PIR,<br/>relay JD-VCC"]
  R3P --> M3["BH1750, VL53L0X,<br/>relay VCC (logic side)"]
```

Rules to show on this sheet (from [`wiring.md`](wiring.md) §0 and §2):

- **One ground.** Join the ESP32 `G`, the servo supply `−` and a Pi `GND` pin.
  Draw it as one `GND` net with these three entries marked. Without it the
  servos twitch and the UART reads garbage.
- **No supply pin crosses between the boards.** The ESP32's `5V` pin (J1-21) is
  not connected. Draw it with a no-connect flag. No `3V3` or `5V` wire runs
  between the ESP32 and the Pi.
- **Only the servos get `+5V_SERVO`.** Everything wired to the ESP32 runs on
  `+3V3_ESP`, because an ESP32-S3 pin is damaged by 5 V.
- **The 1000 µF capacitor** sits across `+5V_SERVO` and `GND`, close to the
  servos. Mark its polarity.

Power-up order, as a note on the sheet: servo supply first, then the ESP32,
then the Pi.

### Current budget (to annotate the supplies)

| Load | Rough current | From |
|---|---|---|
| 4 × SG90, all moving at boot | about 2–2.5 A peak | `+5V_SERVO` |
| ESP32-S3 + 4 reed modules + 2 HX711 + 2 LEDs | under 250 mA | ESP32 USB |
| Pi 5 + camera + matrix + sensors + relay coil | 1–3 A at 5 V | Pi supply |

The firmware powers a servo only for `SERVO_SETTLE_MS` (400 ms) per move, then
detaches the PWM ([`CLAUDE.md`](CLAUDE.md)), so the 2 A peak is short.

## 5. Sheet 2: ESP32 inputs

Pins from the header comment of
[`node_firmware/node_firmware.ino`](node_firmware/node_firmware.ino) and
[`wiring.md`](wiring.md) §1.

### 5.1 Reed switch modules (LM393, 3-pin)

| Module | Door | `VCC` | `GND` | `DO` → ESP32 |
|---|---|---|---|---|
| #1 | `c1_out` | `+3V3_ESP` | `GND` | GPIO 10 (J1-16) |
| #2 | `c1_in` | `+3V3_ESP` | `GND` | GPIO 11 (J1-17) |
| #3 | `c2_out` | `+3V3_ESP` | `GND` | GPIO 12 (J1-18) |
| #4 | `c2_in` | `+3V3_ESP` | `GND` | GPIO 13 (J1-19) |

- The firmware sets these pins `INPUT_PULLUP`. No external resistor.
- A 4-pin module also has `AO`. Draw it with a no-connect flag.
- Draw the magnet as a mechanical note on the door side, not as a part.

### 5.2 Load cells and HX711 boards

| HX711 pin | HX711 #1 (slot 0) | HX711 #2 (slot 1) |
|---|---|---|
| `VCC` (and `VDD` if present) | `+3V3_ESP` | `+3V3_ESP` |
| `GND` | `GND` | `GND` |
| `DT` / `DOUT` | GPIO 4 (J1-4) | GPIO 6 (J1-6) |
| `SCK` / `PD_SCK` | GPIO 5 (J1-5) | GPIO 7 (J1-7) |

Each 5 kg bar load cell is a full bridge into the HX711's screw terminal:

| Load cell wire | HX711 terminal |
|---|---|
| red | `E+` |
| black | `E−` |
| green | `A+` |
| white | `A−` |
| shield (yellow or bare), if any | `GND`, or not connected |

`B+` and `B−` stay empty: draw them with no-connect flags. Draw the cell as a
four-resistor bridge symbol, or as a box with the four colored leads.

## 6. Sheet 3: ESP32 outputs

### 6.1 Servos (SG90)

| Servo | Latch | Red | Brown | Orange (signal) → ESP32 |
|---|---|---|---|---|
| #1 | `c1_out` | `+5V_SERVO` | `GND` | GPIO 15 (J1-8) |
| #2 | `c1_in` | `+5V_SERVO` | `GND` | GPIO 16 (J1-9) |
| #3 | `c2_out` | `+5V_SERVO` | `GND` | GPIO 17 (J1-10) |
| #4 | `c2_in` | `+5V_SERVO` | `GND` | GPIO 18 (J1-11) |

- The signal is 3.3 V PWM at 50 Hz, 544–2400 µs, straight from the pin. No
  level shifter.
- Draw the 1000 µF capacitor here too, or a net label pointing at it on
  sheet 1.
- There is no limit switch on any latch, so the latch has no feedback wire.
  (This is an open item: `README.md` "To be done".)

### 6.2 Slot LEDs

```
GPIO 40 (J3-8) ──[ 220 Ω ]──|>|── GND     LED_SLOT0, compartment 1
GPIO 41 (J3-7) ──[ 220 Ω ]──|>|── GND     LED_SLOT1, compartment 2
```

The pin drives HIGH for on. The anode faces the resistor. Red or yellow 5 mm
LEDs, about 6 mA each.

### 6.3 ESP32 pins left free

Draw these with no-connect flags, so a reader knows they were left out on
purpose: `5V` (J1-21, must stay empty), and the USB-C sockets. Both sockets
carry only flashing and the debug log, never the link to the Pi
([`README.md`](README.md)).

## 7. Sheet 4: Pi 5 peripherals

The Pi's settings are in `Gateway/.env` and use BCM GPIO numbers
([`../Gateway/README.md`](../Gateway/README.md) §5). The bus pins (I2C, SPI,
UART) are fixed by the Pi. **The PIR and relay pins are not fixed anywhere in
the repo:** `.env.example` leaves them empty. The ones below are a proposal
that avoids every bus pin. Check them against the `.env` on the real Pi before
you finish the drawing.

### 7.1 Pi 5 header pins used

| Header pin | Pin name | Net | Goes to |
|---|---|---|---|
| 1, 17 | 3V3 | `+3V3_PI` | BH1750, VL53L0X, relay `VCC` |
| 2, 4 | 5V | `+5V_PI` | GY-521, MAX7219, PIR, relay `JD-VCC` |
| 3 | GPIO 2 (SDA1) | `I2C1_SDA` | BH1750, GY-521, VL53L0X `SDA` |
| 5 | GPIO 3 (SCL1) | `I2C1_SCL` | BH1750, GY-521, VL53L0X `SCL` |
| 6, 9, 14, 20, 25, 30, 34, 39 | GND | `GND` | every module, and the ESP32 ground |
| 11 | GPIO 17 | `PIR_OUT` | PIR `OUT` (**proposed**, set `PIR_PIN=17`) |
| 19 | GPIO 10 (MOSI) | `SPI0_MOSI` | MAX7219 `DIN` |
| 23 | GPIO 11 (SCLK) | `SPI0_SCLK` | MAX7219 `CLK` |
| 24 | GPIO 8 (CE0) | `SPI0_CE0` | MAX7219 `CS` |
| 31 | GPIO 6 | `RELAY_IN` | relay `IN` (the example in `.env.example`, `LIGHT_LED_PIN=6`) |
| 32, 33 | GPIO 12, 13 | UART | see §8 |
| CAM/DISP 0 or 1 | MIPI CSI | — | Camera Module 3 ribbon |

### 7.2 I2C bus 1 (one bus, three devices)

| Module | Address | `VCC` | Notes |
|---|---|---|---|
| BH1750 (GY-302) | `0x23` (`0x5C` with `ADDR` high) | `+3V3_PI` | `ADDR` to `GND` or open. Setting: `LIGHT_I2C_ADDR`. |
| MPU6050 (GY-521) | `0x68` (`0x69` with `AD0` high) | **`+5V_PI`** | Its onboard 3.3 V regulator drops out on 3.3 V input (`Gateway/README.md` §7). `INT`, `XDA`, `XCL` not connected. Setting: `IMU_I2C_ADDR`. |
| VL53L0X (optional) | `0x29` | `+3V3_PI` | Only on the `Gateway` branch so far (`TOF_I2C_ADDR`). `XSHUT`, `GPIO1` not connected. |

Draw the bus as two horizontal lines with the modules hanging off them. The
Pi has its own 1.8 kΩ pull-ups on GPIO 2 and 3, and each breakout adds its own.
Feed the 3.3 V-only boards from `+3V3_PI` so none of them pulls the bus to 5 V.

### 7.3 MAX7219 8×8 matrix (SPI0, CE0)

| Matrix pin | Net |
|---|---|
| `VCC` | `+5V_PI` |
| `GND` | `GND` |
| `DIN` | `SPI0_MOSI` |
| `CS` | `SPI0_CE0` |
| `CLK` | `SPI0_SCLK` |

The matrix runs on 5 V and takes 3.3 V logic from the Pi. This works on the
team's build. Add a note on the sheet: if the matrix ever shows garbage, a
74AHCT125 buffer on the three signal lines is the fix.
Setting: `MATRIX_SPI=0:0`.

### 7.4 PIR

| PIR pin | Net |
|---|---|
| `VCC` | `+5V_PI` (HC-SR501) |
| `GND` | `GND` |
| `OUT` | `PIR_OUT` (active high) |

The HC-SR501's output is 3.3 V even on 5 V supply. For any other PIR module,
measure `OUT` before you connect it: it must not exceed 3.3 V.

### 7.5 Fill-light relay

A 1-channel opto-isolated relay module, active-low (`LIGHT_LED_ACTIVE_HIGH=0`).
Wire it the way `Gateway/README.md` §7 says, or it switches on but never off:

| Relay pin | Net |
|---|---|
| `JD-VCC` | `+5V_PI` (coil side) |
| `VCC` | `+3V3_PI` (opto side). Remove the `JD-VCC`/`VCC` jumper. |
| `GND` | `GND` |
| `IN` | `RELAY_IN` |
| `COM`, `NO` | in series with the fill light and its own supply |

**Unknown:** the fill light itself and its supply voltage are not documented.
Draw them as a box labelled "fill light, own supply (TBD)" on the contact side,
and keep that side visibly separate from the logic side.

### 7.6 Camera

Camera Module 3 (IMX708, autofocus) on one of the Pi 5's two 22-pin MIPI
connectors, through a 22-to-15-pin ribbon. Draw it as a block with a ribbon to
`CAM/DISP 0`. Setting: `CAMERA=1`, plus `CAMERA_ROTATE` for how it is mounted.

## 8. Sheet 5: the ESP32 ↔ Pi UART link

115200 8N1, 3.3 V on both sides, no flow control (`../protocol.md` §3.1).
Three wires, crossed:

| ESP32-S3 | | Pi 5 | Net |
|---|---|---|---|
| GPIO 1 (J3-4), TX | → | Pi RX | `UART_E2P` |
| GPIO 2 (J3-5), RX | ← | Pi TX | `UART_P2E` |
| `G` | — | any Pi `GND` | `GND` |

Draw a 1 kΩ resistor in series in each data wire. It stops current leaking into
whichever board is off, and does no harm at 115200 baud ([`wiring.md`](wiring.md) §7.1).

**Which Pi UART: decide before you draw this sheet.** The docs name two:

| Option | Pi TX | Pi RX | Device | Where it is written |
|---|---|---|---|---|
| A: UART0 | GPIO 14 (pin 8) | GPIO 15 (pin 10) | `/dev/ttyAMA0` | [`wiring.md`](wiring.md) §7, [`setup.md`](setup.md) §7, the sketch's header comment |
| B: UART4 | GPIO 12 (pin 32) | GPIO 13 (pin 33) | `/dev/ttyAMA4`, needs `dtoverlay=uart4-pi5` | [`README.md`](README.md) "Status" (the link that was actually tested), `Gateway/README.md` on the `Gateway` branch |

The link was verified on option B, so the real locker is probably wired that
way. Check on the Pi: `grep -E 'NODE_SERIAL_PORT' ~/iot-locker/Gateway/.env`
and `pinctrl get 12-15`. Draw the one in use, and then fix the docs that name
the other (start with `wiring.md` §7).

The ESP32 pins don't change between the options: always GPIO 1 and 2.

## 9. Checklist before you call the drawing done

- [ ] Every module pin is drawn, connected or marked no-connect.
- [ ] Nothing on the ESP32 side touches a 5 V net except the servo red wires.
- [ ] The ESP32's `5V` pin is marked no-connect.
- [ ] `GND` joins the ESP32, the servo supply and the Pi, and the sheet says so.
- [ ] The 1000 µF capacitor shows its polarity.
- [ ] Each door's reed and servo carry the same door name.
- [ ] The UART wires cross: TX to RX.
- [ ] The Pi UART option (§8) is confirmed on the real Pi.
- [ ] The PIR and relay GPIOs (§7.1) match the Pi's `.env`.
- [ ] The relay's contact side and the fill light's supply are labelled.
- [ ] Every pin shows both its GPIO number and its header pin.

## 10. Things the drawing will expose (open points)

Hand these to the owning part once the drawing is done. Don't fix them from the
drawing.

- The Pi UART pins are written two ways (§8).
- The Pi's `PIR_PIN` and `LIGHT_LED_PIN` aren't written down anywhere.
- The fill light and its supply aren't documented.
- The VL53L0X exists only on the `Gateway` branch, not in the root
  `README.md` architecture yet.
- No latch has a limit switch, so the servo fault bit can never be set
  (`README.md` "To be done").
- The sketch comments call the link "UART2", but the code uses the `Serial1`
  object (`node_firmware.ino`, `Link`). The pins are right either way. Only the
  name differs.
