# Locker protocol

This file is the contract between the three programs that run the locker:

- the **ESP32 node** (servos, reed switches, load cells, per-slot LEDs),
- the **Pi gateway** (camera, PIR, light sensor, IMU, and maybe the LED matrix),
- the **backend** (the MQTT broker, the bridge and the API on the cloud VM).

If you change a message, change this file **and** both sides in the same change. Backend setup and testing (broker users, certificates, `watch_all`) stay in `Backend/mqtt.md`. This file only says what is sent.

## 1. Overview

```mermaid
flowchart LR
  esp["ESP32 node<br/>servos, reeds,<br/>load cells, LEDs"]
  pi["Pi gateway<br/>camera, PIR,<br/>light, IMU"]
  broker["Broker<br/>(cloud VM)"]
  be["Bridge, API"]
  esp <-->|"UART, binary frames (§3)"| pi
  pi <-->|"MQTT over TLS :8883 (§2)<br/>clients: gateway, node"| broker
  broker <--> be
```

A door unlock, end to end:

```mermaid
sequenceDiagram
  participant B as Bridge
  participant P as Pi (node client)
  participant E as ESP32
  B->>P: locker/node/cmd {request_id, cmd: unlock, door, ttl_s}
  P->>E: CMD (seq=n)
  E-->>P: LINK_ACK n
  E->>P: RESULT (cmd_seq=n, locked=0, code=0)
  P-->>E: LINK_ACK
  P->>B: locker/node/ack {request_id, state: unlocked, ok: true}
  Note over E: door opened, then closed
  E->>P: DOOR (open), DOOR (closed)
  P->>B: locker/node/door ×2
  E->>P: RESULT (cmd_seq=0, locked=1)
  P->>B: locker/node/ack {request_id: null, state: locked}
```

- **One ESP32 controls both slots.** It never touches the network: it has no Wi-Fi, no TLS and no clock. It talks only to the Pi, over a serial line, using compact binary frames (§3).
- **The Pi is the only device on the internet.** It connects **out** to the broker with two MQTT clients:
  - `gateway`: its own sensors and the face pickup (`locker/gateway/*`).
  - `node`: it stands in for the ESP32 and translates the serial frames into the `locker/node/*` messages the bridge already expects (§4). The backend doesn't change.
- **Doors are safe without the network.** The ESP32 enforces the interlock and relocks on its own timer, even when the Pi or the internet is down. The bridge also checks the interlock before every unlock.
- **Fail-secure:** if anything is unknown, missing or late, the door stays locked.

### Names used everywhere

| Name | Meaning |
|---|---|
| slot / compartment `1`, `2` | The two parcel compartments. Slot 1 is the top one. |
| door `c1_out`, `c1_in`, `c2_out`, `c2_in` | The outside (courier) door and the inside (office) door of each slot. On the serial line they are door index `0`, `1`, `2`, `3`, in that order. |
| `closed` | The reed switch sees the door shut. |
| `locked` / `unlocked` | The servo latch position, as reported by the ESP32. |
| `ts` | Send time as ISO 8601 UTC, for example `2026-11-09T17:20:00.123+00:00`. On MQTT messages the Pi adds it. Serial frames have no time. |

## 2. Pi ↔ backend (MQTT)

### 2.1 Connection

| | `gateway` client | `node` client |
|---|---|---|
| Host, port | `MQTT_HOST` (the VM's domain name, not its IP), `8883`, TLS | same |
| Username / client ID | `gateway` / `gateway` | `node` / `node` |
| Session | persistent (`clean_session=False`), so commands queued while offline arrive on reconnect | clean session. A stale unlock must never run late. |
| Last will | `locker/gateway/status` `{"online": false}`, QoS 1, retained | `locker/node/status` `{"online": false}`, QoS 1, retained |
| Right after connecting | publish `status` `{"online": true, ...}`, retained, then subscribe | same |

- All payloads are UTF-8 JSON objects. Every message from the Pi has a `ts`.
- The broker's ACL (`Backend/mosquitto/acl`) only lets each user publish and read its own topics below. **Anything else is dropped silently**, so spell topics exactly as written.
- Never run two clients with the same client ID. The second one kicks the first off, and with `gateway`'s persistent session it also takes the queued commands.

### 2.2 Gateway topics (`gateway` client)

| Topic | Direction | QoS / retain | Sent when |
|---|---|---|---|
| `locker/gateway/status` | Pi → bridge | 1 / retained, and the last will | on connect, and by the broker when the connection drops |
| `locker/gateway/waiting` | bridge → Pi | 1 / retained | every time a parcel is stored or collected (replaces the whole list) |
| `locker/gateway/enroll/cmd` | bridge → Pi | 1 / no | a user enrolls or deletes their face |
| `locker/gateway/enroll/progress` | Pi → bridge | 1 / no | the answer to each `enroll/cmd` |
| `locker/gateway/face` | Pi → bridge | 1 / no | once per face attempt |
| `locker/gateway/feedback` | bridge → Pi | 1 / no | after an attempt that passed: whether the door was opened |
| `locker/gateway/presence` | Pi → bridge | 0 / no | when the PIR state changes |
| `locker/gateway/light` | Pi → bridge | 0 / no | every `LIGHT_EVERY_S` (5 s) |
| `locker/alert/face_failures`, `locker/alert/liveness_unavailable` | Pi → bridge | 1 / no | see §2.4 |

**`locker/gateway/status`**
```json
{"online": true, "fw": "0.1.0", "camera": "ok", "liveness_service": "ok", "ts": "..."}
```
`camera` and `liveness_service` are `"ok"` or `"down"`. The last will is just `{"online": false}`.

**`locker/gateway/waiting`**
```json
{"waiting": [{"order_id": 12, "user_id": 7, "compartment": 1}], "ts": "..."}
```
These are the parcels waiting for pickup. The Pi compares faces **only** against these `user_id`s, and an empty list lets the camera sleep. Because the message is retained, the Pi gets the current list as soon as it connects.

**`locker/gateway/enroll/cmd`**
```json
{"request_id": "r-91", "cmd": "fetch", "user_id": 7, "url": "https://<domain>/api/gateway/enroll/<token>"}
{"request_id": "r-92", "cmd": "delete", "user_id": 7}
{"request_id": "r-93", "cmd": "capture", "user_id": 7}
```
- `fetch`: `GET url` once. It is a one-time link that expires after 2 minutes and returns `{"photos": ["<base64 jpeg>", ...]}`. The Pi keeps only the face embeddings and never stores the photos.
- `delete`: remove that user's embeddings. A delete always wins over a `fetch` that is still running.
- `capture`: enroll with the Pi camera. This isn't built yet, so the Pi answers `failed` with `not_built`.

**`locker/gateway/enroll/progress`**
```json
{"request_id": "r-91", "user_id": 7, "state": "done", "stored": 3, "reason": null, "ts": "..."}
```
`state` is `"done"` or `"failed"`. `reason` is set only when `state` is `"failed"`. It is one of `fetch_failed`, `no_face_found`, `deleted` or `not_built`.

**`locker/gateway/face`**
```json
{"attempt_id": "6f1c1b3e-...", "attempt": 1, "compared": 2, "best_user_id": 7, "score": 0.42,
 "match": false, "liveness": {"result": "skipped"}, "final": false, "ts": "..."}
```
| Field | Meaning |
|---|---|
| `attempt_id` | A new UUID for every attempt. The bridge ignores duplicates. |
| `attempt` | 1, 2 or 3 within one visit |
| `compared` | How many waiting owners had embeddings to compare against |
| `best_user_id`, `score` | The best cosine similarity, or `null` and `0` if nobody was compared |
| `match` | `score >= MATCH_THRESHOLD` |
| `liveness` | `{"result": "pass"|"fail"|"unavailable"|"skipped", "score"?, "latency_ms"?}`. Liveness runs only after a match, otherwise the result is `skipped`. |
| `final` | The last attempt of this visit: either it passed, or this was attempt 3 |

The bridge unlocks the inside door of the user's oldest stored parcel only when `match` is true, `liveness.result` is `"pass"`, and `best_user_id` has a stored parcel.

**`locker/gateway/feedback`**
```json
{"attempt_id": "6f1c1b3e-...", "result": "unlocked", "compartment": 1}
```
`result` is `"unlocked"` (the node acked the unlock) or `"denied"` (no stored parcel, the slot is busy, or the interlock refused). The Pi shows it to the person through an LED or the matrix, and tells the ESP32 which slot to light up (§3.4 `LED`).

**`locker/gateway/presence`**: `{"present": true, "ts": "..."}`

**`locker/gateway/light`**: `{"lux": 120.5, "led_on": true, "ts": "..."}`. `led_on` is the face LED. The Pi decides "dark" only from readings taken with that LED off.

### 2.3 Node topics (`node` client, translated from the ESP32)

| Topic | Direction | QoS / retain | Sent when | Comes from |
|---|---|---|---|---|
| `locker/node/cmd` | bridge → Pi | 1 / no | the bridge wants a latch moved | → serial `CMD` |
| `locker/node/ack` | Pi → bridge | 1 / no | the result of a `cmd`, or a relock the ESP32 did by itself | serial `RESULT` |
| `locker/node/door` | Pi → bridge | 1 / no | every reed switch change | serial `DOOR` |
| `locker/node/telemetry` | Pi → bridge | 0 / no | every 1 s | serial `STATE` + the Pi's IMU |
| `locker/node/status` | Pi → bridge | 1 / retained, and the last will | serial link up or down, the Pi connects or drops | serial `HELLO` / link timeout |
| `locker/alert/<type>` | Pi → bridge | 1 / no | see §2.4 | serial `ALERT` + the Pi's IMU |

**`locker/node/cmd`**
```json
{"request_id": "u-5501", "cmd": "unlock", "door": "c1_out", "ttl_s": 60}
```
`cmd` is `"unlock"` or `"lock"`. `ttl_s` is how long the latch stays open if nobody opens the door. After that, the ESP32 relocks by itself.

**`locker/node/ack`**
```json
{"request_id": "u-5501", "door": "c1_out", "state": "unlocked", "ok": true, "reason": null, "ts": "..."}
{"request_id": "u-5501", "door": "c1_out", "state": "locked", "ok": false, "reason": "interlock", "ts": "..."}
{"request_id": null, "door": "c1_out", "state": "locked", "ok": true, "reason": null, "ts": "..."}
```
- `state` is the latch position **after** the command.
- `reason` is set only when `ok` is false. It is one of `interlock`, `door_open` or `fault`.
- `request_id: null` is a relock the ESP32 did by itself: the door closed after being opened, or `ttl_s` ran out.
- **The bridge waits only 5 s** (`ACK_TIMEOUT_S`). The Pi must answer within that time, even when the ESP32 doesn't (§5).

**`locker/node/door`**: `{"door": "c1_in", "closed": false, "ts": "..."}`

**`locker/node/telemetry`**
```json
{"weight_g": {"1": 850, "2": 0},
 "doors": {"c1_out": true, "c1_in": true, "c2_out": true, "c2_in": true},
 "locks": {"c1_out": "locked", "c1_in": "locked", "c2_out": "locked", "c2_in": "locked"},
 "tilt_deg": 0.8, "shake": false, "ts": "..."}
```
- Always send **both slots and all four doors in one message**. The bridge replaces its whole view with each telemetry message, and a missing door counts as "not closed", which blocks unlocks.
- `weight_g` is grams after tare, as a whole number. The bridge decides "parcel in" from 2 s of steady readings.
- `tilt_deg` and `shake` come from the Pi's IMU, not from the ESP32.
- If the serial link is down, the Pi stops sending telemetry rather than send stale values.

**`locker/node/status`**
```json
{"online": true, "fw": "0.1.0", "ts": "..."}
```
`fw` is the ESP32's firmware version, taken from `HELLO`. The node is online only when the Pi is connected **and** the serial link is up. The Pi publishes `{"online": false}` (retained) itself when the link times out. The broker publishes the last will when the Pi itself drops.

### 2.4 Alerts

`locker/alert/<type>`, QoS 1, not retained:
```json
{"type": "forced_door", "door": "c2_out", "detail": "door opened while latch locked", "ts": "..."}
```
`door` is `null` when the alert isn't about one door. The bridge stores every alert, posts it to Discord and shows it on the admin Alerts page.

| `type` | Sent by | When |
|---|---|---|
| `forced_door` | node client (serial `ALERT`) | a reed switch opens while that latch is locked |
| `door_left_open` | node client (serial `ALERT`) | a door stays open longer than `DOOR_OPEN_ALERT_S` (60 s) |
| `interlock_fault` | node client (serial `ALERT`) | both doors of one slot read open, or a latch doesn't reach its position |
| `tamper` | node client (Pi IMU) | tilt above `TILT_ALERT_DEG` or a shake. Rate-limited to one alert per 60 s. |
| `face_failures` | gateway client | 3 failed face attempts in one visit. The camera then pauses for 30 s. |
| `liveness_unavailable` | gateway client | the liveness check couldn't run, so the unlock is refused |

> The bridge also sends `no_weight` and `bad_codes`. Those come from the backend itself, not from the locker. The `alerts` table only accepts these eight types (`Backend/schema.sql`), so a new type needs a schema change first. Serial link problems aren't an alert: they show up as `locker/node/status` `{"online": false}`, and the bridge posts its own offline card for that.

## 3. ESP32 ↔ Pi (serial)

### 3.1 Physical link

- UART, **115200 baud, 8N1**, 3.3 V logic. It can be the USB cable or the GPIO UART pins. The pins are documented in the ESP32 and Pi docs, not here.
- The ESP32 is the only one that knows the hardware. The Pi only knows door indexes `0` to `3` and slot indexes `0` and `1`.
- Bandwidth isn't tight: a 12-byte `STATE` frame at 10 Hz uses about 1% of the link. Binary frames are used because they are easy to parse on the ESP32 and have a checksum, and because they don't depend on JSON string formatting.

### 3.2 Frame format

Every frame on the wire is **[COBS](https://en.wikipedia.org/wiki/Consistent_Overhead_Byte_Stuffing)-encoded, followed by one `0x00` byte**. COBS removes every `0x00` from the data, so `0x00` always marks the end of a frame. After line noise or a reboot, the receiver throws away bytes up to the next `0x00` and continues from there.

After COBS decoding, a frame is:

| Offset | Size | Field | Notes |
|---|---|---|---|
| 0 | 1 | `type` | §3.4. `0x01`–`0x7F` go from the ESP32 to the Pi, `0x80`–`0xFE` from the Pi to the ESP32, and `0x00` is `LINK_ACK` in both directions. |
| 1 | 1 | `seq` | Sender's counter, `1`–`255`, wraps from `255` back to `1`. `0` is never used. |
| 2 | n | payload | Fixed length for each `type` |
| 2+n | 2 | `crc` | CRC-16/CCITT-FALSE (poly `0x1021`, init `0xFFFF`) over `type`, `seq` and the payload, little-endian |

Multi-byte numbers are **little-endian**. `i16` is signed, `u8` is unsigned. The largest frame is 10 bytes before COBS encoding.

### 3.3 Reliability

Each frame type is either **R** (reliable) or **U** (unreliable):

- **R frames** must be answered with `LINK_ACK` carrying their `seq`.
  - The sender has only one R frame in flight at a time.
  - If no `LINK_ACK` arrives within **100 ms**, the sender resends the same frame with the same `seq`, up to **5 times**.
  - If it still gets no answer, it gives up and treats the link as down (§5).
- **U frames** (`STATE`, `LINK_ACK`) are never acked or resent. The next one replaces them.
- **Duplicates:** the receiver remembers the last R `seq` it got from the other side. If the same `seq` arrives again, it sends `LINK_ACK` again but doesn't act on the frame a second time. That way a resent `CMD` never moves a servo twice.
- **Ordering:** the ESP32 sends `DOOR` and `RESULT` frames in the order the events happened.

### 3.4 Frame types

**Both directions**

| type | Name | Payload | Class |
|---|---|---|---|
| `0x00` | `LINK_ACK` | `acked_seq u8` | U |

**ESP32 → Pi**

| type | Name | Payload (bytes) | Class | When |
|---|---|---|---|---|
| `0x01` | `HELLO` | `proto u8`, `fw_major u8`, `fw_minor u8`, `fw_patch u8`, `reset_reason u8` (5) | R | at boot, repeated until acked |
| `0x02` | `STATE` | `w1 i16`, `w2 i16`, `closed u8`, `locked u8`, `faults u8` (7) | U | every 100 ms (10 Hz) |
| `0x03` | `DOOR` | `door u8`, `closed u8` (2) | R | on every reed switch change, after debounce |
| `0x04` | `RESULT` | `cmd_seq u8`, `door u8`, `locked u8`, `code u8` (4) | R | after every `CMD`, and on every relock the ESP32 does by itself |
| `0x05` | `ALERT` | `alert u8`, `door u8` (2) | R | §2.4 |

- **`HELLO`**: `proto` is the version of this serial protocol, currently **`1`**. `reset_reason` is the ESP-IDF `esp_reset_reason()` value. After a `HELLO`, the Pi assumes every latch is locked, because the ESP32 always boots locked.
- **`STATE`**: `w1` and `w2` are slot 1 and slot 2 weights in grams after tare. `closed` and `locked` are bitfields where bit *i* stands for door *i*, and `1` means closed or locked. `faults` has bit 0 set for a slot 1 load cell fault, bit 1 for a slot 2 load cell fault, and bit 2 for a servo fault. If a slot's fault bit is set, the Pi leaves that slot out of `weight_g`. It never sends `null`, because the bridge can't store or compare it.
- **`RESULT`**:
  - `cmd_seq` is the `seq` of the `CMD` this answers. It is `0` when the ESP32 relocked by itself, and the Pi then sends `request_id: null`.
  - `locked` is the latch position after the command: `1` for locked, `0` for unlocked.
  - `code`: `0` ok, `1` interlock, `2` door_open, `3` fault, `4` bad_request (an unknown `op` or a door greater than 3).
- **`ALERT`**: `alert` is `1` forced_door, `2` door_left_open or `3` interlock_fault. `door` is `0`–`3`, or `0xFF` for none.

**Pi → ESP32**

| type | Name | Payload (bytes) | Class | Meaning |
|---|---|---|---|---|
| `0x81` | `CMD` | `op u8`, `door u8`, `ttl_s u8` (3) | R | `op` `0` lock, `1` unlock. `ttl_s` from 1 to 255, and `0` means 60. |
| `0x82` | `LED` | `slot u8`, `pattern u8` (2) | R | per-slot LED: `0` off, `1` on, `2` slow blink (1 Hz), `3` fast blink (4 Hz) |
| `0x83` | `TARE` | `slot u8` (1) | R | zero that slot's load cell now (only with both of its doors closed) |

- **Who owns the slot LEDs:** by default, the ESP32 lights a slot's LED while either of its latches is unlocked. An `LED` frame overrides that until the next latch change, for example to blink the slot that a face pickup opened.
- `ponytail:` the LED color isn't decided yet. Add a `color` byte (and bump `proto`) once the LED hardware is chosen.

### 3.5 Rules the ESP32 enforces by itself

These hold even when the Pi is off.

- **Interlock:** it unlocks a door only if both doors of that slot are closed **and** the other latch of the slot is locked. Otherwise it answers `RESULT` with code `1` and doesn't move the servo.
- **Unlock window:** it relocks after `ttl_s` if the door was never opened. If the door was opened, it relocks once the door closes again. Each relock is sent as `RESULT` with `cmd_seq = 0`.
- **Boot:** it starts with every latch locked and sends `HELLO`.
- **Forced door:** if a reed switch opens while its latch is locked, it sends `ALERT` `forced_door`.

## 4. How the Pi translates

| From | To |
|---|---|
| `locker/node/cmd` | `CMD`. The Pi remembers `seq → request_id` and the door. |
| `RESULT` (`cmd_seq` matches a pending command) | `locker/node/ack` with that `request_id`. `ok` is true when `code` is `0`. `reason` comes from `code` (`1`→`interlock`, `2`→`door_open`, `3`/`4`→`fault`). |
| `RESULT` (`cmd_seq = 0`) | `locker/node/ack` with `request_id: null`, `ok: true` |
| `DOOR` | `locker/node/door` straight away (QoS 1) |
| `STATE` (latest one, every 1 s) + the IMU | `locker/node/telemetry` |
| `ALERT` | `locker/alert/<type>` |
| `HELLO` (`proto` matches) | `locker/node/status` `{"online": true, "fw": "<major.minor.patch>"}` |
| `locker/gateway/feedback` `unlocked` | `LED` `slot = compartment − 1`, pattern `3`, for 5 s |

## 5. Error handling

| Situation | What happens |
|---|---|
| Serial frame with a bad CRC, bad COBS or the wrong length for its type | Dropped without acking, so the sender resends it. The Pi counts the bad frames and logs the count every 100. |
| Unknown frame `type` | An R frame is acked and then ignored. The Pi logs it once per type. |
| `HELLO.proto` isn't `1` | The Pi sends no `CMD`, publishes `locker/node/status` `{"online": false, "reason": "proto <n>"}`, and logs it. |
| No valid frame from the ESP32 for `LINK_TIMEOUT_S` (1 s) | The Pi publishes `locker/node/status` `{"online": false}`, stops sending telemetry, and answers every pending and new `locker/node/cmd` with `ok: false`, `reason: "fault"`. When frames come back, it waits for the next `STATE` and then publishes `online: true`. |
| `CMD` gets no `RESULT` within 1 s (the link acked, but the servo didn't report) | The Pi publishes `locker/node/ack` with `ok: false`, `reason: "fault"`, `state: "locked"`. If a late `RESULT` arrives, it is still forwarded with `request_id: null`, so the bridge learns the real latch position. |
| An R frame isn't acked after 5 tries | The sender treats the link as down (row above). The ESP32 keeps running its own rules (§3.5). |
| The Pi loses the broker | The broker publishes both last wills, and the bridge shows the gateway and the node as offline. The ESP32 keeps the doors safe. Telemetry is dropped while offline (QoS 0). The Pi doesn't queue old `cmd`s: the `node` client uses a clean session. |
| `locker/node/cmd` arrives for a door the Pi doesn't know | `ack` with `ok: false`, `reason: "fault"` |
| MQTT payload isn't valid JSON, or a field is missing | Logged and ignored. Commands from the bridge always come with every field. |
| Liveness can't run | `liveness.result: "unavailable"`, the unlock is refused, and `locker/alert/liveness_unavailable` is sent. The person picks up with the link instead. |
| Weight reading is impossible (a load cell fault bit is set) | That slot is left out of `weight_g`. Never send `null`: the database column is `NOT NULL`, and `settled_weight()` can't compare `None`. Without a reading, the bridge won't assign the slot or mark a parcel stored or collected. |

## 6. Timings and tuning knobs

| Name | Value | Where |
|---|---|---|
| `ACK_TIMEOUT_S` | 5 s | bridge: how long it waits for `node/ack` |
| `TTL_S` | 60 s | bridge: the unlock window sent in `cmd` |
| `STABLE_S`, `STABLE_TOL_G`, `PRESENT_G` | 2 s, 5 g, 20 g | bridge: "parcel in" means steady at 20 g or more above empty |
| `STATE` rate | 10 Hz | ESP32 |
| telemetry rate | 1 Hz | Pi |
| R-frame resend | 100 ms × 5 | both ends of the serial link |
| `CMD` → `RESULT` limit | 1 s | Pi |
| `LINK_TIMEOUT_S` | 1 s | Pi |
| `DOOR_OPEN_ALERT_S` | 60 s | ESP32 |
| reed debounce | 50 ms | ESP32 |
| `TILT_ALERT_DEG` | 15° | Pi |
| `MATCH_THRESHOLD`, face attempts, pause | tune with the model, 3, 30 s | Pi |

## 7. Changing this protocol

- **MQTT:** add new fields rather than renaming them. Receivers ignore fields they don't know. A new topic also needs an `acl` line, and Mosquitto has to be restarted, because it reads the ACL only at startup.
- **Serial:** any change to a payload's length or meaning bumps `proto` in `HELLO`. Flash the ESP32 and update the Pi together.
- Note every change at the end of this file, with the date and a short line.

## 8. Open points

- `Backend/mqtt.md` §7 still describes the ESP32 on Wi-Fi going straight to the broker. That part is replaced by this file: the Pi now logs in as `node`. The rest of the backend doesn't change.
- `tilt_deg`, `shake` and `tamper` used to come from the ESP32. They now come from the Pi's IMU, but they use the same fields, so the bridge doesn't change.
- Liveness: `Gateway/gateway.py` calls a cloud `LIVENESS_URL`, but the face model work runs liveness on the Pi. Decide on one, then update `status.liveness_service`.
- LED matrix (courier display): only if it gets built. It would be local to the Pi, so it adds no protocol.

## Changelog

- 2026-11-09: a load cell fault leaves the slot out of `weight_g` instead of sending `null`.
- 2026-11-09: first version. Gathers the MQTT topics from `Backend/mqtt.md` and adds the serial link between the ESP32 and the Pi.
