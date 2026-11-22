# Anti-Fanum Tax Vault: Pi gateway (`Gateway` branch)

This program runs on the Raspberry Pi at the locker. Read the root [`../CLAUDE.md`](../CLAUDE.md) first; the rules here add to it. Every message it sends or receives — MQTT topics, HTTPS calls, UART binary frames, and the 17 end-to-end sequence diagrams — is specified in [`../protocol.md`](../protocol.md). Don't change a payload without updating `protocol.md` and the other side too.

## 1. What it does

- **One outbound MQTT connection** (TLS, port 8883, client ID and user `gateway`, persistent session `clean_session=False`). Nothing ever connects in to the Pi.
- **Waiting parcels** (`locker/gateway/waiting`, retained): keeps the list of `user_id`s who currently have a parcel stored. An empty list lets the camera sleep.
- **Face pickup** (`gateway.py`): detects faces (YuNet), checks image quality (face size, brightness, Laplacian sharpness), extracts a 128-d unit vector (SFace), and compares it **only** against waiting owners. On a match (`score >= MATCH_THRESHOLD`), it runs **two-stage passive liveness** (`../protocol.md` §2.6):
  1. Local MiniFAS ONNX on the Pi (`P(real) >= LIVE_PASS` passes immediately; `< LIVE_FAIL` fails immediately).
  2. If the score falls in the uncertain band (`LIVE_FAIL`..`LIVE_PASS`), it sends **only the 256×256 face crop** over HTTPS to `LIVENESS_URL` (`POST /api/gateway/liveness`).
  3. Publishes the attempt on `locker/gateway/face`. The backend's bridge decides whether to unlock.
- **Phone enrollment** (`enroll/cmd` `fetch`): downloads the user's photos once from the API's one-time 2-minute link (`../protocol.md` §2.5.1), embeds them in memory, discards the photos, and writes only the embeddings to `embeddings.json` (mode `0600`, tagged with `MODEL_TAG`). Answers on `locker/gateway/enroll/progress`.
- **Pi-camera enrollment** (`enroll/cmd` `capture`): captures up to `frames` shots with the Pi camera, checking face quality and local liveness on each shot, sending `capturing` step/hint updates and then `done` or `failed`.
- **Face delete** (`enroll/cmd` `delete`): removes that user's embeddings. Because the MQTT session is persistent, deletes sent while the Pi is offline arrive on reconnect, and an in-flight `fetch` or `capture` is always cancelled by a later `delete` (`deleted_at`).
- **ESP32 UART sensor node relay & MPU6050 IMU** (`node.py`): the ESP32 (servos, reed switches, load cells, slot LEDs) never touches the network. It talks **UART** (115200 8N1, COBS + CRC-16 binary frames, `../protocol.md` §3) to the Pi. The Pi combines the ESP32's state with its own **MPU6050 IMU** (`tilt_deg`, `shake`, `imu_calibrate` baseline in `imu_baseline.json`, with door-slam vibration suppression) to publish `locker/node/ack`, `door`, `telemetry`, `status` and `locker/alert/*`, and forwards `locker/node/cmd` (`unlock`, `lock`, `tare`, `imu_calibrate`). Unlock commands older than 5 s (`CMD_MAX_AGE_S`) are dropped so nothing replayed after a reconnect can open a door.
- **Locker-side sensors & display** (`hardware.py`): PIR presence sensor (`locker/gateway/presence`), BH1750 I2C light sensor (`locker/gateway/light`), after-hours dark motion detection (`locker/alert/after_hours_motion`), MAX7219 8×8 SPI LED matrix (`MatrixDisplay`: shows `face`, `slot_1`, `slot_2`, `check`, `cross`, `clear`), and camera wake/sleep control.

## 2. Files and house rules

### Files
- `gateway.py`: single owner of all MQTT topics (`locker/gateway/*`, `locker/node/*`, `locker/alert/*`), enrollment/pickup orchestration, `Node` + `sense_loop` loops, and systemd watchdog (`sd_notify`).
- `inference.py`: pure face AI & atomic `embeddings.json` — YuNet detection, SFace recognition, MiniFAS + cloud liveness (zero MQTT).
- `node.py`: pure ESP32 UART COBS (`cobs` library) + CRC-16 (`binascii.crc_hqx`) codec, `SerialLink`, and door/alert rules (zero MQTT).
- `hardware.py`: pure RPi-attached peripheral drivers — PIR, BH1750 light sensor, MPU6050 IMU (`ImuSensor`, `open_imu()`), MAX7219 8×8 SPI LED matrix, and Pi Camera (`picamera2`) (zero MQTT).
- `dev.py`: dev/simulation helpers kept out of production core (`FakeNode`, `VirtualEsp32` over `pty`, and the local Unix-socket `serve_control()` bridge for `scripts/tui.py`).
- `scripts/tui.py`: thin Textual SSH frontend attaching to `vault-gateway.service` over `/tmp/vault-gateway.sock`.
- `scripts/download_models.py`: downloads the YuNet, SFace and MiniFAS ONNX models into `models/` (gitignored).
- `setup.sh`: idempotent Pi installer (apt packages, I2C/SPI/UART enable, uv venv with `--system-site-packages`, `vault-gateway.service` with systemd watchdog, and `vault-gateway-update.timer`).
- `deploy-pull.sh`: pull-based atomic OTA updater with `pytest` verification and automatic rollback.
- `tools.sh`: `gw_watch` and `as_gateway` MQTT CLI helpers.

### Rules
- **Privacy:** only embeddings are stored (`embeddings.json`, gitignored, mode `0600`). Photos are deleted immediately after embedding. A face crop goes to cloud liveness only after a match against a waiting owner, and only when local liveness is uncertain.
- **Fail-secure:** if liveness fails or can't be reached, the result is `unavailable` and the unlock is refused. The Pi only reports; the bridge decides.
- **Single persistent client ID (`gateway`):** never run two copies of the gateway against the same broker with the client ID `gateway` — the second one kicks the first off and consumes its queued commands.
- **Hardware optionality:** all hardware settings (`PIR_PIN`, `LIGHT_I2C_ADDR`, `IMU_I2C_ADDR`, `MATRIX_SPI`, `CAMERA`, `NODE_SERIAL_PORT`) default to empty (= off, with one log line), and hardware libraries are imported lazily inside `open_*()` so unit tests run on any laptop.

## 3. Quick start & development commands

Run from this folder (`Gateway/`):

```sh
uv run pytest                              # run all 35 unit tests (no hardware or models required)
uv run python scripts/download_models.py   # download YuNet, SFace and MiniFAS ONNX models into models/
cp .env.example .env                       # fill in MQTT_HOST and MQTT_PASSWORD
uv run --env-file .env python gateway.py   # run locally
```

To test the full MQTT, UART and enrollment plumbing without a camera, ESP32 or ONNX models, set `FAKE_EMBED=1` and `NODE_SERIAL_PORT=fake` in `.env`.

Against the local backend Docker stack: run in a container on the `backend_default` network with `MQTT_HOST=mosquitto`, `MQTT_CAFILE` set to the broker cert, and `UV_PROJECT_ENVIRONMENT=/tmp/venv`.

## 4. Setting up the Raspberry Pi

This is the Pi half of the setup. The broker half (VM broker users/passwords, certificate, port 8883, switching the backend from mock mode to real mode) is in `Backend/mqtt.md`. Get two values from whoever runs the VM before you start:

- **DOMAIN**: the VM's domain name (for example `203-0-113-7.sslip.io`). Always use the domain name, not the raw IP, because TLS verifies the certificate against the domain name.
- **The gateway password**: the broker password for the `gateway` user (`Backend/mqtt.md` step 2.2).

### 4.1 Install on the Pi

```sh
sudo apt update && sudo apt install -y git gh
gh auth login            # GitHub.com → HTTPS → Login with a web browser
gh repo clone enderpalm/iot-locker -- -b Gateway --single-branch
cd ~/iot-locker/Gateway
bash setup.sh
uv run python scripts/download_models.py
```

`setup.sh` is safe to run again at any time:
- Installs `mosquitto-clients`, `i2c-tools` and the hardware packages (`python3-gpiozero`, `python3-lgpio`, `python3-smbus2`, `python3-spidev`, `python3-serial`, `python3-picamera2`) from apt, enables I2C, SPI and the hardware UART, and adds your user to `dialout,i2c,spi,gpio,video`.
- Installs [uv](https://docs.astral.sh/uv/) if missing and creates `.venv` with `--system-site-packages` so apt hardware packages are visible.
- Creates `.env` (mode `0600`) from `.env.example` if missing and prompts for `MQTT_HOST` and `MQTT_PASSWORD`.
- Installs and starts `vault-gateway.service` (with `Type=notify` and `WatchdogSec=30`), plus `vault-gateway-update.timer` for pull-based OTA updates.

### 4.2 Service management & OTA updates

```sh
journalctl -u vault-gateway -f          # follow live logs
sudo systemctl status vault-gateway     # check service health
sudo systemctl restart vault-gateway    # restart after editing .env
uv run python scripts/tui.py            # attach interactive Textual frontend to the live service (no stop needed)
```

To run interactively in a terminal, stop the service first so two copies don't fight over the `gateway` client ID:

```sh
sudo systemctl stop vault-gateway
uv run --env-file .env python gateway.py
sudo systemctl start vault-gateway
```

**Automatic pull-based OTA updates (`deploy-pull.sh`):**
- Enable the timer once with `sudo systemctl enable --now vault-gateway-update.timer` (or run `bash deploy-pull.sh` manually over Tailscale SSH).
- Every 5 minutes, `deploy-pull.sh` fetches `origin`. When you push a new tag matching `gateway-v*` (or push to `Gateway` when `GATEWAY_TRACK_BRANCH=1`), the Pi checks it out, runs `uv sync` and `uv run pytest -q`, and restarts `vault-gateway`. If the tests fail or the service doesn't come up healthy, it automatically rolls back to the previous commit.

## 5. Settings (`.env`)

Edit with `nano .env`, then `sudo systemctl restart vault-gateway`. Pins are BCM GPIO numbers, not physical header pins. Empty hardware settings stay off.

| Setting | Default | What it is |
|---|---|---|
| `MQTT_HOST`, `MQTT_PORT` | `broker.example.com`, `8883` | Cloud broker domain name (not IP) and TLS port |
| `MQTT_USER`, `MQTT_PASSWORD` | `gateway`, empty | Broker login for the Pi |
| `MQTT_CAFILE` | unset | Only for a self-signed broker certificate |
| `MQTT_CERTFILE`, `MQTT_KEYFILE` | unset | Optional mutual TLS (mTLS) client certificate and private key |
| `MATCH_THRESHOLD` | `0.363` | Minimum SFace cosine similarity that counts as a face match |
| `LIVE_PASS`, `LIVE_FAIL` | `0.8`, `0.3` | Local MiniFAS P(real) pass threshold and fail threshold (`../protocol.md` §2.6) |
| `SPOOF_REAL` | `0.5` | Minimum local P(real) required during Pi-camera enrollment (`capture`) |
| `LIVENESS_URL`, `LIVENESS_TOKEN` | empty | Cloud fallback endpoint (`POST /api/gateway/liveness`) and bearer token for uncertain local scores (`0.3`..`0.8`). If empty, uncertain scores count as `fail`. |
| `LIVENESS_TIMEOUT_S` | `3` | Timeout in seconds for the cloud liveness call |
| `MODELS_DIR`, `MODEL_TAG` | `models`, `yunet-2023mar+sface-2021dec+minifas-1` | Folder for ONNX models and version tag stored in `embeddings.json` |
| `PIR_PIN`, `PIR_HOLD_S` | empty, `5` | PIR digital input (BCM GPIO, active high) and seconds a person stays "present" after it goes low |
| `LIGHT_I2C_ADDR`, `LIGHT_EVERY_S` | empty, `5` | BH1750 address on I2C bus 1 (`0x23`, or `0x5C` with ADDR high) and publish interval (s) |
| `LUX_DARK` | `50` | Below this lux the office counts as closed, enabling `after_hours_motion` and dark tamper context |
| `MOTION_CONFIRM_S`, `MOTION_WINDOW_S`, `MOTION_ALERT_COOLDOWN_S` | `3`, `10`, `300` | PIR active seconds within window in the dark to trigger `after_hours_motion`, and cooldown (s) |
| `CAMERA`, `CAMERA_ROTATE` | empty, `0` | Any non-empty value enables Pi Camera (`picamera2`); `CAMERA_ROTATE` = `0`/`90`/`180`/`270` clockwise |
| `MATRIX_SPI`, `MATRIX_BRIGHTNESS` | empty, `3` | MAX7219 8×8 LED matrix SPI bus:device (`0:0` for SPI0 CE0) and brightness (`0`–`15`) |
| `NODE_SERIAL_PORT`, `NODE_BAUD` | empty, `115200` | ESP32 UART device (`/dev/ttyUSB0`, `/dev/ttyAMA0`, or `fake`) and baud rate |
| `IMU_I2C_ADDR` | empty | MPU6050 address on I2C bus 1 (`0x68`, or `0x69` with AD0 high) |
| `TILT_ALERT_DEG`, `SHAKE_G` | `20`, `0.5` | Tilt angle (°) from calibrated baseline and acceleration spike (g from 1 g) that raise `tamper` |
| `TAMPER_COOLDOWN_S`, `DOOR_SLAM_GRACE_S` | `60`, `3` | Minimum seconds between `tamper` alerts, and grace window after legitimate door activity where shake alerts are suppressed |

### Hardware sanity checks on the Pi

```sh
i2cdetect -y 1                                  # BH1750 shows at 23 (or 5c); MPU6050 shows at 68 (or 69)
uv run --env-file .env python -c 'import hardware; print(hardware.open_light()())'
uv run --env-file .env python -c 'import hardware; print(hardware.open_imu().sample())'
rpicam-hello --list-cameras                     # checks the Pi Camera Module
ls -l /dev/ttyUSB* /dev/ttyACM* /dev/ttyAMA*    # checks the ESP32 UART device
```

## 6. Testing MQTT topics (`tools.sh`)

```sh
source tools.sh
```

This defines two helpers in your shell using `MQTT_HOST` and `MQTT_PASSWORD` from `.env`:
- `gw_watch`: subscribes to `locker/gateway/#` and shows every message the `gateway` user is allowed to read (`waiting`, `feedback`, `enroll/cmd`).
- `as_gateway -t <topic> -m '<json>'`: publishes one message as the gateway over TLS.

Ask the VM person to run `watch_all` (`Backend/mqtt.md` §5), then test each topic:

- **Quick connection test:** `as_gateway -t locker/gateway/presence -m '{"present": true}'` → appears in `watch_all`.
- **`status`:** `sudo systemctl restart vault-gateway` → `watch_all` shows `{"online": false}`, then `{"online": true, "fw": "0.2.0", ...}`.
- **`waiting`:** on the VM, `as_bridge -r -t locker/gateway/waiting -m '{"waiting": [{"order_id": 1, "user_id": 7, "compartment": 1}]}'` → Pi log shows `waiting owners: [7]`.
- **`enroll/cmd` (`fetch`, `capture`, `delete`, `imu_calibrate`):**
  - Failure path: `as_bridge -t locker/gateway/enroll/cmd -m '{"request_id": "t1", "cmd": "fetch", "user_id": 999, "url": "https://example.com/nothing"}'` → Pi answers `enroll/progress` with `"state": "failed", "reason": "fetch_failed"`.
  - Offline delete: stop `vault-gateway`, send `{"request_id": "t2", "cmd": "delete", "user_id": 999}` with `as_bridge -q 1`, start `vault-gateway` → `journalctl -u vault-gateway` logs `deleted embeddings for 999`.
- **`face` and `feedback`:** `as_gateway -t locker/gateway/face -m '{"attempt_id": "6f1c1b3e-0000-4000-8000-000000000001", "attempt": 1, "compared": 1, "best_user_id": 7, "score": 0.42, "match": false, "liveness": {"result": "skipped"}, "final": false}'` → stored in `face_attempts`.
- **`locker/node/*` (ESP32 UART relay):** set `NODE_SERIAL_PORT=fake` in `.env` (or plug in the ESP32 and set `/dev/ttyUSB0`) and restart. `watch_all 'locker/node/#'` shows `locker/node/status` online and 1 Hz `locker/node/telemetry`.

## 7. Troubleshooting

| Symptom | Check |
|---|---|
| `[SSL: CERTIFICATE_VERIFY_FAILED]` | `MQTT_HOST` must be the VM's `DOMAIN` name, not its IP. Check the Pi's clock (`timedatectl`). If both are fine, refresh the broker's cert on the VM (`sudo sh mosquitto/sync-cert.sh`). |
| Connection refused or timed out | Port 8883 isn't open on the VM firewall, or `mosquitto` isn't running. |
| `Not authorized` / `bad user name or password` | `MQTT_PASSWORD` in `.env` doesn't match the `gateway` user on the VM. |
| Connected, but a message never arrives | Dropped by `Backend/mosquitto/acl`. Check the exact topic spelling in `../protocol.md`. |
| Connects and disconnects every few seconds | Two copies of `gateway.py` are running with client ID `gateway`. Stop the terminal copy or the systemd service. |
| Every unlock ends in `node_unavailable` and Pi logs `dropped stale node/cmd` | The Pi's clock is out of sync (`CMD_MAX_AGE_S` is 5 s). Run `timedatectl` and ensure NTP is active. |
| `PermissionError` opening `/dev/ttyUSB0` or `/dev/ttyAMA0` | Ensure your user is in the `dialout` group (`sudo usermod -aG dialout $USER`) and serial login console is disabled (`sudo raspi-config nonint do_serial_cons 1`). |
| `hardware tick failed` in the log | A hardware setting is non-empty in `.env` but the device isn't wired. Check `i2cdetect -y 1`, `rpicam-hello --list-cameras`, or leave the setting empty to disable that part. |
