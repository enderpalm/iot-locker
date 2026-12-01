# Locker protocol

This file is the contract between the three programs that run the locker:

- the **ESP32 node** (servos, reed switches, load cells, per-slot LEDs),
- the **Pi gateway** (camera, VL53L0X ToF / PIR, BH1750 light sensor, optional fill-light relay, MPU6050 IMU, MAX7219 LED matrix, and the face AI),
- the **backend** (the MQTT broker, the bridge, the API, and the optional `Liveness/` cloud liveness service).

If you change a message, change this file **and** both sides in the same change. Backend setup and testing (broker users, certificates, `watch_all`) stay in `Backend/mqtt.md`. This file only says what is sent.

Contents: §1 overview · §2 Pi ↔ backend (MQTT and HTTPS) · §3 ESP32 ↔ Pi (UART) · §4 how the Pi translates · §5 error handling · §6 timings · §7 sequence diagrams · §8 changing this protocol · §9 open points.

## 1. Overview

```mermaid
flowchart LR
  esp["ESP32 node<br/>servos, reeds,<br/>load cells, LEDs"]
  pi["Pi gateway<br/>camera, ToF/PIR, light,<br/>IMU, LED matrix, face AI"]
  broker["Broker<br/>(cloud VM)"]
  be["Bridge, API"]
  esp <-->|"UART, binary frames (§3)"| pi
  pi <-->|"MQTT over TLS :8883 (§2.1-2.4)<br/>one client: gateway"| broker
  pi -->|"HTTPS, outgoing only (§2.5)<br/>enroll photos, cloud liveness"| be
  broker <--> be
```

A door unlock, end to end:

```mermaid
sequenceDiagram
  participant B as Bridge
  participant P as Pi
  participant E as ESP32
  B->>P: locker/node/cmd {request_id, cmd: unlock, door, ttl_s, ts}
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

- **One ESP32 controls both slots.** It never touches the network: it has no Wi-Fi, no TLS and no clock. It talks only to the Pi, over UART, using compact binary frames (§3).
- **The Pi is the only device on the internet.** It runs one program (`gateway.py`, a systemd service) and connects **out** to the broker with **one MQTT client**, `gateway`. That client publishes the Pi's own topics (`locker/gateway/*`) and stands in for the ESP32 on the `locker/node/*` topics (§4), so the backend sees the same topics as if the ESP32 were on the network.
- **Doors are safe without the network.** The ESP32 enforces the interlock and relocks on its own timer, even when the Pi or the internet is down. The bridge also checks the interlock before every unlock.
- **Fail-secure:** if anything is unknown, missing or late, the door stays locked.
- **Nothing connects in to the locker.** The Pi only makes outgoing connections: MQTT to the broker, and two kinds of HTTPS request to the API (§2.5).

### Names used everywhere

| Name | Meaning |
|---|---|
| slot / compartment `1`, `2` | The two parcel compartments. Slot 1 is the top one. On the serial line they are slot index `0`, `1`. |
| door `c1_out`, `c1_in`, `c2_out`, `c2_in` | The outside (courier) door and the inside (office) door of each slot. On the serial line they are door index `0`, `1`, `2`, `3`, in that order. |
| `closed` | The reed switch sees the door shut. |
| `locked` / `unlocked` | The servo latch position, as reported by the ESP32. |
| `ts` | Send time as ISO 8601 UTC, for example `2026-11-09T17:20:00.123+00:00`. Every MQTT message has one: the Pi adds it to its messages, and the bridge adds it to its own. Serial frames have no time. |
| `request_id` | A string chosen by whoever sends a command. The answer carries the same value. |

## 2. Pi ↔ backend

### 2.1 MQTT connection

| | `gateway` client (the only one on the Pi) |
|---|---|
| Host, port | `MQTT_HOST` (the VM's domain name, not its IP), `8883`, TLS |
| Username / client ID | `gateway` / `gateway` |
| Session | persistent (`clean_session=False`), so `enroll/cmd` queued while the Pi is offline arrives on reconnect |
| Subscriptions | `locker/gateway/waiting`, `feedback`, `enroll/cmd` at QoS 1. `locker/node/cmd` at **QoS 0**, so the persistent session never queues an unlock while the Pi is offline. |
| Last will | `locker/gateway/status` `{"online": false}`, QoS 1, retained |
| Right after connecting | publish `locker/gateway/status` `{"online": true, ...}` (retained), subscribe, then publish the current `locker/node/status` (retained) |

- All payloads are UTF-8 JSON objects.
- The broker's ACL (`Backend/mosquitto/acl`) only lets each user publish and read its own topics. **Anything else is dropped silently**, so spell topics exactly as written.
- Never run two clients with the ID `gateway`. The second one kicks the first off and takes its queued commands.
- There is one last will, for the gateway. When it fires, the bridge itself publishes `locker/node/status` `{"online": false}` (retained), because the node can't be reached without the Pi. The Pi republishes the real node status when it comes back, and again every `STATUS_EVERY_S` (30 s).

### 2.2 Gateway topics

| Topic | Direction | QoS / retain | Sent when |
|---|---|---|---|
| `locker/gateway/status` | Pi → bridge | 1 / retained, and the last will | on connect, and by the broker when the connection drops |
| `locker/gateway/waiting` | bridge → Pi | 1 / retained | every time a parcel is stored or collected (replaces the whole list) |
| `locker/gateway/enroll/cmd` | bridge → Pi | 1 / no | a user enrolls or deletes their face |
| `locker/gateway/enroll/progress` | Pi → bridge | 1 / no | the answers to each `enroll/cmd` |
| `locker/gateway/face` | Pi → bridge | 1 / no | once per face attempt |
| `locker/gateway/feedback` | bridge → Pi | 1 / no | after an attempt that passed: whether the door was opened |
| `locker/gateway/presence` | Pi → bridge | 0 / no | when presence (VL53L0X ToF / PIR) changes |
| `locker/gateway/light` | Pi → bridge | 0 / no | every `LIGHT_EVERY_S` (5 s) |
| `locker/alert/face_failures`, `liveness_unavailable`, `after_hours_motion` | Pi → bridge | 1 / no | §2.4 |

#### `locker/gateway/status` (Pi → bridge)
```json
{"online": true, "fw": "0.2.0", "camera": "ok", "liveness_service": "ok", "liveness_cloud": "ok",
 "model": "yunet-2023mar+sface-2021dec+minifas-1", "ts": "..."}
```
| Field | Type | Meaning |
|---|---|---|
| `online` | bool | `true` here. The last will is just `{"online": false}`. |
| `fw` | string | The gateway program's version |
| `camera` | `"ok"` \| `"down"` | The camera opened and gave a frame at startup |
| `liveness_service` | `"ok"` \| `"down"` | The **local** liveness model loaded. When it's `down`, every face attempt that matches ends in `unavailable`. |
| `liveness_cloud` | `"ok"` \| `"down"` \| `"off"` | The cloud liveness check (§2.5.2) answered at startup. `off` means `LIVENESS_URL` is empty. |
| `model` | string | Tag of the face models in use. Embeddings made with another tag are never compared (§2.6). |

#### `locker/gateway/waiting` (bridge → Pi)
```json
{"waiting": [{"order_id": 12, "user_id": 7, "compartment": 1}], "ts": "..."}
```
These are the parcels waiting for pickup. The Pi compares faces **only** against these `user_id`s, and an empty list lets the camera sleep. Because the message is retained, the Pi gets the current list as soon as it connects.

#### `locker/gateway/enroll/cmd` (bridge → Pi)
```json
{"request_id": "r-91", "cmd": "fetch",         "user_id": 7, "url": "https://<domain>/api/gateway/enroll/<token>", "ts": "..."}
{"request_id": "r-92", "cmd": "delete",        "user_id": 7, "ts": "..."}
{"request_id": "r-93", "cmd": "capture",       "user_id": 7, "frames": 5, "ts": "..."}
{"request_id": "r-94", "cmd": "imu_calibrate", "ts": "..."}
```
| `cmd` | What the Pi does |
|---|---|
| `fetch` | Web enrollment. `GET url` once (§2.5.1), embed each photo in memory, keep only the embeddings, drop the photos. |
| `delete` | Remove that user's embeddings. A delete always wins over a `fetch` or `capture` that is still running. No `progress` answer. |
| `capture` | Enrollment at the locker, with an admin at the desk. Take up to `frames` shots with the Pi camera. Each shot must pass the quality check and the **local** liveness check, otherwise the Pi shows a hint and retries. Refused with `busy` while the camera is in a face pickup. |
| `imu_calibrate` | Sample the MPU6050 at rest (~1 s), store the gravity baseline in `imu_baseline.json`, and answer `enroll/progress` with `state: "done"`. |

#### `locker/gateway/enroll/progress` (Pi → bridge)
```json
{"request_id": "r-93", "user_id": 7, "state": "capturing", "step": 2, "of": 5, "hint": "move closer", "ts": "..."}
{"request_id": "r-91", "user_id": 7, "state": "done", "stored": 3, "model": "yunet-2023mar+sface-2021dec+minifas-1", "reason": null, "ts": "..."}
{"request_id": "r-91", "user_id": 7, "state": "failed", "stored": 0, "reason": "no_face_found", "ts": "..."}
```
| Field | Type | Meaning |
|---|---|---|
| `state` | `"capturing"` \| `"done"` \| `"failed"` | `capturing` is sent only for `capture`, once per shot. Every `fetch` and `capture` ends with exactly one `done` or `failed`. |
| `step`, `of`, `hint` | int, int, string \| null | `capturing` only. `hint` is shown to the admin: `"look at the camera"`, `"move closer"`, `"too dark"`, `"hold still"`, `"one face only"`, or `null` when the shot was good. |
| `stored` | int | Embeddings kept for the user (`done`), or `0` |
| `model` | string | `done` only: the model tag the embeddings were made with |
| `reason` | string \| null | `failed` only: `fetch_failed`, `no_face_found`, `multiple_faces`, `low_quality`, `spoof` (capture shots failed liveness), `busy`, `deleted`, or `not_built` |

#### `locker/gateway/face` (Pi → bridge)
```json
{"attempt_id": "6f1c1b3e-...", "attempt": 1, "compared": 2, "best_user_id": 7, "score": 0.52, "match": true,
 "liveness": {"result": "pass", "stage": "cloud", "score": 0.91, "local_score": 0.64, "latency_ms": 840},
 "final": true, "fps": 6.5, "latency_ms": 1210, "ts": "..."}
```
| Field | Type | Meaning |
|---|---|---|
| `attempt_id` | UUID string | A new UUID for every attempt. The bridge ignores duplicates. |
| `attempt` | int | 1, 2 or 3 within one visit |
| `compared` | int | How many waiting owners had embeddings to compare against |
| `best_user_id`, `score` | int \| null, float | The best cosine similarity, or `null` and `0` if nobody was compared |
| `match` | bool | `score >= MATCH_THRESHOLD` |
| `liveness.result` | `"pass"` \| `"fail"` \| `"unavailable"` \| `"skipped"` | Liveness runs only after a match, otherwise the result is `skipped`. |
| `liveness.stage` | `"local"` \| `"cloud"` | Which check made the decision (§2.6). Missing when `skipped`. |
| `liveness.score` | float | P(real face) from the deciding stage |
| `liveness.local_score` | float | P(real face) from the Pi's model (minimum across `LIVE_FRAMES` frames when multi-frame is enabled). Same as `score` when `stage` is `local`. |
| `liveness.frame_scores` | list[float] | Optional: per-frame local MiniFAS scores when `LIVE_FRAMES > 1` |
| `liveness.latency_ms` | int | Time for the whole liveness step |
| `final` | bool | The last attempt of this visit: either it passed, or this was attempt 3 |
| `latency_ms` | int | Whole attempt, from the start of frame analysis to just before publishing (`liveness.latency_ms` is only the liveness step) |
| `fps` | float (1 decimal) \| null | Frames/s the face pipeline analyzes while the camera is awake, smoothed (`0.7*old + 0.3*instant`). `null` when unknown: first frame, or a gap over `FPS_RESET_S` (2.0 s). Capped by the hardware loop tick (`TICK_S` = 0.2 s, one analysis per tick), so at most about 5. |

The bridge unlocks the inside door of the user's oldest stored parcel only when `match` is true, `liveness.result` is `"pass"`, and `best_user_id` has a stored parcel.

#### `locker/gateway/feedback` (bridge → Pi)
```json
{"attempt_id": "6f1c1b3e-...", "result": "unlocked", "compartment": 1, "ts": "..."}
```
`result` is `"unlocked"` (the node acked the unlock) or `"denied"` (no stored parcel, the slot is busy, or the interlock refused). `compartment` can be `null` with `denied`. The Pi shows it on the LED matrix and tells the ESP32 which slot to blink (§4).

#### `locker/gateway/presence` (Pi → bridge)
`{"present": true, "ts": "..."}`. Triggered by VL53L0X ToF (`dist_mm <= TOF_PRESENT_MM`) and/or PIR after staying active for `PIR_CONFIRM_S`, and stays true for `PIR_HOLD_S` after going inactive.

#### `locker/gateway/light` (Pi → bridge)
`{"lux": 120.5, "ts": "..."}`, from the BH1750 (auto-re-wakes on Power-Down `(0, 0)` or `OSError`). When the optional camera fill-light relay (`LIGHT_LED_PIN`) is ON in the dark, ambient BH1750 reads pause so the fill LED does not skew lux or after-hours alerts.

### 2.3 Node topics (published by the Pi for the ESP32)

| Topic | Direction | QoS / retain | Sent when | Comes from |
|---|---|---|---|---|
| `locker/node/cmd` | bridge → Pi | 1 / no (the Pi subscribes at QoS 0) | the bridge wants a latch moved | → serial `CMD` |
| `locker/node/ack` | Pi → bridge | 1 / no | the result of a `cmd`, or a relock the ESP32 did by itself | serial `RESULT` |
| `locker/node/door` | Pi → bridge | 1 / no | every reed switch change | serial `DOOR` |
| `locker/node/telemetry` | Pi → bridge | 0 / no | every 1 s | serial `STATE` + the Pi's IMU |
| `locker/node/status` | Pi → bridge | 1 / retained | serial link up or down, on every MQTT connect, and every 30 s | serial `HELLO` / link timeout |
| `locker/alert/<type>` | Pi → bridge | 1 / no | §2.4 | serial `ALERT` and `RESULT`, the Pi's IMU |

#### `locker/node/cmd` (bridge → Pi)
```json
{"request_id": "u-5501", "cmd": "unlock",        "door": "c1_out", "ttl_s": 60, "ts": "..."}
{"request_id": "t-1002", "cmd": "tare",          "compartment": 1, "ts": "..."}
{"request_id": "c-1003", "cmd": "imu_calibrate", "ts": "..."}
```
| Field | Type | Meaning |
|---|---|---|
| `cmd` | `"unlock"` \| `"lock"` \| `"tare"` \| `"imu_calibrate"` | `unlock`/`lock` move a latch (`CMD`); `tare` zeroes a slot's load cell (`TARE`); `imu_calibrate` records the Pi IMU's resting gravity vector (`imu_baseline.json`). |
| `door` | door name | `unlock` and `lock` only |
| `compartment` | `1` \| `2` | `tare` only (both doors of that compartment must be closed) |
| `ttl_s` | int, 1–255 | `unlock` only. How long the latch stays open if nobody opens the door. After that, the ESP32 relocks by itself. |
| `ts` | string | Set by the bridge. The Pi **drops** a command whose `ts` is more than `CMD_MAX_AGE_S` (5 s) away from its own clock, so a replayed unlock never opens a door. The Pi's clock must be synced (NTP). |

#### `locker/node/ack` (Pi → bridge)
```json
{"request_id": "u-5501", "door": "c1_out", "state": "unlocked", "ok": true, "reason": null, "ts": "..."}
{"request_id": "u-5501", "door": "c1_out", "state": "locked", "ok": false, "reason": "interlock", "ts": "..."}
{"request_id": null, "door": "c1_out", "state": "locked", "ok": true, "reason": null, "ts": "..."}
```
- `state` is the latch position **after** the command.
- `reason` is set only when `ok` is false. It is one of `interlock`, `door_open` or `fault`.
- `request_id: null` is a relock the ESP32 did by itself: the door closed after being opened, or `ttl_s` ran out.
- **The bridge waits only 5 s** (`ACK_TIMEOUT_S`). The Pi must answer within that time, even when the ESP32 doesn't (§5).

#### `locker/node/door` (Pi → bridge)
`{"door": "c1_in", "closed": false, "ts": "..."}`

#### `locker/node/telemetry` (Pi → bridge)
```json
{"weight_g": {"1": 850, "2": 0},
 "doors": {"c1_out": true, "c1_in": true, "c2_out": true, "c2_in": true},
 "locks": {"c1_out": "locked", "c1_in": "locked", "c2_out": "locked", "c2_in": "locked"},
 "tilt_deg": 0.8, "shake": false, "ts": "..."}
```
- Always send **both slots and all four doors in one message**. The bridge replaces its whole view with each telemetry message, and a missing door counts as "not closed", which blocks unlocks.
- `weight_g` is grams after tare, as a non-negative whole number (negative load-cell drift is clamped to `0` by the Pi in `parse_state()`). The bridge decides "parcel in" from 2 s of steady readings.
- `tilt_deg` and `shake` come from the Pi's MPU6050 (run in accel-only mode, `0x6C=0x07` / `0x6B=0x08`, with auto-re-wake on brownout/sleep), not from the ESP32. `tilt_deg` is the angle between gravity now and the resting baseline in `imu_baseline.json`. `shake` is true if `|‖g‖ − ‖baseline‖| >= SHAKE_G` within the last second.
- If the serial link is down, the Pi stops sending telemetry rather than send stale values.

#### `locker/node/status` (Pi → bridge)
```json
{"online": true, "fw": "0.1.0", "ts": "..."}
{"online": false, "reason": "link_timeout", "ts": "..."}
```
`fw` is the ESP32's firmware version, taken from `HELLO`. `reason` is set only when offline: `link_timeout`, or `proto <n>` (§5). The bridge also publishes `{"online": false}` when the gateway's last will fires (§2.1).

### 2.4 Alerts

`locker/alert/<type>`, QoS 1, not retained:
```json
{"type": "forced_door", "door": "c2_out", "detail": "door opened while latch locked", "ts": "..."}
```
`door` is `null` when the alert isn't about one door. `detail` is free text for people. The bridge stores every alert, posts it to Discord and shows it on the admin Alerts page.

| `type` | Sent by | When |
|---|---|---|
| `forced_door` | Pi, from serial `ALERT` | a reed switch opens while that latch is locked |
| `door_left_open` | Pi, from serial `ALERT` | a door stays open longer than `DOOR_OPEN_ALERT_S` (120 s), once per opening |
| `interlock_fault` | Pi, from serial `ALERT` or a `RESULT` with code `1` | both doors of one slot read open, a latch doesn't reach its position, or the ESP32 refused an unlock |
| `tamper` | Pi, from its IMU | rising edge of tilt ≥ `TILT_ALERT_DEG` or shake (evaluated independently). Shake alerts are suppressed during normal door vibration (`DOOR_SLAM_GRACE_S` after an authorized door edge or while a door is legitimately open). `detail` says which and adds context (`"(in the dark)"` or `"(person present)"`). At most one per `TAMPER_COOLDOWN_S` (60 s). |
| `face_failures` | Pi | 3 failed face attempts in one visit. The camera then pauses for `PAUSE_S` (10 s default). |
| `liveness_unavailable` | Pi | a face matched but no liveness check could decide (§2.6), so the unlock is refused |
| `after_hours_motion` | Pi | PIR is high or VL53L0X detects range movement (`> 30 mm` delta within `TOF_PRESENT_MM`) for `MOTION_CONFIRM_S` within `MOTION_WINDOW_S` while light is below `LUX_DARK`. Once per visit, at most one per `MOTION_ALERT_COOLDOWN_S`. |

> The bridge also sends `no_weight` and `bad_codes`. Those come from the backend itself, not from the locker. The `alerts` table only accepts these nine types (`Backend/schema.sql`), so a new type needs a schema change first. Serial link problems aren't an alert: they show up as `locker/node/status` `{"online": false}`, and the bridge posts its own offline card for that.

### 2.5 HTTPS calls from the Pi

The Pi makes these two calls to the API. Both are outgoing, over TLS, and certificate-checked like MQTT. Image data is only ever in the request or response body, never in a URL.

#### 2.5.1 Fetch enrollment photos: `GET <url from enroll/cmd>`

The URL holds a random one-time token. The API keeps the photos in memory only, and deletes them on the first `GET` or after 2 minutes, whichever comes first.

| Status | Body | The Pi then |
|---|---|---|
| `200` | `{"user_id": 7, "photos": ["<base64 jpeg>", ...]}` | embeds each photo (§2.6), answers `done` or `failed` |
| `410` | `{"error": "link_used", ...}` | answers `failed`, `fetch_failed` |
| other, or no answer in 20 s | | answers `failed`, `fetch_failed` |

#### 2.5.2 Cloud liveness: `POST LIVENESS_URL`

Called only for an attempt that **matched** a waiting owner and whose local liveness score is uncertain (§2.6). This is the project's cloud AI service.

Request:
```http
POST /api/gateway/liveness
Authorization: Bearer <LIVENESS_TOKEN>
Content-Type: application/json

{"attempt_id": "6f1c1b3e-...", "image": "<base64 jpeg>", "local_score": 0.64}
```
| Field | Meaning |
|---|---|
| `image` | **The face crop only**: the detected box widened **2.5×** (reflect-padded to square so a cloud VLM can see phone bezels/fingers/glare around the face) and resized to 256×256 (`INTER_AREA`), as a JPEG of quality 90. Never the full camera frame. *(Local MiniFAS uses the tighter 1.5× crop.)* |
| `local_score` | The Pi's P(real), for the cloud's logs and the evaluation |

Response `200`:
```json
{"live": true, "score": 0.91, "model": "wide_2.7x+tight_98",
 "scores": {"wide_2.7x": 0.91, "tight_98": 0.96}, "latency_ms": 42}
```
- `score` is P(real) (fail-secure `min()` across the loaded models in `Liveness/` — `minifasnet_v2.onnx` 2.7× wide + `best_model_98.onnx` 1.5× tight, plus optional Ollama VLM when configured on GPU). `live` is `score >= CLOUD_LIVE_THRESHOLD` (`0.5`), decided by the server. `scores`, `latency_ms`, and `reason` are optional.
- Any other status, a malformed body, or no answer within `LIVENESS_TIMEOUT_S` (`5 s`) gives `liveness.result: "unavailable"`.
- **The server must not write the image anywhere**: no disk, no database, no request logs. It keeps only `attempt_id`, `score`, `model` and the time.

### 2.6 Face data rules

**Where things live:**

| Data | Where | How long |
|---|---|---|
| Enrollment photos (web) | API memory, then Pi memory | until the Pi fetched them, at most 2 min. Never on disk. |
| Camera frames | Pi memory | the current frame only. Never on disk, never sent. |
| Face crop for cloud liveness | Pi memory, then the request body, then API memory | for one request |
| Face embeddings | **the Pi only**: `embeddings.json` (mode `600`), with the model tag | until `delete`, or until the model changes |
| Enrolled yes/no, attempt scores | backend database | like other history. No images or embeddings. |

**The face pipeline, on the Pi:**

1. **Detect** (YuNet, score ≥ 0.65). Skip the frame if there is no face. If there are several, use the largest.
2. **Quality & close-up distance**: face box at least 80 px wide, sharp enough (`Laplacian var >= SHARP_MIN`, default `25`), bright enough (`mean >= BRIGHT_MIN`, default `30`), IMX708 autofocus `LensPosition <= MAX_LENS_DIOPTERS` (default `4.0 D` ≈ 25 cm), and VL53L0X `dist_mm >= TOF_MIN_MM` (default `250 mm`) — rejecting close-up full-frame phone screens with `"move back"`. Skip the frame if not.
3. **Embed** (SFace): a 128-number unit vector.
4. **Match**: cosine similarity against the embeddings of the waiting owners only (`locker/gateway/waiting`). If a user has several embeddings, take the best one. `match` = best score ≥ `MATCH_THRESHOLD`.
5. **Passive liveness**, only if it matched:
   - Run the **2-scale local MiniFAS ensemble** — `best_model.onnx` (1.5× reflect-padded tight crop, 128×128 RGB `[0..1]`) and `minifasnet_v2.onnx` (2.7× reflect-padded wide crop, 80×80 BGR `[0..255]`) taking `min(tight, wide)` — across `LIVE_FRAMES` consecutive frames (default `3`), and take `min(frame_scores)` as `local_score` so a single lucky spoof frame cannot pass.
   - `local_score` ≥ `LIVE_PASS` (default `0.8`, recommended `0.95` with cloud liveness): `pass`, `stage: "local"`
   - `local_score` < `LIVE_FAIL` (`0.3`): `fail`, `stage: "local"`
   - in between: ask the cloud (§2.5.2) with the wider 2.5× 256×256 crop. Its answer decides, `stage: "cloud"`. If `LIVENESS_URL` is empty, in between counts as `fail`.
   - no local liveness model is loaded, or the cloud can't answer: `unavailable`, plus a `liveness_unavailable` alert
6. Publish `locker/gateway/face`. The bridge decides the unlock.

**Enrollment** uses the same detect, quality and embed steps. Web photos get no liveness check (the user signed in, and it's their own account). Shots captured at the locker must pass the local liveness check. One good photo is enough (single-sample enrollment), and up to 5 are kept.

**Model changes:** embeddings from different models can't be compared, and the photos are gone, so they can't be recomputed. If the Pi starts with a model tag that differs from the one in `embeddings.json`, it drops every embedding and logs it. Everyone then re-enrolls.

## 3. ESP32 ↔ Pi (UART)

### 3.1 Physical link

- UART, **115200 baud, 8N1**, 3.3 V logic, no flow control. On Pi 5 the recommended link is **UART4** (`/dev/ttyAMA4`, `dtoverlay=uart4-pi5`: Pi GPIO 12 TX4 → ESP32 GPIO 2 RX, Pi GPIO 13 RX4 ← ESP32 GPIO 1 TX, common GND), which leaves the Pi serial console on GPIO 14/15 untouched. GPIO 14/15 (`/dev/ttyAMA0`) or USB (`/dev/ttyUSB0`) also work. On the ESP32, use UART2, not UART0, which carries flashing and logs. The exact pins are documented in the ESP32 and Pi docs.
- The ESP32 is the only one that knows the hardware. The Pi only knows door indexes `0` to `3` and slot indexes `0` and `1`.
- Bandwidth isn't tight: a `STATE` frame is 13 bytes on the wire, so at 10 Hz it uses about 1% of the link. Binary frames are used because they are easy to parse on the ESP32 and have a checksum, and because they don't depend on JSON string formatting.

### 3.2 Frame format

Every frame on the wire is **[COBS](https://en.wikipedia.org/wiki/Consistent_Overhead_Byte_Stuffing)-encoded, followed by one `0x00` byte**. COBS removes every `0x00` from the data, so `0x00` always marks the end of a frame. After line noise or a reboot, the receiver throws away bytes up to the next `0x00` and continues from there.

After COBS decoding, a frame is:

| Offset | Size | Field | Notes |
|---|---|---|---|
| 0 | 1 | `type` | §3.4. `0x01`–`0x7F` go from the ESP32 to the Pi, `0x80`–`0xFE` from the Pi to the ESP32, and `0x00` is `LINK_ACK` in both directions. |
| 1 | 1 | `seq` | R frames: the sender's counter, `1`–`255`, wrapping from `255` back to `1`. U frames: always `0`. |
| 2 | n | payload | Fixed length for each `type` |
| 2+n | 2 | `crc` | CRC-16/CCITT-FALSE (poly `0x1021`, init `0xFFFF`, no reflection, no final XOR) over `type`, `seq` and the payload, little-endian. Check value: `"123456789"` → `0x29B1`. |

Multi-byte numbers are **little-endian**. `i16` is signed, `u8` is unsigned. The largest frame is `STATE`: 11 bytes decoded, 13 on the wire. A receive buffer of 32 bytes is enough. A frame longer than that is dropped.

**Examples** (hex, all values checked):

| Frame | Decoded | On the wire |
|---|---|---|
| `CMD` seq 7: unlock `c1_out`, ttl 60 s | `81 07 01 00 3c 4f 08` | `04 81 07 01 04 3c 4f 08 00` |
| `LINK_ACK` for seq 7 | `00 00 07 7b bc` | `01 01 04 07 7b bc 00` |
| `STATE`: 850 g and 0 g, all doors closed and locked, no faults | `02 00 52 03 00 00 0f 0f 00 8e a6` | `02 02 03 52 03 01 03 0f 0f 03 8e a6 00` |

### 3.3 Reliability

Each frame type is either **R** (reliable) or **U** (unreliable):

- **R frames** must be answered with `LINK_ACK` carrying their `seq`.
  - Each side has only one R frame in flight at a time. Later R frames wait in a FIFO queue (at least 16 frames on the ESP32), so events keep their order.
  - If no `LINK_ACK` arrives within **100 ms**, the sender resends the same frame with the same `seq`, up to **5 times**.
  - If it still gets no answer, it gives up and treats the link as down (§5). The ESP32 keeps its queue and starts sending again when a frame from the Pi arrives.
- **U frames** (`STATE`, `LINK_ACK`) are never acked or resent. The next one replaces them.
- **Duplicates:** the receiver remembers the last R `seq` it got from the other side. If the same `seq` arrives again, it sends `LINK_ACK` again but doesn't act on the frame a second time. That way a resent `CMD` never moves a servo twice.
- **Restarts:** `HELLO` (from the ESP32) and `SYNC` (from the Pi) are always acted on, even if their `seq` looks like a duplicate. Receiving one resets the receiver's "last seq" memory for that sender, because a restarted sender counts from `1` again.
- **Ordering:** the ESP32 sends `DOOR` and `RESULT` frames in the order the events happened.

### 3.4 Frame types

**Both directions**

| type | Name | Payload | Class |
|---|---|---|---|
| `0x00` | `LINK_ACK` | `acked_seq u8` (1) | U |

**ESP32 → Pi**

| type | Name | Payload (bytes) | Class | When |
|---|---|---|---|---|
| `0x01` | `HELLO` | `proto u8`, `fw_major u8`, `fw_minor u8`, `fw_patch u8`, `reset_reason u8` (5) | R | at boot, and in answer to `SYNC` |
| `0x02` | `STATE` | `w1 i16`, `w2 i16`, `closed u8`, `locked u8`, `faults u8` (7) | U | every 100 ms (10 Hz). It also serves as the ESP32's heartbeat. |
| `0x03` | `DOOR` | `door u8`, `closed u8` (2) | R | on every reed switch change, after debounce |
| `0x04` | `RESULT` | `cmd_seq u8`, `door u8`, `locked u8`, `code u8` (4) | R | after every `CMD`, and on every relock the ESP32 does by itself |
| `0x05` | `ALERT` | `alert u8`, `door u8` (2) | R | §2.4 |

- **`HELLO`**: `proto` is the version of this serial protocol, currently **`1`**. `reset_reason` is the ESP-IDF `esp_reset_reason()` value. After a boot `HELLO`, the Pi assumes every latch is locked, because the ESP32 always boots locked. A `HELLO` sent in answer to `SYNC` changes nothing on the ESP32: the next `STATE` gives the real latches.
- **`STATE`**:
  - `w1` and `w2` are the slot 1 and slot 2 weights in grams after tare (−32768 to 32767 on the wire; the Pi clamps negative drift `< 0` to `0` before publishing `weight_g`).
  - `closed` and `locked` are bitfields. Bit *i* stands for door *i*, and `1` means closed or locked. Bits 4–7 are `0`.
  - `faults`: bit 0 set means a slot 1 load cell fault, bit 1 a slot 2 load cell fault, bit 2 a servo fault. If a slot's fault bit is set, the Pi leaves that slot out of `weight_g`. It never sends `null`, because the bridge can't store or compare it.
- **`DOOR`**: `closed` is `1` for closed, `0` for open.
- **`RESULT`**:
  - `cmd_seq` is the `seq` of the `CMD` this answers. It is `0` when the ESP32 relocked by itself, and the Pi then sends `request_id: null`.
  - `door` is the door index the command was for.
  - `locked` is the latch position after the command: `1` for locked, `0` for unlocked.
  - `code`: `0` ok, `1` interlock, `2` door_open, `3` fault (the servo didn't reach its position), `4` bad_request (an unknown `op` or a door greater than 3).
- **`ALERT`**: `alert` is `1` forced_door, `2` door_left_open or `3` interlock_fault. `door` is `0`–`3`, or `0xFF` for none.

**Pi → ESP32**

| type | Name | Payload (bytes) | Class | Meaning |
|---|---|---|---|---|
| `0x81` | `CMD` | `op u8`, `door u8`, `ttl_s u8` (3) | R | `op` `0` lock, `1` unlock. `ttl_s` from 1 to 255, and `0` means 60. It is ignored for `lock`. |
| `0x82` | `LED` | `slot u8`, `pattern u8`, `hold_s u8` (3) | R | per-slot LED: `0` off, `1` on, `2` slow blink (1 Hz), `3` fast blink (4 Hz). `hold_s` from 1 to 255 is how long the override lasts. `0` means until the next latch change. |
| `0x83` | `TARE` | `slot u8` (1) | R | zero that slot's load cell now. Answered by the next `STATE`. Ignored unless both doors of the slot are closed. |
| `0x84` | `SYNC` | none (0) | R | the Pi (re)started. The ESP32 answers with `HELLO`. |
| `0x85` | `SERVO` | `door u8`, `op u8`, `angle u8` (3) | R | live servo angle calibration (`door` `0`–`3`, `angle` `0`–`180`°): `op` `0` preview angle, `1` save `unlockedDeg` to NVS, `2` save `lockedDeg` to NVS. |

- **Who owns the slot LEDs:** by default, the ESP32 lights a slot's LED while either of its latches is unlocked. An `LED` frame overrides that for `hold_s`, for example to blink the slot that a face pickup opened.
- `ponytail:` the LED color isn't decided yet. Add a `color` byte (and bump `proto`) once the LED hardware is chosen.

### 3.5 Rules the ESP32 enforces by itself

These hold even when the Pi is off.

- **Interlock:** it unlocks a door only if both doors of that slot are closed **and** the other latch of the slot is locked. Otherwise it answers `RESULT` with code `1` and doesn't move the servo.
- **Unlock window:** it relocks after `ttl_s` if the door was never opened. If the door was opened, it relocks once the door closes again. Each relock is sent as `RESULT` with `cmd_seq = 0`.
- **Boot:** it loads any NVS-memorized servo angles (`"vault"` namespace, written by `SERVO 0x85`), starts with every latch locked, and sends `HELLO`.
- **Forced door:** if a reed switch opens while its latch is locked, it sends `ALERT` `forced_door`.
- **Door left open:** if a door stays open longer than `DOOR_OPEN_ALERT_S`, it sends `ALERT` `door_left_open`, once per opening.
- **Both doors open:** if both doors of one slot read open, it sends `ALERT` `interlock_fault` with the door that opened last.

## 4. How the Pi translates

| From | To |
|---|---|
| Pi program starts | `SYNC` to the ESP32 |
| `locker/node/cmd` (fresh, §2.3) | `CMD`. The Pi remembers `seq → request_id` and the door. |
| `RESULT` (`cmd_seq` matches a pending command) | `locker/node/ack` with that `request_id`. `ok` is true when `code` is `0`. `reason` comes from `code` (`1`→`interlock`, `2`→`door_open`, `3`/`4`→`fault`). Code `1` also sends `locker/alert/interlock_fault` (`"node refused unlock"`). |
| `RESULT` (`cmd_seq = 0`) | `locker/node/ack` with `request_id: null`, `ok: true` |
| `DOOR` | `locker/node/door` straight away (QoS 1). **Exception — courier drop (`*_out`):** after an outside unlock, `DOOR` events are buffered until 1.5 s after auto-relock `RESULT`. If `weight_g[slot] >= 20`, the buffered `DOOR` events and `ack(locked)` flush normally; if `< 20 g`, the `DOOR` events are dropped and only `ack(locked)` is published so the bridge resets the compartment to `free` (timeout path) instead of `fault`. |
| `STATE` (latest one, every 1 s) + the IMU | `locker/node/telemetry` |
| `ALERT` | `locker/alert/<type>` |
| `HELLO` (`proto` matches) | `locker/node/status` `{"online": true, "fw": "<major.minor.patch>"}` |
| IMU over `TILT_ALERT_DEG`, or a shake | `locker/alert/tamper` |
| `locker/gateway/feedback` `unlocked` | `LED` `slot = compartment − 1`, pattern `3`, `hold_s` 5. The MAX7219 matrix plays the slot digit → padlock unlock animation (`slot_1` / `slot_2`). |
| `locker/gateway/feedback` `denied` | The MAX7219 matrix plays the shaking `X` (`denied`) for 4 s. Nothing goes to the ESP32. |
| `locker/node/cmd` `unlock` / `lock` (ok) or auto-relock `RESULT` | The MAX7219 matrix plays the slot digit → padlock unlock (`slot_1`/`slot_2`) or slam-shut lock (`locked_1`/`locked_2`) animation. |

| Pi TUI servo calibration (`dev.py` / `scripts/tui.py`) | `SERVO` (`0x85`) directly over UART (local to the Pi, no MQTT topic). |

The MAX7219 matrix (compact 64-bit hex frames in `matrix_frames.json`) and optional dark fill-light relay (`LIGHT_LED_PIN`, switched ON when the camera wakes and `lux < LUX_DARK`, latched until sleep) are local to the Pi and add no MQTT messages. Besides unlock/lock feedback, the matrix animates `idle`, `motion`, `empty`, `looking`, `checking`, `enroll`, `nomatch`, `offline`, and a live disappearing-lock → `3..2..1` lockout countdown during `PAUSE_S`.

## 5. Error handling

| Situation | What happens |
|---|---|
| Serial frame with a bad CRC, bad COBS or the wrong length for its type | Dropped without acking, so the sender resends it. The Pi counts the bad frames and logs the count every 100. |
| Unknown frame `type` | An R frame is acked and then ignored. The Pi logs it once per type. |
| `HELLO.proto` isn't `1` | The Pi sends no `CMD`, publishes `locker/node/status` `{"online": false, "reason": "proto <n>"}`, and logs it. |
| No valid frame from the ESP32 for `LINK_TIMEOUT_S` (1 s) | The Pi publishes `locker/node/status` `{"online": false, "reason": "link_timeout"}`, stops sending telemetry, and answers every pending and new `locker/node/cmd` with `ok: false`, `reason: "fault"`. When frames come back, it sends `SYNC`, waits for the next `STATE`, and then publishes `online: true`. |
| `CMD` gets no `RESULT` within 1 s (the link acked, but the servo didn't report) | The Pi publishes `locker/node/ack` with `ok: false`, `reason: "fault"`, `state: "locked"`. If a late `RESULT` arrives, it is still forwarded with `request_id: null`, so the bridge learns the real latch position. |
| An R frame isn't acked after 5 tries | The sender treats the link as down (row above). The ESP32 keeps running its own rules (§3.5). |
| The Pi restarts while the ESP32 keeps running | The Pi sends `SYNC`. Both sides reset their duplicate memory (§3.3). Latches come from the next `STATE`. |
| The Pi loses the broker | The broker publishes the gateway's last will, the bridge marks the node offline too, and the admin Health page shows both as offline. The ESP32 keeps the doors safe. Telemetry is dropped while offline (QoS 0). `node/cmd` isn't queued (QoS 0), and anything late is dropped by its `ts`. |
| `locker/node/cmd` older than 5 s | Dropped and logged (`dropped stale node/cmd`). The bridge times out after 5 s and reports `node_unavailable`. |
| `locker/node/cmd` for a door the Pi doesn't know | `ack` with `ok: false`, `reason: "fault"` |
| MQTT payload isn't valid JSON, or a field is missing | Logged and ignored. Commands from the bridge always come with every field. |
| Liveness can't decide (local model missing, or the cloud failed or timed out) | `liveness.result: "unavailable"`, the unlock is refused, and `locker/alert/liveness_unavailable` is sent. The person picks up with the link instead. |
| Weight reading is impossible (a load cell fault bit is set) | That slot is left out of `weight_g`. Never send `null`: the database column is `NOT NULL`, and `settled_weight()` can't compare `None`. Without a reading, the bridge won't assign the slot or mark a parcel stored or collected. |
| An I2C sensor (BH1750, VL53L0X, MPU6050) stops answering or resets | Its readings stop (`light` / ToF presence), or `tilt_deg` and `shake` are left out of telemetry. BH1750 auto-re-wakes on `(0, 0)` / `OSError` and retries every 10 s; VL53L0X auto-re-wakes on standby/reset and retries every 2 s; MPU6050 retries every 2 s, ignores invalid `(0, 0, 0)` vectors, and auto-re-wakes from sleep (`0x6B=0x40`) in accel-only mode. No alert. |

## 6. Timings and tuning knobs

| Name | Value | Where |
|---|---|---|
| `ACK_TIMEOUT_S` | 5 s | bridge: how long it waits for `node/ack` |
| `TTL_S` | 60 s | bridge: the unlock window sent in `cmd` |
| `STABLE_S`, `STABLE_TOL_G`, `PRESENT_G` | 2 s, 5 g, 20 g | bridge: "parcel in" means steady at 20 g or more above empty |
| `CMD_MAX_AGE_S` | 5 s | Pi: older `node/cmd` is dropped |
| `STATUS_EVERY_S` | 30 s | Pi: `node/status` re-announce |
| `STATE` rate | 10 Hz | ESP32 |
| telemetry rate | 1 Hz | Pi |
| R-frame resend | 100 ms × 5 | both ends of the serial link |
| `CMD` → `RESULT` limit | 1 s | Pi |
| `LINK_TIMEOUT_S` | 1 s | Pi |
| `DOOR_OPEN_ALERT_S` | 120 s | ESP32 |
| reed debounce | 50 ms | ESP32 |
| `TILT_ALERT_DEG`, `SHAKE_G`, `TAMPER_COOLDOWN_S` | 20°, 0.5 g, 60 s | Pi, tune on the mounted locker |
| `LIGHT_EVERY_S`, `LUX_DARK`, `LIGHT_LED_PIN` | 5 s, 50 lux, optional BCM GPIO (`LIGHT_LED_ACTIVE_HIGH=0`) | Pi: ambient light polling & dark fill-light relay |
| `PIR_HOLD_S`, `PIR_CONFIRM_S`, `MOTION_CONFIRM_S`, `MOTION_WINDOW_S`, `MOTION_ALERT_COOLDOWN_S` | 5 s, 0 s (0.4 s w/ ToF), 3 s, 10 s, 300 s | Pi |
| `TOF_I2C_ADDR`, `TOF_PRESENT_MM`, `TOF_MIN_MM` | `0x29`, 800 mm, 250 mm | Pi: VL53L0X ToF presence range & close-up spoof floor |
| `MATCH_THRESHOLD` | 0.363 (SFace default, recalibrate with the evaluation) | Pi |
| `LIVE_PASS`, `LIVE_FAIL`, `LIVE_FRAMES` | 0.8 (0.95 w/ cloud), 0.3, 3 | Pi: local 2-scale liveness band and passive consensus frame count |
| `BRIGHT_MIN`, `SHARP_MIN`, `MAX_LENS_DIOPTERS` | 30, 25, 4.0 D (~25 cm) | Pi: face ROI quality & IMX708 close-up spoof distance guard |
| `LIVENESS_TIMEOUT_S` | 5 s | Pi: cloud liveness call |
| `FPS_RESET_S` | 2.0 s | Pi: `fps` resets to null after this gap between frames |
| `CLOUD_LIVE_THRESHOLD` | 0.5 | `Liveness/` service / API |
| `MAX_ATTEMPTS`, `PAUSE_S` | 3, 10 s | Pi: lockout after 3 failed face attempts (with disappearing-lock countdown) |

## 7. Sequence diagrams: every locker flow

These diagrams show every flow between the website, the backend, the Pi gateway and the ESP32 node. Arrows between the API, the Bridge and the Pi are MQTT through Mosquitto on the VM. Arrows between the Pi and the ESP32 are UART binary frames (§3). The Browser talks to the API over HTTPS and SSE.

1. Startup and steady state
2. Courier drop, success
3. Drop: door never opened (timeout)
4. Drop: door closed but no weight
5. Drop: locker full or no telemetry
6. Unlock refused: bridge interlock, ESP32 interlock, no ack
7. Pickup by link (collected, or parcel left inside)
8. Pickup by face, success
9. Face pickup failures
10. Admin takeout
11. Enrollment from the phone
12. Enrollment from the Pi camera
13. Face delete (including while the Pi is offline)
14. Pi goes offline, comes back, and a stale command is dropped
15. UART link to the ESP32 fails
16. Alerts from the ESP32 and the Pi's IMU
17. Motion after hours (PIR in the dark)

### 7.1 Startup and steady state

```mermaid
sequenceDiagram
    participant B as Bridge
    participant P as Pi
    participant E as ESP32

    B->>P: gateway/waiting (retained) {waiting:[...]}
    Note over P: connects with TLS 8883, persistent session,<br/>last will gateway/status {online:false}
    P->>B: gateway/status {online:true, fw, camera, liveness_service, liveness_cloud, model} (retained)
    Note over P: subscribes to gateway/waiting, feedback and enroll/cmd at QoS 1,<br/>and node/cmd at QoS 0 (never queued while offline)
    P->>E: SYNC (seq=1)
    E-->>P: LINK_ACK 1
    E->>P: HELLO (proto=1, fw)
    P-->>E: LINK_ACK
    P->>B: node/status {online:true, fw} (retained)
    loop every 100 ms (ESP32) / 1 s telemetry (Pi)
        E->>P: STATE {w1, w2, closed, locked, faults}
        opt online changed, or 30 s since the last status (heals a late bridge "offline")
            P->>B: node/status {online:true, fw} (retained)
        end
        opt 1 s since the last telemetry
            P->>P: read MPU6050 IMU -> tilt_deg, shake
            P->>B: node/telemetry (QoS 0)
            Note over B: S.tel and S.locks updated,<br/>rows written for Grafana
        end
    end
    loop sensors (gateway.py / hardware.py)
        P->>B: gateway/presence (on change), gateway/light {lux} (every 5 s)
    end
```

### 7.2 Courier drop, success

```mermaid
sequenceDiagram
    actor C as Courier
    participant U as Browser
    participant A as API
    participant B as Bridge
    participant P as Pi
    participant E as ESP32

    C->>U: enters the 3-digit code
    U->>A: POST /api/drop/lookup {code}
    A->>A: code valid, unused, not expired, not locked out
    A-->>U: {session_id}
    U->>A: GET /api/drop/{session_id}/events (SSE)
    A->>B: web/request {type:drop.start, order_id, session_id}
    B->>B: pick_compartment(): free, doors closed, empty → 1<br/>interlock_ok(c1_out)
    B->>P: node/cmd {request_id, cmd:unlock, door:c1_out, ttl_s:60, ts}
    Note over B: ack watchdog starts (5 s)
    P->>P: cmd_fresh(ts) ✓
    P->>E: CMD (seq=n, op=1, door=0, ttl_s=60)
    E-->>P: LINK_ACK n
    E->>E: local interlock ✓, latch opens
    E->>P: RESULT (cmd_seq=n, door=0, locked=0, code=0)
    P-->>E: LINK_ACK
    P->>B: node/ack {request_id, door:c1_out, state:unlocked, ok:true}
    B->>A: event/compartment {1, unlocked_outside}
    B->>A: event/flow {drop, compartment_assigned, compartment:1}
    A-->>U: SSE "Use compartment 1"
    C->>E: opens the door, puts the parcel in
    E->>P: DOOR (door=0, closed=0)
    P-->>E: LINK_ACK
    P->>B: node/door {c1_out, closed:false}
    C->>E: closes the door
    E->>P: DOOR (door=0, closed=1)
    P-->>E: LINK_ACK
    P->>B: node/door {c1_out, closed:true}
    B->>A: event/flow {drop, door_closed}
    E->>E: relocks by itself when the door closes
    E->>P: RESULT (cmd_seq=0, door=0, locked=1, code=0)
    P-->>E: LINK_ACK
    P->>B: node/ack {request_id:null, c1_out, state:locked}
    loop telemetry 1 Hz
        P->>B: node/telemetry {weight_g:{"1":850}}
    end
    B->>B: weight ≥ empty+20 g, stable for 2 s, door closed, latch locked
    B->>B: order → stored, new pickup token, Discord + web notice
    B->>A: event/compartment {1, stored}, event/order {stored}
    B->>A: event/flow {drop, stored}
    A-->>U: SSE "Stored, thank you"
    B->>P: gateway/waiting (retained) now includes the owner
```

### 7.3 Drop: door never opened (timeout)

```mermaid
sequenceDiagram
    participant U as Browser
    participant A as API
    participant B as Bridge
    participant P as Pi
    participant E as ESP32

    Note over B,E: same as §7.2, up to node/ack unlocked and "Use compartment 1"
    Note over E: nobody opens the door within ttl_s = 60 s
    E->>E: ttl ran out → relocks
    E->>P: RESULT (cmd_seq=0, door=0, locked=1, code=0)
    P-->>E: LINK_ACK
    P->>B: node/ack {request_id:null, c1_out, state:locked}
    B->>B: job.unlocked and not job.opened → timeout
    B->>A: event/compartment {1, free}
    B->>A: event/flow {drop, timeout}
    A-->>U: SSE "Time ran out, enter the code again"
```

### 7.4 Drop: door closed but no weight

> **Pi empty-drop reset (`gateway-v0.5.19+`):** when a courier opens and closes `c1_out`/`c2_out` without placing a parcel (`weight_g < 20 g` 1.5 s after relock), the Pi suppresses the buffered `node/door` events and sends only `node/ack {request_id: null, state: locked}` (§4). The bridge therefore takes the §7.3 path and resets the compartment to **`free`** instead of **`fault`**. The `fault` path below still applies if weight drops below 20 g after the 1.5 s window or when `node/door` is published directly.

```mermaid
sequenceDiagram
    participant U as Browser
    participant A as API
    participant B as Bridge
    participant P as Pi
    participant E as ESP32

    Note over B,E: §7.2 up to door closed and relocked, but nothing was put in
    loop telemetry 1 Hz
        P->>B: node/telemetry {weight_g:{"1":0}}
    end
    B->>B: 10 s after the close, still no settled parcel
    B->>A: event/compartment {1, fault} (held, not given to another courier)
    B->>B: alert/no_weight (stored, Discord alert card)
    B->>A: event/flow {drop, error, reason:no_weight}
    A-->>U: SSE error
```

### 7.5 Drop: locker full or no telemetry

```mermaid
sequenceDiagram
    participant U as Browser
    participant A as API
    participant B as Bridge

    U->>A: POST /api/drop/lookup {code}
    A->>B: web/request {drop.start}
    alt both compartments stored, fault, or not empty
        B->>B: pick_compartment() → None
    else no node/telemetry yet (Pi or UART down since the bridge started)
        B->>B: S.tel is None → None (fail-secure)
    end
    B->>A: event/flow {drop, full}
    A-->>U: SSE "Locker is full"
```

### 7.6 Unlock refused: bridge interlock, ESP32 interlock, no ack

```mermaid
sequenceDiagram
    participant A as API
    participant B as Bridge
    participant P as Pi
    participant E as ESP32

    A->>B: web/request (drop.start / pickup.unlock / admin.takeout), or a face match
    alt bridge interlock fails (a door open, other latch unlocked, or no telemetry)
        B->>B: interlock_ok() false: no node/cmd is sent
        B->>B: alert/interlock_fault
        B->>A: event/flow {error, reason:interlock}
        Note right of B: a face job gets gateway/feedback {denied} instead
    else ESP32 refuses (its own interlock)
        B->>P: node/cmd {unlock, door}
        P->>E: CMD (seq=n, op=1, door)
        E-->>P: LINK_ACK n
        E->>P: RESULT (cmd_seq=n, door, locked=1, code=1)
        P-->>E: LINK_ACK
        P->>B: node/ack {ok:false, state:locked, reason:interlock}
        P->>B: alert/interlock_fault {door, "node refused unlock"}
        B->>A: event/flow {error, reason:interlock}
    else UART timeout or servo fault during unlock()
        B->>P: node/cmd {unlock, door}
        P->>E: CMD (seq=n, op=1, door)
        E--xP: no LINK_ACK / no RESULT within 1 s
        P->>B: node/ack {ok:false, state:locked, reason:fault}
        B->>A: event/flow {error, reason:fault}
    else no answer (Pi offline, or the command was dropped as stale)
        B->>P: node/cmd {unlock, door}
        Note over B: 5 s pass with no node/ack
        B->>A: event/flow {error, reason:node_unavailable}
    end
```

### 7.7 Pickup by link (collected, or parcel left inside)

```mermaid
sequenceDiagram
    actor R as Recipient
    participant U as Browser
    participant A as API
    participant B as Bridge
    participant P as Pi
    participant E as ESP32

    R->>U: opens /pickup/{token} (from the notification)
    U->>A: GET /api/pickup/{token}
    U->>A: GET /api/pickup/{token}/events (SSE)
    R->>U: Unlock
    U->>A: POST /api/pickup/{token}/unlock
    A->>B: web/request {pickup.unlock, order_id, method:link}
    B->>B: order stored, compartment and user not busy, interlock_ok(c1_in)
    B->>P: node/cmd {unlock, c1_in, ttl_s:60, ts}
    P->>E: CMD (seq=n, op=1, door=1, ttl_s=60)
    E-->>P: LINK_ACK n
    E->>P: RESULT (cmd_seq=n, door=1, locked=0, code=0)
    P-->>E: LINK_ACK
    P->>B: node/ack {unlocked}
    B->>A: event/compartment {1, open_inside}, event/flow {pickup, unlocked}
    A-->>U: SSE "Compartment 1 is open"
    R->>E: opens the inside door
    E->>P: DOOR (door=1, closed=0)
    P-->>E: LINK_ACK
    P->>B: node/door {c1_in, closed:false}
    R->>E: closes it
    E->>P: DOOR (door=1, closed=1)
    P-->>E: LINK_ACK
    P->>B: node/door {c1_in, closed:true}
    E->>P: RESULT (cmd_seq=0, door=1, locked=1, code=0)
    P-->>E: LINK_ACK
    P->>B: node/ack {request_id:null, c1_in, locked}
    loop telemetry
        P->>B: node/telemetry
    end
    alt weight back within 20 g of empty, stable for 2 s
        B->>B: order → collected (method link), token used now
        B->>A: event/compartment {1, free}, event/order {collected}
        B->>A: event/flow {pickup, collected}
        A-->>U: SSE "Collected"
        B->>P: gateway/waiting (retained) without this owner
    else parcel still on the scale
        B->>A: event/compartment {1, stored}
        B->>A: event/flow {pickup, error, reason:parcel_still_inside}
        A-->>U: SSE "Parcel still inside, try again"
    end
```

### 7.8 Pickup by face, success

```mermaid
sequenceDiagram
    actor R as Recipient
    participant B as Bridge
    participant P as Pi
    participant L as Cloud liveness (optional fallback)
    participant E as ESP32

    Note over P: gateway/waiting is not empty
    R->>P: walks up (PIR)
    P->>B: gateway/presence {present:true}
    P->>P: if lux < LUX_DARK, fill-light relay ON; camera on, MAX7219 shows looking animation
    P->>P: YuNet detect → quality & focus distance → SFace embed → decide() against waiting owners → match user 7
    P->>P: local 2-scale MiniFAS (1.5× + 2.7×) × 3 frames → min P(real)
    opt P(real) in uncertain band (0.3..LIVE_PASS) and LIVENESS_URL set
        P->>L: POST 256×256 2.5× face crop (HTTPS)
        L-->>P: {live:true, score}
    end
    P->>B: gateway/face {attempt_id, match:true, best_user_id:7, liveness:{result:pass, stage, score}, final:true}
    B->>B: face_unlock_ok, oldest stored parcel of user 7 → c1, interlock_ok(c1_in)
    B->>P: node/cmd {request_id:attempt_id, unlock, c1_in, ts}
    P->>E: CMD (seq=n, op=1, door=1, ttl_s=60)
    E-->>P: LINK_ACK n
    E->>P: RESULT (cmd_seq=n, door=1, locked=0, code=0)
    P-->>E: LINK_ACK
    P->>B: node/ack {unlocked}
    B->>B: compartment open_inside, event/flow {pickup, unlocked}
    B->>P: gateway/feedback {attempt_id, unlocked, compartment:1}
    P->>P: MAX7219 plays slot 1 → padlock unlock animation
    P->>E: LED (slot=0, pattern=3, hold_s=5)
    E-->>P: LINK_ACK
    Note over R,E: open, take the parcel, close: same as the end of §7.7<br/>(order collected, method face)
    B->>P: gateway/waiting (retained) updated
```

### 7.9 Face pickup failures

```mermaid
sequenceDiagram
    participant B as Bridge
    participant P as Pi
    participant L as Cloud liveness

    alt no match (score < MATCH_THRESHOLD)
        P->>B: gateway/face {match:false, liveness:{skipped}}
        Note over P,L: no frame leaves the Pi
        B->>B: logs face_attempts, no reply
    else match, liveness fail (local < 0.3, or cloud live:false)
        P->>B: gateway/face {match:true, liveness:{result:fail}}
        B->>B: logs it, no unlock, no reply
    else local liveness missing or cloud liveness unreachable
        P->>B: gateway/face {liveness:{result:unavailable}}
        P->>B: alert/liveness_unavailable
        B->>B: no unlock: the person uses the link
    else match + pass, but the bridge refuses
        P->>B: gateway/face {match:true, liveness:{result:pass}}
        B->>P: gateway/feedback {denied}
        P->>P: MAX7219 plays shaking X (denied) for 4 s
    end
    opt third failed attempt (final:true)
        P->>B: alert/face_failures {"3 failed attempts, use the link"}
        P->>P: camera paused for PAUSE_S (10 s), MAX7219 plays disappearing-lock → 3..2..1 countdown
    end
```

### 7.10 Admin takeout

```mermaid
sequenceDiagram
    actor Ad as Admin
    participant U as Browser
    participant A as API
    participant B as Bridge
    participant P as Pi
    participant E as ESP32

    Ad->>U: Overdue list → Take out
    U->>A: POST /api/admin/orders/{id}/takeout
    A->>B: web/request {admin.takeout, order_id, admin_id}
    B->>B: order stored and overdue, interlock_ok(cN_in)
    B->>P: node/cmd {unlock, cN_in, ts}
    P->>E: CMD (seq=n, op=1, door, ttl_s=60)
    E-->>P: LINK_ACK n
    E->>P: RESULT (cmd_seq=n, door, locked=0, code=0)
    P-->>E: LINK_ACK
    P->>B: node/ack {unlocked}
    B->>A: event/flow {takeout, unlocked}
    Note over Ad,E: open, take the parcel, close, relock, weight empty (as in §7.7)
    B->>B: order → removed_by_admin, collected_method admin
    B->>A: event/order {removed_by_admin}, event/flow {takeout, collected}
    B->>B: owner notified "An admin took your parcel out"
    B->>P: gateway/waiting (retained) updated
```

### 7.11 Enrollment from the phone

```mermaid
sequenceDiagram
    actor R as Recipient
    participant U as Browser
    participant A as API
    participant B as Bridge
    participant P as Pi

    R->>U: takes photos on the phone
    U->>A: POST /api/me/face {photos}
    A->>A: keeps the photos in memory behind a one-time token (2 min)
    A->>B: web/request {enroll.start, user_id, source:phone, url}
    B->>P: gateway/enroll/cmd {fetch, user_id, url}
    P->>A: GET /api/gateway/enroll/{token} (HTTPS, once)
    A-->>P: {photos} (then deleted from memory)
    P->>P: embed each photo, delete the photos
    alt faces found
        P->>P: save_known(): embeddings.json (0600, model tag)
        P->>B: gateway/enroll/progress {done, stored:n, model}
    else no face / fetch failed / deleted while in flight
        P->>B: gateway/enroll/progress {failed, reason}
    end
    B->>A: event/enroll (same fields)
    A-->>U: result (waits up to 30 s)
```

### 7.12 Enrollment from the Pi camera

```mermaid
sequenceDiagram
    actor Ad as Admin
    participant U as Browser
    participant A as API
    participant B as Bridge
    participant P as Pi

    Ad->>U: user → Enroll at the locker
    U->>A: POST /api/admin/users/{id}/face/capture
    U->>A: GET .../face/capture/{request_id}/events (SSE)
    A->>B: web/request {enroll.start, user_id} (no url)
    B->>P: gateway/enroll/cmd {capture, user_id, frames:5}
    alt camera busy with a face pickup
        P->>B: gateway/enroll/progress {failed, reason:busy}
    else camera ready
        loop up to 5 good shots (YuNet + quality + SFace + local MiniFAS liveness)
            P->>B: gateway/enroll/progress {capturing, step, of:5, hint}
            B->>A: event/enroll
            A-->>U: SSE hint
        end
        P->>P: save_known(): embeddings.json (0600, model tag)
        P->>B: gateway/enroll/progress {done, stored:5, model}
    end
    B->>A: event/enroll
    A-->>U: SSE result
```

### 7.13 Face delete (including while the Pi is offline)

```mermaid
sequenceDiagram
    participant U as Browser
    participant A as API
    participant B as Bridge
    participant M as Mosquitto
    participant P as Pi

    U->>A: DELETE /api/me/face (or /api/admin/users/{id}/face)
    A->>B: web/request {face.delete, user_id}
    B->>M: gateway/enroll/cmd {delete, user_id} QoS 1
    alt Pi online
        M->>P: delivered
    else Pi offline
        M->>M: queued in the Pi's persistent session (QoS 1)
        Note over P: ... Pi reconnects with clean_session=false
        M->>P: delivered on reconnect
    end
    P->>P: drop embeddings for user_id, deleted_at = now<br/>(a fetch or capture still in flight is discarded)
```

### 7.14 Pi goes offline, comes back, and a stale command is dropped

```mermaid
sequenceDiagram
    participant A as API
    participant B as Bridge
    participant M as Mosquitto
    participant P as Pi
    participant E as ESP32

    P--xM: power or network lost
    M->>B: gateway/status {online:false} (last will, retained)
    B->>M: node/status {online:false} (retained, the node is only reachable through the Pi)
    M->>B: node/status {online:false}
    B->>B: device_status: gateway and node offline, Discord card
    Note over E: keeps every latch locked, local interlock, ttl relock
    A->>B: web/request {pickup.unlock}
    B->>M: node/cmd {unlock, c1_in, ts} QoS 1
    Note over M: Pi subscribed at QoS 0 → not queued for the offline session
    Note over B: 5 s with no ack
    B->>A: event/flow {error, reason:node_unavailable}
    P->>M: reconnect (persistent session)
    P->>B: gateway/status {online:true, ...} (retained)
    P->>B: node/status {online:true, fw} (announce, retained)
    opt a node/cmd still reaches the Pi late (in flight during the reconnect)
        M->>P: node/cmd {ts: 30 s ago}
        P->>P: cmd_fresh() false → log "dropped stale node/cmd (age 30 s)"
        Note over P,E: no unlock() and no ack
    end
```

### 7.15 UART link to the ESP32 fails

```mermaid
sequenceDiagram
    participant A as API
    participant B as Bridge
    participant P as Pi
    participant E as ESP32

    Note over P,E: no valid frame from ESP32 for LINK_TIMEOUT_S (1 s)
    Note over P: 3 failed ticks in a row
    P->>B: node/status {online:false} (retained)
    B->>B: device_status node offline, Discord card
    Note over B: no new telemetry, so S.tel goes stale
    A->>B: web/request (an unlock)
    B->>P: node/cmd {unlock}
    P->>E: CMD (retries 5 × 100 ms)
    E--xP: no LINK_ACK
    P->>B: node/ack {ok:false, state:locked, reason:fault}
    B->>A: event/flow {error, reason:fault}
    E->>P: STATE / HELLO frames resume
    P->>E: SYNC
    E-->>P: LINK_ACK + HELLO
    P->>B: node/status {online:true, fw} (retained)
```

### 7.16 Alerts from the ESP32 and the Pi's IMU

```mermaid
sequenceDiagram
    participant B as Bridge
    participant P as Pi
    participant E as ESP32

    alt reed switch opens while its latch is locked
        E->>P: ALERT (alert=1, door)
        P-->>E: LINK_ACK
        P->>B: alert/forced_door {door}
    else door open ≥ 120 s (once per opening)
        E->>P: ALERT (alert=2, door)
        P-->>E: LINK_ACK
        P->>B: alert/door_left_open {door}
    else both doors of one slot read open
        E->>P: ALERT (alert=3, door)
        P-->>E: LINK_ACK
        P->>B: alert/interlock_fault {door}
    else Pi MPU6050 tilt ≥ TILT_ALERT_DEG or shake (outside door-slam grace window)
        P->>B: alert/tamper {door:null, detail}
    end
    B->>B: alerts table, Discord card with Acknowledge
```

### 7.17 Motion after hours (PIR in the dark)

```mermaid
sequenceDiagram
    actor X as Someone in the dark office
    participant P as Pi
    participant B as Bridge
    participant A as API
    participant U as Admin page

    loop every 5 s
        P->>P: read BH1750 light sensor → lux
        P->>B: gateway/light {lux} (QoS 0)
    end
    X->>P: moves in front of the PIR
    loop every 0.2 s tick
        P->>P: PIR high? add the tick to the last-10-s window
    end
    alt lux < LUX_DARK and PIR high ≥ 3 s of the last 10 s, first time this visit, not within 5 min
        P->>B: alert/after_hours_motion {door:null, "motion for 3 s in the dark (12 lux)"}
        B->>B: alerts table, Discord card with Acknowledge
        B->>A: alert passed on
        A-->>U: Alerts page shows "Motion after hours"
    else light on, a short glitch (< 3 s), already alerted this visit, or no light sensor
        Note over P: no alert
    end
    Note over P: the visit ends once the PIR is quiet for PIR_HOLD_S (5 s)
```

## 8. Changing this protocol

- **MQTT:** add new fields rather than renaming them. Receivers ignore fields they don't know. A new topic also needs an `acl` line, and Mosquitto has to be restarted, because it reads the ACL only at startup.
- **Serial:** any change to a payload's length or meaning bumps `proto` in `HELLO`. Flash the ESP32 and update the Pi together.
- **HTTPS:** add fields, don't rename them. The cloud liveness response may gain fields.
- Note every change at the end of this file, with the date and a short line.

## 9. Open points

- **I2C → UART in the Backend docs:** `Backend/mqtt.md`, the comment at the top of `Backend/mosquitto/acl` and in `bridge.on_status` still mention the ESP32 on I2C. The topics don't change, only the physical link between the Pi and the ESP32.
- **Cloud liveness deployment (§2.5.2):** standalone containerized `Liveness/` service (`POST /api/gateway/liveness`, 2-scale ONNX + optional Ollama VLM) is implemented and ready to host on the cloud VM / Proxmox; Backend API can proxy or Pi can call it directly via `LIVENESS_URL`.
- **Web Admin calibration controls:** `locker/node/cmd` supports `tare` and `imu_calibrate` on the Pi; Backend/Frontend Admin UI buttons are not wired yet.
- **`face_enrolled` after a model change:** the backend's flag stays true when the Pi drops embeddings after a model change. For now, an admin clears it by hand.
- LED color (§3.4).

## Changelog

- 2026-12-01: locker/gateway/face gains top-level latency_ms (whole attempt) and fps (face pipeline frames/s, null when unknown).
- 2026-11-26 (gateway-v0.5.14–v0.5.20, Node `c0a6f1a`): Live physical ESP32-S3 UART link on Pi 5 UART4 (`/dev/ttyAMA4`, `dtoverlay=uart4-pi5`), `SERVO (0x85)` live servo angle tuning + ESP32 NVS persistence (`"vault"`), pure-`smbus2` VL53L0X ToF presence & close-up spoof guard (`TOF_I2C_ADDR=0x29`, `TOF_PRESENT_MM`, `TOF_MIN_MM=250`), `PIR_CONFIRM_S` dwell filter, BH1750 auto-re-wake on Power-Down, Pi-side negative load-cell drift clamp (`max(0, w)`), and courier empty-drop reset to `free` instead of `fault` (`_drop_hold` 1.5 s window).
- 2026-11-23 (gateway-v0.5.13): Local 2-scale MiniFAS ensemble on Pi (`best_model.onnx` 1.5× + `minifasnet_v2.onnx` 2.7×) + IMX708 `LensPosition` close-up spoof guard (`MAX_LENS_DIOPTERS=4.0`), standalone containerized `Liveness/` cloud service (`wide_2.7x+tight_98` + optional Ollama VLM), compact 64-bit hex MAX7219 animations (`matrix_frames.json`) with slot unlock/lock transitions & live 10 s (`PAUSE_S=10`) disappearing-lock countdown, optional PIR+lux dark fill-light relay (`LIGHT_LED_PIN`), accel-only MPU6050 wake/auto-recovery with baseline-relative shake & independent tilt/shake tamper edges, and dev-only shared-camera MJPEG debug stream (`DEV_CAM_PORT` in `dev.py`).
- 2026-11-23: Passive multi-frame local liveness consensus (`LIVE_FRAMES=3`, optional `liveness.frame_scores`), wider 2.5× reflect-padded crop (`256×256`) for cloud liveness (§2.5.2, optional `reason` field), YuNet score threshold `0.65`, `SHARP_MIN=25` / `BRIGHT_MIN=30`, and Pi gateway split cleanly into `gateway.py` (all MQTT), `inference.py`, `node.py`, `hardware.py`, and `dev.py`.
- 2026-11-21: UART instead of I2C for the ESP32. One MQTT client (`gateway`), as in the ACL. `node/cmd` carries `ts` and is dropped when stale; also accepts `tare` and `imu_calibrate`. Two-stage liveness with a cloud call (§2.5.2), face data rules (§2.6). New `SYNC` frame, U frames use `seq 0`, `LED` gets `hold_s`, the largest frame is 11 bytes, and frame examples were added. `after_hours_motion` alert, the LED matrix, `capturing` enrollment progress, and all 17 sequence diagrams (§7) moved here from `Gateway/sequence-diagrams.md`. `light` drops `led_on`. `DOOR_OPEN_ALERT_S` is 120 s and `TILT_ALERT_DEG` is 20°, as in the code.
- 2026-11-09: a load cell fault leaves the slot out of `weight_g` instead of sending `null`.
- 2026-11-09: first version. Gathers the MQTT topics from `Backend/mqtt.md` and adds the serial link between the ESP32 and the Pi.
