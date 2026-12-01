# Anti-Fanum Tax Vault: Pi gateway (`Gateway` branch)

This program runs on the Raspberry Pi at the locker. Read the root [`../CLAUDE.md`](../CLAUDE.md) first; the rules here add to it. Every message it sends or receives — MQTT topics, HTTPS calls, UART binary frames, and the 17 end-to-end sequence diagrams — is specified in [`../protocol.md`](../protocol.md). Don't change a payload without updating `protocol.md` and the other side too.

## 1. What it does

- **One outbound MQTT connection** (TLS, port 8883, client ID and user `gateway`, persistent session `clean_session=False`). Nothing ever connects in to the Pi.
- **Waiting parcels** (`locker/gateway/waiting`, retained): keeps the list of `user_id`s who currently have a parcel stored. An empty list lets the camera sleep.
- **Face pickup** (`gateway.py`, `inference.py`): detects faces (YuNet ≥ `0.65`), checks image quality (box ≥ 80 px, `BRIGHT_MIN`, `SHARP_MIN`) and close-up spoof distance (`LensPosition <= MAX_LENS_DIOPTERS` and VL53L0X `dist_mm >= TOF_MIN_MM`), extracts a 128-d unit vector (SFace), and compares it **only** against waiting owners. On a match (`score >= MATCH_THRESHOLD`), it runs **two-stage passive liveness** (`../protocol.md` §2.6):
  1. **Local 2-scale MiniFAS ensemble** on the Pi (`min(best_model.onnx 1.5× tight, minifasnet_v2.onnx 2.7× wide)`) across `LIVE_FRAMES` (default `3`) consecutive frames, taking `min(frame_scores)`. `>= LIVE_PASS` passes immediately; `< LIVE_FAIL` fails immediately.
  2. If the score falls in the uncertain band (`LIVE_FAIL`..`LIVE_PASS`), it sends **only the 256×256 2.5× face crop** over HTTPS to `LIVENESS_URL` (`POST /api/gateway/liveness`, served by `../Liveness/`).
  3. Publishes the attempt on `locker/gateway/face`. The backend's bridge decides whether to unlock. After `MAX_ATTEMPTS` (3) failed attempts, pauses for `PAUSE_S` (10 s) with a live disappearing-lock countdown on the LED matrix.
- **Phone enrollment** (`enroll/cmd` `fetch`): downloads the user's photos once from the API's one-time 2-minute link (`../protocol.md` §2.5.1), embeds them in memory, discards the photos, and writes only the embeddings to `embeddings.json` (mode `0600`, tagged with `MODEL_TAG`). Answers on `locker/gateway/enroll/progress`.
- **Pi-camera enrollment** (`enroll/cmd` `capture`): captures up to `frames` shots with the Pi camera, checking face quality and local liveness on each shot, sending `capturing` step/hint updates and then `done` or `failed`.
- **Face delete** (`enroll/cmd` `delete`): removes that user's embeddings. Because the MQTT session is persistent, deletes sent while the Pi is offline arrive on reconnect, and an in-flight `fetch` or `capture` is always cancelled by a later `delete` (`deleted_at`).
- **ESP32 UART sensor node relay & MPU6050 IMU** (`node.py`, `hardware.py`): the ESP32 (servos, reed switches, load cells, slot LEDs) never touches the network. It talks **UART** (115200 8N1, COBS + CRC-16 binary frames, `../protocol.md` §3, e.g. `/dev/ttyAMA4` via `dtoverlay=uart4-pi5`) to the Pi. The Pi clamps negative load-cell drift to `0 g`, resets empty courier drops (`< 20 g` after relock) cleanly to `free` instead of `fault`, supports live TUI servo angle calibration (`SERVO 0x85` + NVS persistence), and combines the ESP32's state with its own **MPU6050 IMU** (accel-only mode with auto-re-wake on brownout, `tilt_deg`, baseline-relative `shake`, `imu_calibrate` baseline in `imu_baseline.json`, independent tilt/shake tamper edges, and door-slam vibration suppression) to publish `locker/node/ack`, `door`, `telemetry`, `status` and `locker/alert/*`, and forwards `locker/node/cmd` (`unlock`, `lock`, `tare`, `imu_calibrate`). Unlock commands older than 5 s (`CMD_MAX_AGE_S`) are dropped so nothing replayed after a reconnect can open a door.
- **Locker-side sensors, fill light & LED matrix** (`hardware.py`, `matrix_frames.json`): VL53L0X I2C ToF distance sensor (`0x29`, pure `smbus2`, presence + close-up spoof guard) and/or PIR presence sensor with `PIR_CONFIRM_S` dwell filter (`locker/gateway/presence`), BH1750 I2C light sensor with auto-re-wake on Power-Down (`locker/gateway/light`), after-hours dark motion detection (`locker/alert/after_hours_motion`), optional dark fill-light relay (`LIGHT_LED_PIN`), and an animated MAX7219 8×8 SPI LED matrix (compact 64-bit hex frames for `idle`, `motion`, `empty`, `looking`, `checking`, `enroll`, `slot_1`/`slot_2` unlock, `locked_1`/`locked_2` slam-shut, `denied`, `nomatch`, `offline`, and live disappearing-lock → `3..2..1` lockout countdown).

## 2. Files and house rules

### Files
- `gateway.py`: single owner of all MQTT topics (`locker/gateway/*`, `locker/node/*`, `locker/alert/*`), enrollment/pickup orchestration, `Node` + `sense_loop` loops, and systemd watchdog (`sd_notify`).
- `inference.py`: pure face AI & atomic `embeddings.json` — YuNet detection, SFace recognition, 2-scale MiniFAS + cloud liveness (zero MQTT).
- `node.py`: pure ESP32 UART COBS (`cobs` library) + CRC-16 (`binascii.crc_hqx`) codec, `SerialLink`, and door/alert rules (zero MQTT).
- `hardware.py`: pure RPi-attached peripheral drivers — VL53L0X ToF (`0x29`), PIR, BH1750 light sensor (auto-re-wake), optional fill-light relay, MPU6050 IMU (`ImuSensor`, `open_imu()`), animated MAX7219 8×8 SPI LED matrix, and Pi Camera (`picamera2` + IMX708 PDAF `LensPosition`) (zero MQTT).
- `matrix_frames.json`: compact 64-bit hex 8×8 LED matrix animation frames (15 states, 504 frames, ~12 KB).
- `dev.py`: dev/simulation helpers kept out of production core (`FakeNode`, `VirtualEsp32` over `pty`, Unix-socket `serve_control()` bridge for `scripts/tui.py`, and stdlib MJPEG camera debug stream via `DEV_CAM_PORT` or `python dev.py --port 8080`).
- `scripts/tui.py`: thin Textual SSH frontend attaching to `vault-gateway.service` over `/tmp/vault-gateway.sock`.
- `scripts/download_models.py`: downloads YuNet, SFace, `best_model.onnx` (1.5×), and `minifasnet_v2.onnx` (2.7×) into `models/` (gitignored).
- `setup.sh`: idempotent Pi installer (apt packages, I2C/SPI/UART enable, uv venv with `--system-site-packages`, `vault-gateway.service` with systemd watchdog, and `vault-gateway-update.timer`).
- `deploy-pull.sh`: slim sparse-checkout OTA updater & tag switcher (`--list`, `--prev`, `--next`, `--branch`, `--unpin`) with automatic rollback.
- `tools.sh`: `gw_watch` and `as_gateway` MQTT CLI helpers.

### Rules
- **Privacy:** only embeddings are stored (`embeddings.json`, gitignored, mode `0600`). Photos are deleted immediately after embedding. A face crop goes to cloud liveness only after a match against a waiting owner, and only when local liveness is uncertain.
- **Fail-secure:** if liveness fails or can't be reached, the result is `unavailable` and the unlock is refused. The Pi only reports; the bridge decides.
- **Single persistent client ID (`gateway`):** never run two copies of the gateway against the same broker with the client ID `gateway` — the second one kicks the first off and consumes its queued commands.
- **Hardware optionality:** all hardware settings (`PIR_PIN`, `TOF_I2C_ADDR`, `LIGHT_I2C_ADDR`, `IMU_I2C_ADDR`, `MATRIX_SPI`, `CAMERA`, `NODE_SERIAL_PORT`) default to empty (= off, with one log line), and hardware libraries are imported lazily inside `open_*()` so unit tests run on any laptop.

## 3. Quick start & development commands

Run from this folder (`Gateway/`):

```sh
uv run --extra face pytest -q              # run all 52 unit tests (no hardware or models required)
uv run python scripts/download_models.py   # download YuNet, SFace, best_model.onnx & minifasnet_v2.onnx
cp .env.example .env                       # fill in MQTT_HOST and MQTT_PASSWORD
uv run --env-file .env python gateway.py   # run locally
```

To simulate the ESP32 over a real COBS + CRC-16 UART `pty` pair (controllable from `scripts/tui.py`), set `NODE_SERIAL_PORT=sim` in `.env` (or `fake` for an in-memory stub). To view live YuNet/SFace/MiniFAS + focus-distance overlays in a browser while `vault-gateway` is running, set `DEV_CAM_PORT=8080` in `.env` and open `http://<pi-ip>:8080/`.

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
- Enable the timer once with `sudo systemctl enable --now vault-gateway-update.timer` (or run `bash deploy-pull.sh gateway-v0.5.13` / `--list` / `--prev` / `--next` / `--unpin` manually over Tailscale SSH).
- Every 5 minutes, `deploy-pull.sh` checks remote `gateway-v*` tags (and only pulls runtime files via sparse-checkout — never touching `.env`, `embeddings.json`, or `models/`), runs `uv sync --no-dev`, smoke-checks imports, and restarts `vault-gateway`. If checks fail or the service doesn't come up healthy, it automatically rolls back.

## 5. Settings (`.env`)

Edit with `nano .env`, then `sudo systemctl restart vault-gateway`. Pins are BCM GPIO numbers, not physical header pins. Empty hardware settings stay off.

| Setting | Default | What it is |
|---|---|---|
| `MQTT_HOST`, `MQTT_PORT` | `broker.example.com`, `8883` | Cloud broker domain name (not IP) and TLS port |
| `MQTT_USER`, `MQTT_PASSWORD` | `gateway`, empty | Broker login for the Pi |
| `MQTT_CAFILE` | unset | Only for a self-signed broker certificate |
| `MQTT_CERTFILE`, `MQTT_KEYFILE` | unset | Optional mutual TLS (mTLS) client certificate and private key |
| `MATCH_THRESHOLD` | `0.363` | Minimum SFace cosine similarity that counts as a face match |
| `MAX_ATTEMPTS`, `PAUSE_S` | `3`, `10` | Failed face attempts before lockout and lockout duration (s) |
| `LIVE_PASS`, `LIVE_FAIL`, `LIVE_FRAMES` | `0.8` (`0.95` w/ cloud), `0.3`, `3` | Local 2-scale MiniFAS P(real) pass/fail band and multi-frame consensus count (`../protocol.md` §2.6) |
| `SPOOF_REAL` | `0.5` | Minimum local P(real) required during Pi-camera enrollment (`capture`) |
| `LIVENESS_URL`, `LIVENESS_TOKEN` | empty | Cloud fallback endpoint (`POST /api/gateway/liveness`) and bearer token for uncertain local scores. If empty, uncertain scores count as `fail`. |
| `LIVENESS_TIMEOUT_S` | `5` | Timeout in seconds for the cloud liveness call |
| `FPS_RESET_S` | `2.0` | Gap in seconds after which the published `fps` resets to null |
| `MODELS_DIR`, `MODEL_TAG` | `models`, `yunet-2023mar+sface-2021dec+minifas-1` | Folder for ONNX models and version tag stored in `embeddings.json` |
| `PIR_PIN`, `PIR_HOLD_S`, `PIR_CONFIRM_S` | empty, `5`, `0` | PIR digital input (BCM GPIO, active high), hold time after going low (s), and continuous dwell filter before waking (`0.4` s for ToF, `2.5` s for fixed PIR) |
| `TOF_I2C_ADDR`, `TOF_PRESENT_MM`, `TOF_MIN_MM` | empty, `800`, `250` | VL53L0X I2C ToF distance sensor (`0x29`): presence range (mm) and close-up phone spoof floor (`< TOF_MIN_MM` rejects with `"move back"`; `0` = off) |
| `LIGHT_I2C_ADDR`, `LIGHT_EVERY_S` | empty, `5` | BH1750 address on I2C bus 1 (`0x23`, or `0x5C` with ADDR high; auto-re-wakes on Power-Down) and publish interval (s) |
| `LUX_DARK` | `50` | Below this lux the office counts as closed, enabling `after_hours_motion`, fill-light relay, and dark tamper context |
| `LIGHT_LED_PIN`, `LIGHT_LED_ACTIVE_HIGH` | empty, `0` | Optional camera fill-light relay/LED BCM GPIO pin (`0` = active-low opto relay, `1` = active-high) |
| `MOTION_CONFIRM_S`, `MOTION_WINDOW_S`, `MOTION_ALERT_COOLDOWN_S` | `3`, `10`, `300` | PIR active seconds within window in the dark to trigger `after_hours_motion`, and cooldown (s) |
| `CAMERA`, `CAMERA_ROTATE` | empty, `0` | Any non-empty value enables Pi Camera (`picamera2`); `CAMERA_ROTATE` = `0`/`90`/`180`/`270` clockwise |
| `BRIGHT_MIN`, `SHARP_MIN`, `MAX_LENS_DIOPTERS` | `30`, `25`, `4.0` | Face ROI brightness/sharpness floors and IMX708 focus-distance guard (`>4.0 D` ≈ <25 cm rejects close-up phones; `0` = off) |
| `MATRIX_SPI`, `MATRIX_BRIGHTNESS`, `MATRIX_ROTATE`, `MATRIX_FLIP` | empty, `3`, `0`, `0` | MAX7219 8×8 LED matrix SPI `bus:dev` (`0:0`), brightness (`0`–`15`), 90° CW rotation steps (`0`–`3`), and horizontal mirror (`0`/`1`) |
| `NODE_SERIAL_PORT`, `NODE_BAUD` | empty, `115200` | ESP32 UART device (`/dev/ttyAMA4` via `dtoverlay=uart4-pi5`, `/dev/ttyAMA0`, `/dev/ttyUSB0`, `sim`, or `fake`) and baud rate |
| `IMU_I2C_ADDR` | empty | MPU6050 address on I2C bus 1 (`0x68`, or `0x69` with AD0 high) |
| `TILT_ALERT_DEG`, `SHAKE_G` | `20`, `0.5` | Tilt angle (°) from calibrated baseline and acceleration spike (g from resting baseline `‖g‖`) that raise `tamper` |
| `TAMPER_COOLDOWN_S`, `DOOR_SLAM_GRACE_S` | `60`, `3` | Minimum seconds between `tamper` alerts, and grace window after legitimate door activity where shake alerts are suppressed |
| `DEV_CAM_PORT` | empty | Optional dev-only live MJPEG debug stream port (e.g. `8080`) sharing the gateway camera via `dev.py` |

### Hardware sanity checks on the Pi

```sh
i2cdetect -y 1                                  # BH1750 at 23, VL53L0X at 29, MPU6050 at 68
uv run --env-file .env python -c 'import hardware; print(hardware.open_tof()(), hardware.open_light()())'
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
- **`face` and `feedback`:** `as_gateway -t locker/gateway/face -m '{"attempt_id": "6f1c1b3e-0000-4000-8000-000000000001", "attempt": 1, "compared": 1, "best_user_id": 7, "score": 0.42, "match": false, "liveness": {"result": "skipped"}, "final": false}'` (the Pi also adds top-level `fps`, face pipeline frames/s with 1 decimal or null, and `latency_ms`, the whole attempt; `liveness.latency_ms` is the liveness step only) → stored in `face_attempts`.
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
| MPU6050 logs `reset to sleep (0x6B=0x40)` or `Errno 121` | Check the 4 GY-521 jumper wires and feed `VCC` from **5 V** (the onboard 3.3 V LDO drops out if fed from 3.3 V). Gateway wakes it in low-power accel-only mode and auto-recovers. |
| 5 V relay board triggers ON but won't turn OFF on 3.3 V Pi GPIO | Remove the `JD-VCC / VCC` jumper on the relay board, power `JD-VCC` from **5 V** and `VCC` from **3.3 V** (or move the `H/L` jumper to `H` and set `LIGHT_LED_ACTIVE_HIGH=1`). |
