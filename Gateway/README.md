# Anti-Fanum Tax Vault: Pi gateway

This program runs on the Raspberry Pi at the locker. It does the face recognition and runs the sensors that go with it:

- It connects **out** to the MQTT broker in the cloud (TLS, port 8883). Nothing ever connects in to the Pi.
- It keeps the list of people who have a parcel waiting, which the backend sends on `locker/gateway/waiting`.
- **Face pickup:** it detects and embeds the face, then compares it **only** with the people who have a parcel waiting. If there's a match, it sends that one frame to the cloud liveness service, then publishes the result on `locker/gateway/face`. The backend's bridge decides whether to unlock.
- **Phone enrollment:** when it gets `locker/gateway/enroll/cmd` `fetch`, it downloads the photos once from the API's one-time link and keeps only the face embeddings (`embeddings.json`, never the photos). It answers on `locker/gateway/enroll/progress`.
- **Face delete:** `enroll/cmd` `delete` removes that person's embeddings. Commands sent while the Pi is offline are delivered when it reconnects.
- **Sensor node relay** (`node.py`): the ESP32 (latches, door switches, load cells, IMU) never talks MQTT. It talks I2C to the Pi, and the Pi publishes `locker/node/ack`, `door`, `telemetry`, `status` and the door/tamper alerts for it, and passes `locker/node/cmd` unlocks on. Unlock commands older than 5 s are dropped, so nothing queued while the Pi was offline can open a door.
- **Sensors** (`hardware.py`): the PIR presence sensor and the light sensor. It publishes `locker/gateway/presence` and `locker/gateway/light`, raises `locker/alert/after_hours_motion` when the PIR sees someone moving in the dark (the office is closed then), and wakes the camera only when someone is there and a parcel is waiting.

The full topic and payload list is in the project's `docs/mqtt-topics.md`. Every flow as a sequence diagram: [sequence-diagrams.md](sequence-diagrams.md).

## Run it

**Full Pi setup (install, `.env`, run on boot, the hardware, and a test for every topic): [SETUP.md](SETUP.md).** The broker side is `mqtt.md` in the `Backend` branch. The short version, on the Pi:

```sh
bash setup.sh             # installs everything, asks for MQTT_HOST and MQTT_PASSWORD, starts the vault-gateway service
journalctl -u vault-gateway -f
```

Without the service (for example on a laptop), with [uv](https://docs.astral.sh/uv/): `cp .env.example .env`, fill it in, then `uv run --env-file .env python gateway.py`.

It reconnects by itself if the broker or network drops. When it disconnects, the broker publishes `locker/gateway/status {"online": false}`, so the admin health page shows the gateway as down.

To test the MQTT and enrollment plumbing before the face model exists, set `FAKE_EMBED=1`. Every photo then "contains" the same fake face.

It needs Linux, because the MQTT library doesn't run on Windows' default event loop. On Windows, test it in Docker or WSL.

## Tests

```sh
uv run pytest      # the matching rule, camera wake and after-hours motion rules, and the node relay (stale commands, door/relock changes, alerts)
```

## Settings (`.env`)

| Setting | What it is |
|---|---|
| `MQTT_HOST`, `MQTT_PORT` | The broker on the backend's cloud host (port 8883) |
| `MQTT_USER`, `MQTT_PASSWORD` | The broker's `gateway` user |
| `MQTT_CAFILE` | Only for a self-signed broker certificate |
| `LIVENESS_URL` | The cloud liveness service. If it's empty or unreachable, liveness counts as `unavailable` and the unlock is refused. |
| `MATCH_THRESHOLD` | Minimum similarity that counts as a match (0.6 for now). Tune it with the real model. |
| `FAKE_EMBED` | `1` = every photo has the same fake face, to test the plumbing without a face model |
| `PIR_PIN` | PIR sensor, BCM GPIO number. Empty = no PIR, so the camera never wakes. |
| `PIR_HOLD_S` | Seconds a person still counts as present after the PIR goes low (5) |
| `LIGHT_I2C_ADDR` | BH1750 light sensor address, usually `0x23`. Empty = no light sensor, `gateway/light` isn't sent. |
| `LIGHT_EVERY_S` | How often `gateway/light` is sent (5 s) |
| `LUX_DARK` | Below this lux the office counts as closed, so motion raises `after_hours_motion` (50). Tune it at the locker. |
| `MOTION_CONFIRM_S`, `MOTION_WINDOW_S` | Motion counts once the PIR is active this many seconds (3) within the window (10 s). Keep it above the PIR's own hold time so one glitch doesn't alert. |
| `MOTION_ALERT_COOLDOWN_S` | One dark-motion alert per visit, and none within this many seconds of the last (300) |
| `CAMERA` | `picamera2` (Pi Camera Module) or `usb` (webcam). Empty = no camera. |
| `NODE_I2C_ADDR` | The ESP32 sensor node on I2C. Empty = no node, `locker/node/*` isn't sent. `fake` = an in-memory node, to test the plumbing. |
| `TILT_ALERT_DEG` | Tilt at which `locker/alert/tamper` is sent (20). Tune it on the mounted locker. |

Pins and the I2C address aren't decided yet, so they're empty by default. Each empty part is skipped with one log line. The hardware code is `hardware.py`; see [SETUP.md](SETUP.md) section 6.

## To be done

- [ ] **I2C link to the ESP32:** write it in `open_node()` in `node.py`. It must provide `read()`, `unlock(door, ttl_s)`, `lock(door)` and `fw` as the module docstring says. Until then, any value other than empty or `fake` stops the program.
- [ ] **Face model:** fill in `embed()` in `gateway.py`. It takes one base64 image and returns the embedding of the face in it, or `None` if there's no face.
- [ ] **Camera and PIR loop** (`hardware.py`): written, but not tried on real hardware. It needs the pin numbers and the light sensor's address in `.env`, a check that frame capture works with the real camera, and a cheap face detector before `attempt()` (each frame goes to `embed()` for now).
- [ ] **Liveness service:** choose one and match its request and response format in `check_liveness()`. It currently assumes `POST {image}` returns `{live, score}`.
- [ ] **LED feedback** on `gateway/feedback`. It's only logged for now.
- [ ] **Enrollment with the Pi camera** (`enroll/cmd` `capture`). It currently answers `failed: not_built`.
- [ ] **Real health checks:** the status message reports camera and liveness as configured, not actually probed.
- [x] **Run on boot:** the `vault-gateway` systemd service, installed by `setup.sh`.
